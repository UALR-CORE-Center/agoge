"""Run a reviewed, read-only HTTP assertion in an instructor's Linux test Workout."""

import json
import re
import time
from math import isfinite
from uuid import uuid4

from google.api_core.exceptions import GoogleAPIError, NotFound as GoogleNotFound, PreconditionFailed
from google.auth.exceptions import GoogleAuthError
from google.cloud import compute_v1

from common.constants.database import DbCollections, DbOperators
from common.constants.states import ServerStates, UnitStates, WorkoutStates
from common.exceptions import BadRequest, Conflict, NotFound, NotReady
from common.models.assessment import AssessmentHttpCheck
from common.services.assessment_http_runner import (
    ASSESSMENT_HTTP_TEST_MARKER,
    ASSESSMENT_HTTP_TEST_REQUEST,
    ASSESSMENT_HTTP_TEST_TTL,
    ASSESSMENT_HTTP_TEST_VERSION,
)
from common.services.assessment_http_startup import assessment_http_image_record
from common.utilities.gcp.compute.image_ownership import image_source
from core.specifications.lab_spec_edit import LabSpecsEdit


_WORKOUT_ID = re.compile(r'[a-z]{10}')
_SERVER_NAME = re.compile(r'[a-z][a-z0-9-]{0,51}')
_ZONE = re.compile(r'[a-z]+(?:-[a-z0-9]+)+-[a-z]')
_IMAGE = re.compile(r'projects/([a-z][a-z0-9-]*)/global/images/([a-z][a-z0-9-]*)')
_DISK = re.compile(r'projects/([a-z][a-z0-9-]*)/zones/([a-z0-9-]+)/disks/([a-z][a-z0-9-]*)')
_COMPUTE_API_URL = re.compile(r'https://(?:www\.googleapis\.com|compute\.googleapis\.com)/compute/v1/')
_ACTIVE_SOLO_UNITS = {UnitStates.START.value, UnitStates.READY.value, UnitStates.RUNNING.value}
_GCE_ERRORS = (GoogleAPIError, GoogleAuthError, OSError, TimeoutError)


def _resource_path(value):
    return _COMPUTE_API_URL.sub('', value, count=1) if isinstance(value, str) else ''


def _image_key(value, project):
    path = _resource_path(value)
    if match := _IMAGE.fullmatch(path):
        return match.groups()
    if path.startswith('global/images/'):
        path = path.removeprefix('global/images/')
    if re.fullmatch(r'[a-z][a-z0-9-]{0,62}', path):
        return project, path
    return None


def _test_unavailable(message):
    return {'status': 'unavailable', 'observation': {}, 'message': message}


def _named_server(servers, name, prefix=''):
    return next((
        server for server in servers or [] if isinstance(server, dict)
        and isinstance(server.get('name'), str) and server['name'].removeprefix(prefix) == name
    ), None)


def _unsupported_server(server):
    return any(server.get(field) for field in ('hidden', 'community_server', 'community_proxy', 'wireguard_gateway'))


def _test_command_active(raw, now):
    if not raw or len(raw) > 2048:
        return False
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return False
    expiry = parsed.get('expires_at') if isinstance(parsed, dict) else None
    return type(expiry) is int and now < expiry <= now + ASSESSMENT_HTTP_TEST_TTL


class AssessmentHttpTest:
    def __init__(self, env, editor=None, *, instances=None, disks=None, clock=time.time,
                 monotonic=time.monotonic, pause=time.sleep):
        self.project = env['project']
        self.zone = env['zone']
        self.editor = editor if editor is not None else LabSpecsEdit(env)
        self.db = self.editor.db
        self.instances = instances if instances is not None else compute_v1.InstancesClient()
        self.disks = disks
        self.clock = clock
        self.monotonic = monotonic
        self.pause = pause

    def list_workouts(self, edit_id, requester):
        draft = self.editor._draft(edit_id, requester)
        email = requester.email.casefold()
        rows = []
        # Query the instructor's claim first, rather than exposing a global list
        # of test units or relying on the submitted Workout ID as authorization.
        workouts = self.db.query(
            DbCollections.WORKOUT, filters=[('student_email', DbOperators.EQUAL, email)],
        ) or []
        drafts = {server.get('name'): server for server in draft.get('servers') or []
                  if isinstance(server, dict) and isinstance(server.get('name'), str) and not _unsupported_server(server)}
        deadline = self.monotonic() + 8
        for workout in workouts:
            if self.monotonic() >= deadline or len(rows) >= 20:
                break
            unit = self._workout_test_unit(workout, draft, requester)
            if not unit:
                continue
            eligible = []
            for name, draft_server in drafts.items():
                if self.monotonic() >= deadline:
                    break
                target = self._candidate(workout, name, draft_server.get('image'))
                if not target:
                    continue
                zone, name_in_cloud = target
                try:
                    # The readiness marker is deployment-owned instance
                    # metadata; actual runner readiness is checked when testing.
                    self._instance(zone, name_in_cloud, min(3, deadline - self.monotonic()))
                except (NotReady, GoogleNotFound):
                    continue
                except _GCE_ERRORS:
                    raise NotReady('Agoge could not verify the assessment test VM in Compute Engine') from None
                eligible.append(name)
            if eligible:
                summary = workout.get('summary') or unit.get('summary') or {}
                rows.append({'id': workout['id'], 'name': summary.get('name') or 'Assessment test Workout',
                             'servers': eligible})
        return rows

    def run(self, edit_id, workout_id, check: AssessmentHttpCheck, requester):
        draft = self.editor._draft(edit_id, requester)
        target = self.editor.assessment_target(edit_id, requester, check.server)
        workout = self.db.get(DbCollections.WORKOUT, doc_id=workout_id) or {}
        if not self._workout_test_unit(workout, draft, requester) or workout.get('id') != workout_id:
            raise NotFound('This running assessment test Workout is unavailable')
        candidate = self._candidate(workout, check.server, target.image, getattr(target, 'image_source', None))
        if not candidate:
            raise BadRequest('Select a running test Workout with the same server and image as this specification')
        zone, instance_name = candidate
        try:
            instance = self._instance(zone, instance_name, timeout=5)
            boot_image = self._boot_image(instance, zone)
            allowed_images = {_image_key(target.image, self.project), _image_key(getattr(target, 'image_source', None), self.project)}
            if not boot_image or boot_image not in allowed_images:
                raise NotReady('The test VM boot image does not match the specification')
            ready = self._attributes(zone, instance_name).get('ready')
            if ready != ASSESSMENT_HTTP_TEST_VERSION:
                raise NotReady('The test runner is not ready. Build a new assessment test VM and wait for startup')
            return self._run_on_instance(instance, zone, instance_name, check)
        except NotReady as error:
            return _test_unavailable(str(error))
        except PreconditionFailed:
            raise Conflict('The test VM changed before the check could start. Try again.') from None
        except _GCE_ERRORS:
            return _test_unavailable('Agoge could not contact the approved test VM or its assessment runner')

    def _workout_test_unit(self, workout, draft, requester):
        workout_id = workout.get('id', '')
        unit_id = workout.get('parent_id') or ''
        if (
            not isinstance(workout_id, str) or not _WORKOUT_ID.fullmatch(workout_id)
            or not isinstance(unit_id, str) or not _WORKOUT_ID.fullmatch(unit_id)
            or workout.get('state') != WorkoutStates.RUNNING.value
            or str(workout.get('student_email', '')).casefold() != requester.email.casefold()
        ):
            return None
        unit = self.db.get(DbCollections.UNIT, doc_id=unit_id) or {}
        expiry = (unit.get('workspace_settings') or {}).get('expires')
        workout_expiry = workout.get('expires') or expiry
        if (
            unit.get('id') != unit_id or unit.get('test') is not True
            or unit.get('unit_type') != 'solo' or unit.get('state') not in _ACTIVE_SOLO_UNITS
            or any(type(exp) not in (int, float) or not isfinite(exp) or exp <= self.clock()
                   for exp in (expiry, workout_expiry))
        ):
            return None
        catalog_id = unit.get('assessment_test_catalog_id')
        if not catalog_id or draft.get('status') != 'edit' or draft.get('parent_id') != catalog_id:
            return None
        owners = unit.get('instructor_id') or []
        owners = [owners] if isinstance(owners, str) else owners
        if requester.email.casefold() not in {email.casefold() for email in owners if isinstance(email, str)}:
            return None
        return unit

    def _candidate(self, workout, server_name, draft_image, draft_image_source=None):
        if not isinstance(server_name, str) or not _SERVER_NAME.fullmatch(server_name):
            return None
        workout_id = workout['id']
        prefix = f'{workout_id}-'
        instance_name = prefix + server_name
        workout_server = _named_server(workout.get('servers'), server_name, prefix)
        if not workout_server or _unsupported_server(workout_server):
            return None
        record = self.db.get(DbCollections.SERVER, doc_id=instance_name) or {}
        if (
            record.get('parent_id') != workout_id or record.get('parent_build_type') != 'workout'
            or record.get('name') not in {instance_name, server_name} or _unsupported_server(record)
            or record.get('state') != ServerStates.RUNNING.value
        ):
            return None
        allowed_images = {_image_key(draft_image, self.project), _image_key(draft_image_source, self.project)}
        image_record = assessment_http_image_record(self.db, draft_image)
        os_name = (record.get('details') or {}).get('os') or record.get('os') or image_record.get('os')
        if str(os_name).casefold() != 'linux':
            return None
        if not draft_image_source:
            # A registered image may be hosted in another project and exposed
            # as a local Agoge image ID. Resolve that mapping from trusted records.
            allowed_images.add(_image_key(image_source(image_record), self.project))
        for server in (workout_server, record):
            image = _image_key(server.get('image'), self.project)
            if not image or image not in allowed_images:
                return None
        zone = record.get('zone') or self.zone
        zone = zone.rsplit('/', 1)[-1] if isinstance(zone, str) else ''
        return (zone, instance_name) if _ZONE.fullmatch(zone) else None

    def _instance(self, zone, name, timeout):
        if timeout <= 0:
            raise NotReady('The test VM could not be verified in time')
        instance = self.instances.get(project=self.project, zone=zone, instance=name, retry=None, timeout=timeout)
        metadata = {item.key: item.value for item in instance.metadata.items}
        if (
            instance.name != name or not instance.id or instance.status != 'RUNNING'
            or not instance.metadata.fingerprint or metadata.get(ASSESSMENT_HTTP_TEST_MARKER) != ASSESSMENT_HTTP_TEST_VERSION
            or metadata.get('enable-guest-attributes', '').upper() != 'TRUE'
        ):
            raise NotReady('This VM has no approved HTTP test runner. Build a new assessment test Workout')
        return instance

    def _boot_image(self, instance, zone):
        boot_disks = [disk for disk in instance.disks if disk.boot]
        if len(boot_disks) != 1:
            return None
        match = _DISK.fullmatch(_resource_path(boot_disks[0].source))
        if not match:
            return None
        project, disk_zone, disk = match.groups()
        if (project, disk_zone) != (self.project, zone):
            return None
        if self.disks is None:
            self.disks = compute_v1.DisksClient()
        record = self.disks.get(project=self.project, zone=zone, disk=disk, retry=None, timeout=5)
        return _image_key(record.source_image, self.project)

    def _attributes(self, zone, name):
        try:
            data = self.instances.get_guest_attributes(
                project=self.project, zone=zone, instance=name,
                query_path=f'{ASSESSMENT_HTTP_TEST_MARKER}/', retry=None, timeout=4,
            )
        except GoogleNotFound:
            return {}
        return {item.key: item.value for item in data.query_value.items}

    def _run_on_instance(self, instance, zone, name, check):
        metadata = {item.key: item.value for item in instance.metadata.items}
        now = self.clock()
        if _test_command_active(metadata.get(ASSESSMENT_HTTP_TEST_REQUEST), now):
            raise Conflict('An assessment test is already running on this VM. Try again in 30 seconds.')
        nonce = uuid4().hex
        expires = int(now) + ASSESSMENT_HTTP_TEST_TTL
        command = {'nonce': nonce, 'expires_at': expires, 'port': check.port, 'path': check.path}
        metadata[ASSESSMENT_HTTP_TEST_REQUEST] = json.dumps(command, separators=(',', ':'))
        # Preserve all unrelated keys and use the verified snapshot's original
        # fingerprint. Competing runs/replacements lose the CAS and are not retried.
        operation = self.instances.set_metadata(
            project=self.project, zone=zone, instance=name, retry=None, timeout=5,
            metadata_resource=compute_v1.Metadata(
                fingerprint=instance.metadata.fingerprint,
                items=[compute_v1.Items(key=key, value=value) for key, value in metadata.items()],
            ),
        )
        operation.result(timeout=7)
        for _ in range(5):
            # Guest attribute traffic is limited per VM; this checks at most
            # five times for one command and adds no polling when idle.
            self.pause(min(6, max(0, expires - self.clock())))
            if self.clock() >= expires:
                break
            result = self._read_observation(self._attributes(zone, name).get('result'), nonce)
            if result is False:
                continue
            if self.clock() >= expires:
                break
            current = self._instance(zone, name, timeout=4)
            if current.id != instance.id:
                return _test_unavailable('The test VM was replaced during the check')
            current_metadata = {item.key: item.value for item in current.metadata.items}
            if current_metadata.get(ASSESSMENT_HTTP_TEST_REQUEST) != metadata[ASSESSMENT_HTTP_TEST_REQUEST]:
                return _test_unavailable('The assessment test was superseded')
            if result is None:
                return {'status': 'failed', 'observation': {},
                        'message': 'No HTTP response from the selected local service'}
            passed = result == check.expected_status
            return {'status': 'passed' if passed else 'failed', 'observation': {'status_code': result},
                    'message': f'Expected HTTP {check.expected_status}; received HTTP {result}'}
        return _test_unavailable('The test runner did not report a matching result before the deadline')

    @staticmethod
    def _read_observation(raw, nonce):
        if not raw or len(raw) > 256:
            return False
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return False
        if not isinstance(data, dict) or set(data) != {'nonce', 'status_code'} or data['nonce'] != nonce:
            return False
        status = data['status_code']
        return status if status is None or type(status) is int and 100 <= status <= 599 else False
