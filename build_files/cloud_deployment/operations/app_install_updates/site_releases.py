"""Publish only child-site release information to the IAP manager's database."""

from google.api_core.exceptions import GoogleAPIError, NotFound
from google.auth.exceptions import GoogleAuthError
from google.cloud import firestore

from cloud_deployment.utilities import console as ui
from common.constants.build_constants import BuildConstants
from common.constants.database import DATABASE_NAME, DbCollections

from .hub_firestore import MANAGEMENT_DATABASE
from .release_version import COMMIT_SHA, commit_metadata, commit_metadata_fields, exact_version_tag


COLLECTION = 'site-releases'


def _summary(project, tenant, record):
    if (tenant in {project, BuildConstants.SharedResourceProjects.MAIN_SHARED_RESOURCE_PROJECT}
            or record.get('project_name') != tenant):
        return None
    commit = record.get('git_commit')
    if not isinstance(commit, str) or not COMMIT_SHA.fullmatch(commit):
        commit = None
    version = record.get('deployed_version')
    source = record.get('release_source', 'legacy')
    commit_version = bool(commit and isinstance(version, str) and version in (commit[:12], f'{commit[:12]}-dirty'))
    if not isinstance(version, str) or not version.strip() or len(version) > 80 or version == 'v2025.07' or (
        COMMIT_SHA.fullmatch(version.removesuffix('-dirty')) and not commit_version
    ):
        # The historical installer wrote a fixed version even when deploying
        # newer code. Never relabel these sites with the setup checkout's version.
        version = exact_version_tag(commit) if commit else None
        source = 'tag' if version else 'unknown'
    elif commit_version:
        source = 'commit'
    metadata = (commit_metadata_fields(record.get('git_committed_at'), record.get('git_merge_commit'))
                or commit_metadata(commit)) if commit else {}
    return {
        'project_name': tenant, 'tenant_name': record.get('tenant_name') or tenant,
        'hidden': bool(record.get('setup_menu_hidden')), 'deployed_version': version,
        'release_source': source, 'git_commit': commit, 'deployed_at': record.get('deployed_at'),
        **metadata,
    }


def _reports(project):
    return firestore.Client(project=project, database=MANAGEMENT_DATABASE).collection(COLLECTION)


def publish_deployment(project, tenant, record):
    """The tenant registry is authoritative even if the optional manager is absent."""
    report = _summary(project, tenant, record)
    if report is None:
        return
    try:
        _reports(project).document(tenant).set(report, retry=None, timeout=10)
    except NotFound:
        # Tenants can deploy before the shared application hub is installed.
        ui.info('The application hub is not initialized. Its next deployment will import site releases.')
    except (GoogleAPIError, GoogleAuthError, TimeoutError) as exc:
        ui.warning(f'The deployment was recorded but the hub release display was not refreshed '
                   f'({type(exc).__name__}). Rerun setup.py shared-servers --manager-only to refresh it.')


def sync_releases(project):
    """Import existing records without granting the web service tenant registry access."""
    try:
        registry = firestore.Client(project=project, database=DATABASE_NAME).collection(DbCollections.PROJECT_INFO.value)
        reports = _reports(project)
        known = {doc.id for doc in reports.select(['project_name']).stream()}
        for doc in registry.stream():
            report = _summary(project, doc.id, doc.to_dict())
            if report is not None:
                reports.document(doc.id).set(report)
                known.discard(doc.id)
        # Retire missing records only after a successful read of the full registry.
        for tenant in known:
            reports.document(tenant).set({'hidden': True}, merge=True)
    except (GoogleAPIError, GoogleAuthError, TimeoutError) as exc:
        ui.warning(f'Unable to refresh child site releases ({type(exc).__name__}). '
                   'Check setup access to both shared databases and rerun setup.py shared-servers --manager-only.')
