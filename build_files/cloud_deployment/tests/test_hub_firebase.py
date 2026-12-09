from unittest.mock import MagicMock, Mock

import pytest

from cloud_deployment.operations.app_install_updates import hub_firebase as hub
from common.exceptions import AgogeValidationError


PROJECT = 'hub-project'
FIREBASE = 'https://firebase.googleapis.com/v1beta1/projects/hub-project'
OPERATION = 'https://firebase.googleapis.com/v1beta1/operations/registration'
CONFIG = 'https://identitytoolkit.googleapis.com/admin/v2/projects/hub-project/config'
INITIALIZE = 'https://identitytoolkit.googleapis.com/v2/projects/hub-project/identityPlatform:initializeAuth'
ACTIVE = {'projectId': PROJECT, 'state': 'ACTIVE'}
ENABLED = {'name': f'projects/{PROJECT}/config', 'subtype': 'IDENTITY_PLATFORM'}


def response(data, status=200):
    return Mock(status_code=status, json=Mock(return_value=data))


def missing():
    return response({'error': {'status': 'NOT_FOUND'}}, 404)


@pytest.fixture
def request_api(monkeypatch):
    credentials = Mock(return_value=(object(), 'tenant-project'))
    monkeypatch.setattr(hub.google.auth, 'default', credentials)
    session = MagicMock()
    monkeypatch.setattr(hub, 'AuthorizedSession', Mock(return_value=session))
    monkeypatch.setattr(hub.time, 'sleep', Mock())
    request = session.__enter__.return_value.request
    yield request
    assert credentials.call_args.kwargs['quota_project_id'] == PROJECT
    for call in request.call_args_list:
        assert call.kwargs['allow_redirects'] is False
        assert call.kwargs['json'] == ({} if call.args[0] == 'POST' else None)


def test_new_project_waits_for_firebase_before_initializing_auth(request_api):
    request_api.side_effect = [
        missing(), response({'name': 'operations/registration'}), response({'done': True}),
        response(ACTIVE), missing(), response({}), response(ENABLED),
    ]
    hub.ensure_hub_firebase(PROJECT)
    assert [call.args for call in request_api.call_args_list] == [
        ('GET', FIREBASE), ('POST', FIREBASE + ':addFirebase'), ('GET', OPERATION), ('GET', FIREBASE),
        ('GET', CONFIG), ('POST', INITIALIZE), ('GET', CONFIG),
    ]


@pytest.mark.parametrize('subtype', ['FIREBASE_AUTH', 'IDENTITY_PLATFORM'])
def test_existing_auth_is_never_upgraded_or_reconfigured(request_api, subtype):
    request_api.side_effect = [response(ACTIVE), response(dict(ENABLED, subtype=subtype))]
    hub.ensure_hub_firebase(PROJECT)
    assert [call.args for call in request_api.call_args_list] == [('GET', FIREBASE), ('GET', CONFIG)]


def test_existing_project_without_auth_accepts_concurrent_initialization_after_verification(request_api):
    request_api.side_effect = [
        response(ACTIVE), response({'error': {'message': 'CONFIGURATION_NOT_FOUND'}}, 400),
        response({'error': {'status': 'ALREADY_EXISTS'}}, 409), response(ENABLED),
    ]
    hub.ensure_hub_firebase(PROJECT)
    assert [call.args for call in request_api.call_args_list] == [
        ('GET', FIREBASE), ('GET', CONFIG), ('POST', INITIALIZE), ('GET', CONFIG),
    ]


@pytest.mark.parametrize('error', [
    response({'error': {'status': 'PERMISSION_DENIED'}}, 403),
    response({'error': {'message': 'INVALID_ARGUMENT'}}, 400),
    response({}, 404),
    response({}),
])
def test_failed_or_ambiguous_auth_read_does_not_initialize(request_api, error):
    request_api.side_effect = [response(ACTIVE), error]
    with pytest.raises(AgogeValidationError):
        hub.ensure_hub_firebase(PROJECT)
    assert request_api.call_count == 2


def test_unaccepted_terms_are_actionable(request_api):
    request_api.side_effect = [missing(), response({'error': {'status': 'PERMISSION_DENIED'}}, 403)]
    with pytest.raises(AgogeValidationError, match='Firebase Terms of Service'):
        hub.ensure_hub_firebase(PROJECT)


def test_registration_failure_stops_before_auth(request_api):
    request_api.side_effect = [
        missing(), response({'name': 'operations/registration'}),
        response({'done': True, 'error': {'message': 'Registration denied'}}),
    ]
    with pytest.raises(AgogeValidationError, match='Registration denied'):
        hub.ensure_hub_firebase(PROJECT)
    assert request_api.call_count == 3


def test_registration_timeout_is_bounded(request_api, monkeypatch):
    request_api.side_effect = [missing(), response({'name': 'operations/registration'})]
    monkeypatch.setattr(hub.time, 'monotonic', Mock(side_effect=[0, 301]))
    with pytest.raises(AgogeValidationError, match='Timed out'):
        hub.ensure_hub_firebase(PROJECT)


def test_initialization_must_be_verified(request_api):
    request_api.side_effect = [response(ACTIVE), missing(), response({}), missing()]
    with pytest.raises(AgogeValidationError, match='Cannot verify Firebase Authentication'):
        hub.ensure_hub_firebase(PROJECT)


@pytest.mark.parametrize('project', [dict(ACTIVE, state='DELETED'), dict(ACTIVE, projectId='tenant-project')])
def test_inactive_or_wrong_firebase_project_stops_before_auth(request_api, project):
    request_api.side_effect = [response(project)]
    with pytest.raises(AgogeValidationError, match='active Firebase project'):
        hub.ensure_hub_firebase(PROJECT)
    assert request_api.call_count == 1


def test_numeric_auth_config_and_expired_registration_operation_are_verified(request_api):
    request_api.side_effect = [
        missing(), response({'name': 'operations/registration'}), missing(),
        response(dict(ACTIVE, projectNumber='12345')), response(dict(ENABLED, name='projects/12345/config')),
    ]
    hub.ensure_hub_firebase(PROJECT)
    assert request_api.call_count == 5
