from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core.exceptions import PermissionDenied

from common.exceptions.agoge import Conflict, NotReady
from common.models.users import AgogeUser
from dependencies import get_current_user
from routers.lab_files import get_lab_files, lab_files_router


FILE_ID = 'a' * 32
VERSION_ID = 'b' * 32
UPLOAD = {'filename': 'controller.img.xz', 'size': 1024, 'crc32c': 'AAAAAA==', 'change_note': 'Initial image'}


@pytest.fixture
def lab_files_api():
    app = FastAPI()
    app.include_router(lab_files_router)
    user = AgogeUser(uid='teacher', email='teacher@example.edu', permissions={'instructor': True})
    service = Mock()
    service_factory = Mock(return_value=service)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_lab_files] = lambda: service_factory()
    return TestClient(app), user, service, service_factory


@pytest.mark.parametrize('method, path', [
    ('GET', '/lab-files/'),
    ('POST', '/lab-files/'),
    ('POST', f'/lab-files/{FILE_ID}/checkout/'),
    ('POST', f'/lab-files/{FILE_ID}/cancel/'),
    ('POST', f'/lab-files/{FILE_ID}/uploads/'),
    ('POST', f'/lab-files/{FILE_ID}/uploads/{VERSION_ID}/complete/'),
    ('GET', f'/lab-files/{FILE_ID}/versions/'),
    ('GET', f'/lab-files/{FILE_ID}/versions/{VERSION_ID}/download/'),
    ('POST', f'/lab-files/{FILE_ID}/versions/{VERSION_ID}/restore/'),
    ('POST', f'/lab-files/{FILE_ID}/copy/'),
])
def test_student_cannot_access_lab_file_operations(lab_files_api, method, path):
    client, user, _, service_factory = lab_files_api
    user.permissions = {'student': True}

    assert client.request(method, path).status_code == 403
    service_factory.assert_not_called()


def test_resumable_url_is_uncacheable_and_uses_request_origin(lab_files_api):
    client, user, service, _ = lab_files_api
    origin = 'https://app.example.edu'
    session = {'upload_id': VERSION_ID, 'upload_url': 'https://storage.googleapis.com/session?upload_id=test'}
    service.begin_upload.return_value = session

    response = client.post(f'/lab-files/{FILE_ID}/uploads/', json=UPLOAD, headers={'Origin': origin})

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.json()['data'] == session
    service.begin_upload.assert_called_once_with(FILE_ID, user, UPLOAD, origin)


@pytest.mark.parametrize('changes', [
    {'size': True}, {'filename': '../file.img'}, {'crc32c': '^^^^^^=='}, {'upload_url': 'https://example.edu'},
])
def test_invalid_upload_parameters_never_begin_cloud_upload(lab_files_api, changes):
    client, _, service, _ = lab_files_api

    response = client.post(f'/lab-files/{FILE_ID}/uploads/', json={**UPLOAD, **changes})

    assert response.status_code == 422
    service.begin_upload.assert_not_called()


def test_upload_reconciliation_distinguishes_incomplete_from_superseded(lab_files_api):
    client, _, service, _ = lab_files_api
    path = f'/lab-files/{FILE_ID}/uploads/{VERSION_ID}/complete/'
    service.finish_upload.side_effect = [NotReady('Still uploading.'), Conflict('Checkout replaced.')]

    incomplete = client.post(path)
    assert incomplete.status_code == 409
    assert incomplete.headers['Cache-Control'] == 'no-store'
    assert incomplete.json()['detail'] == {'code': 'lab_file_upload_incomplete', 'message': 'Still uploading.'}

    replaced = client.post(path)
    assert replaced.status_code == 409
    assert replaced.json()['detail'] == 'Checkout replaced.'


def test_shared_download_scope_does_not_accept_project_names(lab_files_api):
    client, user, service, _ = lab_files_api
    service.download.return_value = {'url': 'https://storage.googleapis.com/download'}
    path = f'/lab-files/{FILE_ID}/versions/{VERSION_ID}/download/'

    assert client.get(path, params={'source': 'another-project'}).status_code == 422
    response = client.get(path, params={'source': 'shared'})

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    service.download.assert_called_once_with(FILE_ID, VERSION_ID, user, 'shared')


@pytest.mark.parametrize('source', ['site', 'shared'])
def test_copy_advances_the_same_request_id(lab_files_api, source):
    client, user, service, _ = lab_files_api
    service.copy.return_value = {'status': 'copying'}

    response = client.post(f'/lab-files/{FILE_ID}/copy/', json={
        'name': 'New controller', 'request_id': VERSION_ID, 'source': source,
    })

    assert response.json()['data'] == {'status': 'copying'}
    service.copy.assert_called_once_with(FILE_ID, 'New controller', user, VERSION_ID, source=source)


def test_checkout_conflict_and_provider_error_surface_safely(lab_files_api):
    client, _, service, _ = lab_files_api
    service.checkout.side_effect = Conflict('This file is checked out.')
    service.begin_upload.side_effect = PermissionDenied('https://storage.googleapis.com/session?upload_id=private')

    conflict = client.post(f'/lab-files/{FILE_ID}/checkout/')
    upload = client.post(f'/lab-files/{FILE_ID}/uploads/', json=UPLOAD)

    assert conflict.status_code == 409
    assert conflict.json()['detail'] == 'This file is checked out.'
    assert upload.status_code == 503
    assert 'upload_id' not in upload.text
