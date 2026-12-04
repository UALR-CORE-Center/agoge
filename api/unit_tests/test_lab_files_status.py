from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core.exceptions import DeadlineExceeded, PermissionDenied

from common.constants.database import LAB_FILES_DATABASE_NAME
from common.exceptions import ServiceUnavailable
from common.models.users import AgogeUser
from core import lab_files_status
from dependencies import get_cloud_env, get_current_user
from routers.project import project_router


ENV = {'project': 'site-project', 'parent_project': 'shared-project'}
APP_URL = 'https://agoge.example.edu/test-dev'
SIGNER = 'agoge-service@site-project.iam.gserviceaccount.com'


@pytest.fixture
def providers(monkeypatch):
    files = Mock()
    make_files = Mock(return_value=files)
    bucket = files.storage.verified_bucket.return_value
    bucket.cors = [{
        'origin': ['https://agoge.example.edu'],
        'method': ['PUT'],
        'responseHeader': ['Content-Range', 'Content-Type', 'Range'],
    }]
    bucket.test_iam_permissions.return_value = ['storage.objects.create', 'storage.objects.get']
    creds = SimpleNamespace(service_account_email=SIGNER)
    iam = Mock()
    iam.__enter__ = Mock(return_value=iam)
    iam.__exit__ = Mock(return_value=False)
    make_iam = Mock(return_value=iam)
    monkeypatch.setattr(lab_files_status, 'LabFiles', make_files)
    monkeypatch.setattr(lab_files_status.google.auth, 'default', lambda **_: (creds, ENV['project']))
    monkeypatch.setattr(lab_files_status, 'IAMCredentialsClient', make_iam)
    return SimpleNamespace(make_files=make_files, bucket=bucket, make_iam=make_iam, iam=iam, creds=creds)


@pytest.fixture
def status_client():
    app = FastAPI()
    app.include_router(project_router)
    app.state.cloud_env = SimpleNamespace(main_app_url=APP_URL)
    admin = AgogeUser(uid='admin', email='admin@example.edu', permissions={'admin': True})
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[get_cloud_env] = lambda: ENV
    return TestClient(app), admin


def _checks(result):
    return {check['id']: check for check in result['checks']}


def test_checks_trusted_shared_resources_and_never_returns_signed_payload(providers, status_client):
    client, _ = status_client
    providers.iam.sign_blob.return_value = SimpleNamespace(signed_blob=b'private test signature')
    response = client.get(
        '/project/lab-files/?parent_project=another-project',
        headers={'Origin': 'https://caller.example.edu'},
    )

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    result = response.json()['data']
    assert result['status'] == 'ready'
    assert result['project'] == 'site-project'
    assert result['shared_project'] == 'shared-project'
    assert result['bucket'] == 'shared-project-shared-lab-files'
    assert result['database'] == LAB_FILES_DATABASE_NAME
    assert len(result['checks']) == 4
    assert all(check['status'] == 'ready' for check in result['checks'])
    assert 'private test signature' not in response.text
    providers.make_files.assert_called_once_with(ENV)
    providers.bucket.test_iam_permissions.assert_called_once_with(
        ['storage.objects.create', 'storage.objects.get'], timeout=5, retry=None,
    )
    assert providers.iam.sign_blob.call_args.kwargs['name'] == f'projects/-/serviceAccounts/{SIGNER}'
    assert providers.iam.sign_blob.call_args.kwargs['timeout'] == 5
    assert providers.iam.sign_blob.call_args.kwargs['retry'] is None


def test_instructor_cannot_run_status_checks(providers, status_client):
    client, user = status_client
    user.permissions = {'instructor': True}

    assert client.get('/project/lab-files/').status_code == 403
    providers.make_files.assert_not_called()


@pytest.mark.parametrize(('failure', 'expected_status'), [
    (ServiceUnavailable('internal registration details'), 'needs_setup'),
    (PermissionDenied('private service account'), 'needs_setup'),
    (DeadlineExceeded('gRPC trace'), 'unavailable'),
])
def test_reports_catalog_problem_without_hiding_configuration(providers, status_client, failure, expected_status):
    client, _ = status_client
    providers.make_files.side_effect = failure

    response = client.get('/project/lab-files/')

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    result = response.json()['data']
    checks = _checks(result)
    assert result['status'] == expected_status
    assert checks['catalog']['status'] == expected_status
    assert all(checks[name]['status'] == 'not_checked' for name in ('bucket', 'upload_origin', 'download_signing'))
    assert str(failure) not in response.text
    providers.make_iam.assert_not_called()


def test_distinguishes_missing_cloud_storage_permissions_cors_and_signing(providers, status_client, caplog):
    client, _ = status_client
    providers.bucket.test_iam_permissions.return_value = ['storage.objects.get']
    providers.bucket.cors[0]['responseHeader'].remove('Range')
    providers.iam.sign_blob.side_effect = PermissionDenied('sensitive diagnostic details')

    response = client.get('/project/lab-files/')

    assert response.status_code == 200
    result = response.json()['data']
    checks = _checks(result)
    assert result['status'] == 'needs_setup'
    assert checks['catalog']['status'] == 'ready'
    assert checks['bucket']['status'] == 'needs_setup'
    assert checks['upload_origin']['status'] == 'needs_setup'
    assert checks['download_signing']['status'] == 'needs_setup'
    assert 'sensitive diagnostic details' not in response.text
    assert 'sensitive diagnostic details' not in caplog.text


def test_standalone_site_uses_its_own_project(providers):
    result = lab_files_status.shared_lab_files_status({'project': ENV['project']}, APP_URL)

    assert result['shared_project'] == ENV['project']
    assert result['bucket'] == 'site-project-shared-lab-files'


def test_default_credential_alias_resolves_the_actual_runtime_signer(providers, monkeypatch):
    signer = 'custom-runtime@site-project.iam.gserviceaccount.com'
    metadata_url = 'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default'
    request = Mock()
    monkeypatch.setattr(lab_files_status, 'Request', lambda: request)
    providers.creds.service_account_email = 'default'

    def refresh(bounded_request):
        bounded_request(metadata_url, timeout=30)
        providers.creds.service_account_email = signer

    providers.creds.refresh = refresh

    result = lab_files_status.shared_lab_files_status(ENV, APP_URL)

    assert _checks(result)['download_signing']['status'] == 'ready'
    assert 0 < request.call_args.kwargs['timeout'] <= 5
    assert providers.iam.sign_blob.call_args.kwargs['name'] == f'projects/-/serviceAccounts/{signer}'
