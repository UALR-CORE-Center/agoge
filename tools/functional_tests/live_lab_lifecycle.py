"""Opt-in, project-pinned community and solo lifecycle tests using local workers."""

from argparse import ArgumentTypeError
from copy import deepcopy
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

from tools.debug_lab import cli as debug_cli


COMMUNITY_STEPS = [
    'build', 'join_student_1', 'join_student_2', 'start_student_1',
    'start_student_2', 'stop_student_1', 'stop_student_2', 'delete',
]


def _text(profile, field):
    value = profile.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Profile requires a nonempty {field} string.')
    return value


def load_profile(suite, project, profile_path):
    """Validate all input before constructing any cloud clients."""
    if suite not in ('community', 'solo'):
        raise ValueError('A live lab profile requires the community or solo suite.')
    if not isinstance(project, str) or not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', project):
        raise ValueError('Use an explicit Google Cloud project ID.')
    if profile_path is None:
        raise ValueError('A live lab lifecycle requires --profile.')
    profile = debug_cli._json_object(Path(profile_path).expanduser().absolute(), 'live lab profile')
    allowed = {'project', 'template', 'instructor', 'count', 'expires_hours', 'duration_hours'}
    allowed.update({'remote_peer_id', 'student_emails'} if suite == 'community' else {'student_email'})
    if profile.keys() - allowed:
        raise ValueError('Profile contains unsupported fields for the selected suite.')
    if profile.get('project') != project:
        raise ValueError('Profile project must exactly match the explicitly selected project.')
    template = _text(profile, 'template')
    if not template.isprintable() or len(template.encode('utf-8')) > 1500:
        raise ValueError('Use a valid catalog document ID or exact template display name.')
    instructor = debug_cli._email(_text(profile, 'instructor'))
    capacity = 2 if suite == 'community' else 1
    count = profile.get('count', capacity)
    if type(count) is not int or count != capacity:
        raise ValueError(f'{suite} requires a lab capacity of exactly {capacity}.')
    expires = profile.get('expires_hours', 2)
    if type(expires) not in (int, float):
        raise ValueError('expires_hours must be a number.')
    expires = debug_cli._hours(expires)
    duration = profile.get('duration_hours', 2)
    if type(duration) is not int or not 1 <= duration <= 10:
        raise ValueError('duration_hours must be an integer from 1 to 10.')

    args = SimpleNamespace(project=project, template=template, instructor=instructor,
                           count=count, expires_hours=expires, duration_hours=duration,
                           recent_cleanup='skip', recent_hours=24,
                           command='student-lifecycle' if suite == 'community' else 'solo-lifecycle')
    if suite == 'community':
        args.remote_peer_id = debug_cli._remote_peer_id(_text(profile, 'remote_peer_id'))
        students = profile.get('student_emails')
        if not isinstance(students, list) or len(students) != 2 or not all(isinstance(x, str) for x in students):
            raise ValueError('Community lifecycle requires exactly two student_emails.')
        args.student_emails = [debug_cli._email(email) for email in students]
        if len(set(args.student_emails)) != 2:
            raise ValueError('Community student email addresses must be distinct.')
        args.student_email = None
    else:
        args.student_email = (debug_cli._email(_text(profile, 'student_email'))
                              if 'student_email' in profile
                              else f'agoge-functional-{uuid4().hex}@example.test')
    return args


def _document_id(value):
    return (isinstance(value, str) and bool(value) and value.isprintable()
            and len(value.encode('utf-8')) <= 1500 and '/' not in value
            and value not in ('.', '..') and not re.fullmatch(r'__.*__', value))


def _resolve_catalog(backend, selection):
    """Prefer an exact document ID, otherwise require one exact display name."""
    from common.constants.database import DbCollections, DbOperators

    # Display names can contain slashes and other non-document-path syntax.
    # Never use such a name as a Firestore document path.
    if _document_id(selection):
        # A missing ID is expected when the profile uses a display name. The
        # normal database wrapper logs missing documents as errors; inspect
        # the snapshot directly to distinguish an ordinary miss from an API
        # failure, and retain precedence even for a malformed existing entry.
        snapshot = backend.db.db.collection(DbCollections.CATALOG.value).document(selection).get(timeout=30)
        if snapshot.exists:
            return selection, snapshot.to_dict()
    matches = backend.db.query(
        collection_name=DbCollections.CATALOG,
        filters=[('summary.name', DbOperators.EQUAL, selection)], limit=2,
    ) or []
    if not matches:
        raise ValueError('No catalog template matches the document ID or exact display name.')
    if len(matches) != 1:
        raise ValueError('Multiple catalog templates share that exact display name; use a document ID.')
    catalog = matches[0]
    # CatalogModel requires id; Agoge saves and copies these documents using
    # that id as their document key. Use the queried snapshot itself for the
    # eventual build so a second catalog read cannot change the specification.
    summary = catalog.get('summary') or {}
    identifier = catalog.get('id')
    if not _document_id(identifier) or summary.get('name') != selection:
        raise ValueError('The matching catalog entry is invalid; use a valid document ID.')
    return identifier, catalog


def _validate_template(backend, suite, args):
    identifier, catalog = _resolve_catalog(backend, args.template)

    if not catalog or catalog.get('unit_type') != suite:
        raise ValueError(f'Selected catalog template must be a {suite} lab.')
    if suite == 'community':
        servers = catalog.get('servers') or []
        gateways = [s for s in servers if s.get('wireguard_gateway') is True]
        students = [s for s in servers if not s.get('community_server') and not s.get('wireguard_gateway')]
        if (len(servers) != 2 or len(gateways) != 1 or gateways[0].get('community_server') is not True
                or len(students) != 1 or catalog.get('ctf') or students[0].get('community_proxy')):
            raise ValueError('Community lifecycle requires exactly one shared WireGuard gateway and one student server.')
    # Both lifecycle runners consume the validated snapshot, not a subsequent
    # catalog lookup. Keep the document ID separate from the user-facing name.
    if identifier != args.template:
        print(f'Resolved catalog template ID: {identifier}', flush=True)
    args.template = identifier
    args.catalog_override = deepcopy(catalog)


def _auto_yes(prompt):
    """Approve only actions on the newly created test lab, never prior runs."""
    if re.match(r'^(Join student [12] |(?:Start|Stop) student [12] workout\?|Delete test lab [a-z]{10} )', prompt):
        return 'y'
    raise RuntimeError('Unexpected lifecycle prompt; stopping rather than approving it.')


def _run_community(backend, profile):
    result = backend.run_lab(profile, read_input=_auto_yes)
    if (result.get('outcome') == 'deleted' and result.get('exit_code') == 0
            and result.get('completed_steps') == COMMUNITY_STEPS):
        print('PASS: Community build, two-student lifecycle, and cleanup.', flush=True)
        return 0

    identifier = result.get('unit_id')
    if identifier and result.get('outcome') != 'deleted':
        # delete_labs rechecks exact ID, test marker and instructor ownership.
        # Never enumerate or clean up unrelated labs, even on failure.
        print(f'Attempting cleanup of this run’s test lab {identifier}.', flush=True)
        try:
            deleted = backend.delete_labs(profile.instructor, [identifier], execute=True)
            if deleted.get('deleted') != 1 or deleted.get('failed'):
                print(f'Cleanup incomplete for {identifier}; inspect the retained test lab.', file=sys.stderr)
        except Exception as error:
            print(f'Cleanup failed for {identifier} ({type(error).__name__}).', file=sys.stderr)
    print('FAIL: Community lifecycle did not complete all stages.', file=sys.stderr)
    return result.get('exit_code') or 1


def run(suite, project, profile_path, verbose=False):
    """Execute a disposable, explicitly selected development-project lab."""
    try:
        profile = load_profile(suite, project, profile_path)
    except (ValueError, ArgumentTypeError) as error:
        print(f'Live lab test refused: {error}', file=sys.stderr)
        return 2

    started = time.monotonic()
    print(f'Live {suite} lifecycle test: {project}; template: {profile.template}', flush=True)
    print('Cloud operations can take several minutes per stage. Existing test labs will not be deleted.', flush=True)
    status = 1
    try:
        backend = debug_cli.load_backend(project, allow_development_project=True)
        _validate_template(backend, suite, profile)
        if suite == 'community':
            status = _run_community(backend, profile)
        else:
            from .live_solo_lifecycle import run_solo

            status = run_solo(backend, profile)
    except KeyboardInterrupt:
        status = 130
    except ValueError as error:
        print(f'Live lab test refused: {error}', file=sys.stderr)
        status = 2
    except Exception as error:
        print(f'Live lab test failed ({type(error).__name__}).', file=sys.stderr)
        if verbose:
            debug_cli.report_error_location(error)
    finally:
        print(f'Live {suite} lifecycle: {"PASS" if status == 0 else "FAIL"}; elapsed {time.monotonic() - started:.1f}s.',
              flush=True)
    return status
