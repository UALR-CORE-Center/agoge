import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core.exceptions import AlreadyExists, NotFound as SecretNotFound, PermissionDenied

from common.constants.database import ADMIN_INFO_DOCUMENT, DbCollections
from common.exceptions import BadRequest, Conflict, NotReady
from core.digital_twin_broker import DigitalTwinBroker
from core.mqtt_project_settings import MqttProjectSettings
from core.project import Project
from dependencies import admin_required, get_cloud_env
from routers import project as routes


PROJECT = 'agoge-test'
SUFFIX = '.example.edu'
BASE_ENV = {'project': PROJECT, 'parent_dns_suffix': SUFFIX, 'classroom_user': 'teacher@example.edu'}
BROKER = 'mqtts://broker.example.edu:8883'
SECRET_VERSION = f'projects/{PROJECT}/secrets/agoge-mqtt-credentials/versions/3'
PASSWORD = 'stored-broker-password'
KEY = 'private-credential-key-abcdefghijk'


@pytest.fixture
def context(monkeypatch):
    for name in ('URL', 'WSS_URL', 'ADMIN_USERNAME', 'ADMIN_PASSWORD', 'CREDENTIAL_KEY', 'ALLOWED_HOSTS'):
        monkeypatch.delenv(f'AGOGE_MQTT_{name}', raising=False)

    project = object.__new__(Project)
    project.env = Mock(project=PROJECT)
    project.env.get_env.return_value = dict(BASE_ENV)
    project.db = Mock()
    project.db.get.return_value = dict(BASE_ENV)
    transaction = Mock()
    project.db.transaction.side_effect = lambda func: func(transaction)
    project.logger = Mock()

    secret = project.env.secret_client
    secret.add_secret_version.return_value.name = SECRET_VERSION
    settings = MqttProjectSettings(PROJECT, project.db, secret)
    settings.document.get.return_value.exists = False
    query = project.db.db.collection.return_value.where.return_value.limit.return_value
    query.get.return_value = []
    return SimpleNamespace(project=project, settings=settings, secret=secret, transaction=transaction, query=query)


@pytest.mark.parametrize('secret_state', ['existing', 'missing', 'concurrent'])
def test_admin_settings_write_only_secrets_and_read_current_values(context, monkeypatch, secret_state):
    app = FastAPI()
    app.include_router(routes.project_router)
    app.dependency_overrides[get_cloud_env] = lambda: BASE_ENV
    monkeypatch.setattr(routes, 'Project', lambda *_args, **_kwargs: context.project)
    client = TestClient(app)
    patch = {
        'mqtt_url': BROKER,
        'mqtt_admin_username': 'manager',
        'mqtt_admin_password': PASSWORD,
        'mqtt_credential_key': KEY,
    }

    assert client.get('/project/').status_code in (401, 403)
    assert client.patch('/project/', json=patch).status_code in (401, 403)
    context.secret.add_secret_version.assert_not_called()
    app.dependency_overrides[admin_required] = lambda: SimpleNamespace(uid='admin')
    if secret_state != 'existing':
        context.secret.add_secret_version.side_effect = [
            SecretNotFound('Dedicated secret is missing'), SimpleNamespace(name=SECRET_VERSION),
        ]
    if secret_state == 'concurrent':
        context.secret.create_secret.side_effect = AlreadyExists('Another request created the secret')

    saved = client.patch('/project/', json=patch)
    assert saved.status_code == 200
    assert not saved.content
    if secret_state == 'existing':
        context.secret.create_secret.assert_not_called()
        context.secret.add_secret_version.assert_called_once()
    else:
        assert [request[0] for request in context.secret.mock_calls] == [
            'add_secret_version', 'create_secret', 'add_secret_version',
        ]
        context.secret.create_secret.assert_called_once_with(
            parent=f'projects/{PROJECT}', secret_id='agoge-mqtt-credentials',
            secret={'replication': {'automatic': {}}}, retry=None, timeout=5,
        )
    write_call = context.transaction.set.call_args
    assert write_call.args[0] == context.settings.document
    stored = write_call.args[1]
    assert stored['secret_version'] == '3'
    assert 'mqtt_admin_password' not in stored and 'mqtt_credential_key' not in stored
    assert json.loads(context.secret.add_secret_version.call_args.kwargs['payload']['data']) == {
        'mqtt_admin_password': PASSWORD, 'mqtt_credential_key': KEY,
    }

    context.settings.document.get.return_value.exists = True
    context.settings.document.get.return_value.to_dict.return_value = stored
    response = client.get('/project/')
    assert response.headers['cache-control'] == 'no-store'
    assert response.json()['data']['mqtt_url'] == BROKER
    assert response.json()['data']['mqtt_admin_password_configured'] is True
    assert response.json()['data']['mqtt_credential_key_configured'] is True
    assert 'secret_version' not in response.text
    assert PASSWORD not in response.text and KEY not in response.text
    assert PASSWORD not in repr(context.project.logger.mock_calls)


def test_mqtt_write_permission_failure_is_sanitized(context):
    context.secret.add_secret_version.side_effect = PermissionDenied(PASSWORD)
    with pytest.raises(NotReady, match='Secret Version Adder') as error:
        context.project.update(SimpleNamespace(uid='admin'), {'mqtt_admin_password': PASSWORD})

    assert 'agoge-mqtt-credentials' in str(error.value)
    assert PASSWORD not in str(error.value)
    context.secret.create_secret.assert_not_called()
    context.transaction.set.assert_not_called()


def test_existing_environment_credentials_are_not_sent_to_new_location(context, monkeypatch):
    monkeypatch.setenv('AGOGE_MQTT_ADMIN_PASSWORD', PASSWORD)
    monkeypatch.setenv('AGOGE_MQTT_URL', BROKER)
    with pytest.raises(BadRequest, match='Enter the broker management password'):
        context.settings.prepare_update({}, {'mqtt_url': 'mqtts://replacement.example.edu'}, SUFFIX)
    with pytest.raises(BadRequest, match='approved'):
        context.settings.prepare_update({}, {
            'mqtt_url': 'mqtts://broker.example.edu.attacker.test', 'mqtt_admin_password': 'new',
        }, SUFFIX)
    context.secret.add_secret_version.assert_not_called()


def test_open_sessions_and_parallel_edits_prevent_broker_settings_commit(context):
    context.query.get.return_value = [Mock()]
    with pytest.raises(Conflict, match='End all open'):
        context.settings.prepare_update({}, {'mqtt_admin_password': PASSWORD}, SUFFIX)
    context.secret.add_secret_version.assert_not_called()
    context.query.get.return_value = []

    updates = context.settings.prepare_update({}, {'mqtt_url': BROKER, 'mqtt_admin_password': PASSWORD}, SUFFIX)
    context.query.get.return_value = [Mock()]
    with pytest.raises(Conflict, match='End all open'):
        context.settings.commit({}, updates, context.transaction)
    context.transaction.set.assert_not_called()

    context.settings.document.get.return_value.exists = True
    context.settings.document.get.return_value.to_dict.return_value = {'revision': 'newer'}
    with pytest.raises(Conflict, match='Reload'):
        context.settings.commit({}, updates, context.transaction)
    context.transaction.set.assert_not_called()


def test_secret_access_uses_immutable_version_and_preserves_deployment_fallback(context, monkeypatch):
    monkeypatch.setenv('AGOGE_MQTT_URL', BROKER)
    monkeypatch.setenv('AGOGE_MQTT_ADMIN_USERNAME', 'manager')
    monkeypatch.setenv('AGOGE_MQTT_CREDENTIAL_KEY', KEY)
    stored = {'secret_version': '3', 'mqtt_admin_password_configured': True, 'revision': 'saved'}
    context.settings.document.get.return_value.exists = True
    context.settings.document.get.return_value.to_dict.return_value = stored
    context.secret.access_secret_version.return_value.payload.data = json.dumps({'mqtt_admin_password': PASSWORD}).encode()

    broker = DigitalTwinBroker.from_project(context.settings)
    assert broker.settings_revision == 'saved'
    assert broker.broker_url == BROKER
    context.secret.access_secret_version.assert_called_once_with(name=SECRET_VERSION, timeout=5)

    context.secret.access_secret_version.side_effect = PermissionDenied(PASSWORD)
    with pytest.raises(NotReady, match='could not be read') as error:
        DigitalTwinBroker.from_project(context.settings)
    assert PASSWORD not in str(error.value)


def test_clearing_classroom_account_persists_only_changed_field(context):
    context.project.update(SimpleNamespace(uid='admin'), {'classroom_user': None})
    context.project.db.update.assert_called_once_with(
        DbCollections.ADMIN_INFO, doc_id=ADMIN_INFO_DOCUMENT, data={'classroom_user': None},
    )
