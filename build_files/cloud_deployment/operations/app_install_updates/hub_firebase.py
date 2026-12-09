"""Optional Firebase bootstrap for the hub. The manager itself uses Cloud Run IAP."""

import time

import google.auth
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from requests import RequestException

from cloud_deployment.utilities import console as ui
from common.exceptions import AgogeValidationError


_FIREBASE = 'https://firebase.googleapis.com/v1beta1'
_AUTH = 'https://identitytoolkit.googleapis.com'


def _request(session, method, url):
    response = session.request(method, url, json={} if method == 'POST' else None,
                               timeout=(5, 60), allow_redirects=False)
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code == 200 and isinstance(data, dict):
        return data

    # Only treat an explicit API "missing" response as permission to create.
    # In particular, a failed config read must never upgrade existing Firebase Auth.
    error = data['error'] if isinstance(data, dict) and isinstance(data.get('error'), dict) else {}
    if method == 'GET' and (
        (response.status_code == 404 and error.get('status') == 'NOT_FOUND')
        or (url.startswith(_AUTH) and response.status_code == 400 and error.get('message') == 'CONFIGURATION_NOT_FOUND')
    ):
        return None
    if method == 'POST' and response.status_code == 409 and error.get('status') == 'ALREADY_EXISTS':
        return None  # A concurrent setup won. The caller verifies the resulting resource.
    if url.startswith(_FIREBASE):
        hint = 'Check permissions and accept Firebase Terms of Service at https://console.firebase.google.com/ if prompted.'
    else:
        hint = 'Check Identity Toolkit permissions and project billing.'
    raise AgogeValidationError(
        f'Firebase setup failed for {url} (HTTP {response.status_code}). {error.get("message", "")} {hint}'
    )


def _wait_for_registration(session, project, operation):
    # Firebase may remove the operation on completion. Always verify the project afterwards.
    deadline = time.monotonic() + 300
    while operation is not None and not operation.get('done'):
        if not operation.get('name', '').startswith('operations/'):
            raise AgogeValidationError(f'Firebase returned no registration operation for {project}.')
        if time.monotonic() >= deadline:
            raise AgogeValidationError(f'Timed out adding Firebase to {project}. Retry setup to check progress.')
        time.sleep(3)
        operation = _request(session, 'GET', f'{_FIREBASE}/{operation["name"]}')
    if operation and operation.get('error'):
        raise AgogeValidationError(f'Could not add Firebase to {project}. {operation["error"].get("message")}')


def _ensure_project(session, project):
    url = f'{_FIREBASE}/projects/{project}'
    firebase = _request(session, 'GET', url)
    if firebase is None:
        ui.info(f'Adding Firebase to {project}.')
        operation = _request(session, 'POST', f'{url}:addFirebase')
        _wait_for_registration(session, project, operation)
        firebase = _request(session, 'GET', url)
    if not firebase or firebase.get('projectId') != project or firebase.get('state', 'ACTIVE') != 'ACTIVE':
        raise AgogeValidationError(f'Cannot verify the active Firebase project for {project}. Retry setup.')
    return firebase


def _ensure_auth(session, firebase):
    project = firebase['projectId']
    url = f'{_AUTH}/admin/v2/projects/{project}/config'
    config = _request(session, 'GET', url)
    if config is None:
        ui.info(f'Initializing Firebase Authentication with Identity Platform in {project}.')
        _request(session, 'POST', f'{_AUTH}/v2/projects/{project}/identityPlatform:initializeAuth')
        config = _request(session, 'GET', url)
    names = {f'projects/{project}/config'}
    if firebase.get('projectNumber'):
        names.add(f'projects/{firebase["projectNumber"]}/config')
    if not config or config.get('name') not in names:
        raise AgogeValidationError(f'Cannot verify Firebase Authentication in {project}. Retry setup.')


def ensure_hub_firebase(project: str) -> None:
    """Register the existing hub project and initialize Auth only if absent."""
    try:
        credentials, _ = google.auth.default(
            scopes=['https://www.googleapis.com/auth/cloud-platform'], quota_project_id=project,
        )
        with AuthorizedSession(credentials) as session:
            firebase = _ensure_project(session, project)
            _ensure_auth(session, firebase)
    except (GoogleAuthError, RequestException) as exc:
        raise AgogeValidationError(
            f'Cannot contact Firebase for {project}. Check Application Default Credentials and network access.'
        ) from exc
    ui.success(f'Firebase Authentication is initialized in {project}. The manager still signs in through IAP.')
    ui.info('Sign-in providers and authorized domains are unchanged. If another app needs Google sign-in, '
            f'enable Google and select a support email at https://console.firebase.google.com/project/{project}'
            '/authentication/providers, then add that app’s hostname under Settings → Authorized domains.')
