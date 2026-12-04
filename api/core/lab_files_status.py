"""Check the shared Lab files connection using the site's current permissions."""
from time import monotonic
from urllib.parse import urlsplit

import google.auth
from google.api_core.exceptions import DeadlineExceeded, FailedPrecondition, Forbidden, GoogleAPIError, NotFound
from google.auth.exceptions import DefaultCredentialsError, GoogleAuthError
from google.auth.transport.requests import Request
from google.cloud.iam_credentials_v1 import IAMCredentialsClient
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from requests.exceptions import RequestException

from common.constants.database import LAB_FILES_DATABASE_NAME
from common.exceptions import ServiceUnavailable

from .lab_file_storage import lab_files_bucket_name
from .lab_files import LabFiles


_CHECK_TIMEOUT = 5
_CLOUD_PERMISSIONS = ('storage.objects.create', 'storage.objects.get')
_UPLOAD_HEADERS = {'content-range', 'content-type', 'range'}
_PROVIDER_ERRORS = (GoogleAPIError, GoogleAuthError, RequestException)
_SETUP_ERRORS = (Forbidden, NotFound, FailedPrecondition, DefaultCredentialsError)
_SIGNING_PAYLOAD = b'Agoge shared Lab files download signing configuration check'


def _check(check_id: str, status: str, message: str) -> dict[str, str]:
    return {'id': check_id, 'status': status, 'message': message}


def _provider_failure(
    check_id: str, error: Exception, setup_message: str, *, denied_message: str | None = None,
) -> dict[str, str]:
    cause = error
    while isinstance(cause, (ServiceUnavailable, RuntimeError)) and cause.__cause__ is not None:
        cause = cause.__cause__
    if isinstance(cause, (*_SETUP_ERRORS, ServiceUnavailable)):
        if denied_message and isinstance(cause, Forbidden):
            return _check(check_id, 'needs_setup', denied_message)
        return _check(check_id, 'needs_setup', setup_message)
    return _check(check_id, 'unavailable', 'Google Cloud could not confirm this check. Try again.')


def _upload_origin_matches(app_url: str, cors: list[dict]) -> bool:
    try:
        url = urlsplit(app_url)
    except ValueError:
        return False
    if url.scheme not in ('https', 'http') or not url.netloc or url.username is not None:
        return False
    origin = f'{url.scheme}://{url.netloc}'
    return any(
        (origin in rule.get('origin', []) or '*' in rule.get('origin', []))
        and 'PUT' in rule.get('method', [])
        and _UPLOAD_HEADERS.issubset(header.lower() for header in rule.get('responseHeader', []))
        for rule in cors
    )


def _refresh_signing_credentials(credentials) -> None:
    request = Request()
    deadline = monotonic() + _CHECK_TIMEOUT

    def bounded_request(*args, timeout=_CHECK_TIMEOUT, **kwargs):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise DeadlineExceeded('Timed out identifying the download signer.')
        return request(*args, timeout=min(timeout, remaining), **kwargs)

    credentials.refresh(bounded_request)


def _check_download_signing() -> dict[str, str]:
    try:
        credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
        if isinstance(credentials, ServiceAccountCredentials):
            credentials.sign_bytes(_SIGNING_PAYLOAD)
        else:
            account = getattr(credentials, 'service_account_email', None)
            if account == 'default':
                _refresh_signing_credentials(credentials)
                account = credentials.service_account_email
            if not isinstance(account, str) or not account.endswith('.gserviceaccount.com'):
                return _check('download_signing', 'needs_setup', 'The API needs a service account to sign downloads.')
            with IAMCredentialsClient(credentials=credentials) as client:
                client.sign_blob(
                    name=f'projects/-/serviceAccounts/{account}',
                    payload=_SIGNING_PAYLOAD, timeout=_CHECK_TIMEOUT, retry=None,
                )
    except _PROVIDER_ERRORS as error:
        return _provider_failure(
            'download_signing', error,
            'Enable the IAM Service Account Credentials API and grant this site’s API account permission to sign downloads.',
        )
    return _check('download_signing', 'ready', 'This site’s API account can sign download links.')


def shared_lab_files_status(env: dict, app_url: str) -> dict:
    site_project = env['project']
    shared_project = env.get('parent_project') or site_project
    checks = {
        name: _check(name, 'not_checked', 'Check the shared catalog and bucket connection first.')
        for name in ('catalog', 'bucket', 'upload_origin', 'download_signing')
    }
    try:
        files = LabFiles(env)
    except (ServiceUnavailable, *_PROVIDER_ERRORS) as error:
        checks['catalog'] = _provider_failure(
            'catalog', error,
            'The shared Firestore catalog or its storage registration needs setup.',
            denied_message='This site’s API account cannot read the shared Firestore catalog.',
        )
    else:
        checks['catalog'] = _check('catalog', 'ready', 'This site can read the shared Firestore catalog registration.')
        _check_storage(files, app_url, checks)
    states = {result['status'] for result in checks.values()}
    status = 'needs_setup' if 'needs_setup' in states else 'unavailable' if 'unavailable' in states else 'ready'
    return {
        'project': site_project,
        'shared_project': shared_project,
        'bucket': lab_files_bucket_name(shared_project),
        'database': LAB_FILES_DATABASE_NAME,
        'status': status,
        'checks': list(checks.values()),
    }


def _check_storage(files: LabFiles, app_url: str, checks: dict[str, dict]) -> None:
    try:
        bucket = files.storage.verified_bucket(timeout=_CHECK_TIMEOUT)
        permissions = bucket.test_iam_permissions(list(_CLOUD_PERMISSIONS), timeout=_CHECK_TIMEOUT, retry=None)
    except (ServiceUnavailable, *_PROVIDER_ERRORS) as error:
        checks['bucket'] = _provider_failure(
            'bucket', error,
            'The shared bucket is missing, its ownership or privacy settings differ, or this site’s API account lacks access.',
        )
        return
    if not set(_CLOUD_PERMISSIONS).issubset(permissions):
        checks['bucket'] = _check('bucket', 'needs_setup', 'This site’s API account needs object read and create access on the shared bucket.')
    else:
        checks['bucket'] = _check('bucket', 'ready', 'The private bucket belongs to the shared project and this site has object read and create access.')
    if _upload_origin_matches(app_url, bucket.cors):
        checks['upload_origin'] = _check('upload_origin', 'ready', 'The bucket allows resumable uploads from this site’s app origin.')
    else:
        checks['upload_origin'] = _check('upload_origin', 'needs_setup', 'Add this site’s app origin to the bucket’s browser upload policy.')
    checks['download_signing'] = _check_download_signing()
