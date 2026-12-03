from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core.exceptions import AlreadyExists, NotFound as SecretNotFound, PermissionDenied
from google.rpc.error_details_pb2 import ErrorInfo

from common.constants.database import ADMIN_INFO_DOCUMENT, DbCollections
from common.exceptions import BadRequest, NotReady
from core.ai_settings import (
    AI_OPENAI_SECRET, DEFAULT_AI_MODEL, AiProjectSettings,
)
from core.project import Project
from dependencies import admin_required, get_cloud_env
from routers import project as routes


PROJECT = 'agoge-test'
SECRET_NAME = f'projects/{PROJECT}/secrets/{AI_OPENAI_SECRET}'
ENV = {'project': PROJECT}
SECRET = 'example-openai-key'


@pytest.fixture
def context():
    project = object.__new__(Project)
    project.env = Mock(project=PROJECT)
    project.env.get_env.return_value = dict(ENV)
    project.db = Mock()
    project.db.get.return_value = dict(ENV)
    project.db.db.collection.return_value.document.return_value.get.return_value.exists = False
    project.logger = Mock()
    secrets = project.env.secret_client
    secrets.access_secret_version.side_effect = SecretNotFound('Key is not configured')
    secrets.add_secret_version.return_value.name = f'{SECRET_NAME}/versions/3'
    settings = AiProjectSettings(ENV, project.db, secrets)
    return SimpleNamespace(project=project, secrets=secrets, settings=settings)


def test_admin_can_enable_ai_integration_without_reading_back_key(context, monkeypatch):
    app = FastAPI()
    app.include_router(routes.project_router)
    app.dependency_overrides[get_cloud_env] = lambda: ENV
    monkeypatch.setattr(routes, 'Project', lambda *_args, **_kwargs: context.project)
    client = TestClient(app)
    submitted = {
        'ai_enabled': True,
        'ai_model': 'gpt-4o',
        'ai_api_key': SECRET,
    }

    assert client.patch('/project/', json=submitted).status_code in (401, 403)
    context.secrets.add_secret_version.assert_not_called()
    app.dependency_overrides[admin_required] = lambda: SimpleNamespace(uid='admin')

    defaults = client.get('/project/').json()['data']
    assert defaults['ai_enabled'] is False
    assert defaults['ai_model'] == DEFAULT_AI_MODEL
    assert defaults['ai_api_key_configured'] is False

    response = client.patch('/project/', json=submitted)
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    assert not response.content
    context.secrets.add_secret_version.assert_called_once_with(
        parent=SECRET_NAME, payload={'data': SECRET.encode()}, retry=None, timeout=5,
    )
    context.secrets.create_secret.assert_not_called()
    stored = context.project.db.update.call_args.kwargs['data']
    assert stored == {
        'ai_enabled': True,
        'ai_model': 'gpt-4o',
        'ai_api_key_version': '3',
    }
    context.project.db.get.return_value = {**ENV, **stored}
    response = client.get('/project/')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    result = response.json()['data']
    assert result['ai_enabled'] is True
    assert result['ai_model'] == 'gpt-4o'
    assert result['ai_api_key_configured'] is True
    assert {'ai_api_key', 'ai_api_key_version', 'assessment_llm_api_key_version'}.isdisjoint(result)
    assert SECRET not in response.text
    assert SECRET not in repr(context.project.logger.mock_calls)


@pytest.mark.parametrize('field,value', [
    ('ai_enabled', 'true'),
    ('ai_model', 'https://wrong.example.test'),
    ('ai_api_key', 'key with gaps'),
    ('ai_api_key', 42),
])
def test_invalid_settings_fail_before_saving(context, field, value):
    with pytest.raises(BadRequest):
        context.project.update(SimpleNamespace(uid='admin'), {field: value})
    context.secrets.add_secret_version.assert_not_called()
    context.project.db.update.assert_not_called()


def test_enabling_requires_key_and_blank_patch_preserves_existing(context):
    with pytest.raises(BadRequest, match='Configure an OpenAI API key'):
        context.settings.prepare_update(ENV, {'ai_enabled': True})
    assert context.settings.prepare_update(ENV, {'ai_api_key': ''}) == {}
    assert context.settings.prepare_update(ENV, {'ai_api_key': None}) == {}
    context.secrets.add_secret_version.assert_not_called()


def test_runtime_reads_current_configuration_and_exact_key_version(context):
    with pytest.raises(NotReady, match='disabled'):
        context.settings.runtime()
    context.secrets.access_secret_version.assert_not_called()

    context.project.db.get.return_value = {
        **ENV, 'ai_enabled': True, 'ai_model': 'gpt-4o',
        'ai_api_key_version': '3',
    }
    context.secrets.access_secret_version.side_effect = None
    context.secrets.access_secret_version.return_value.payload.data = SECRET.encode()
    current = context.settings.runtime()
    assert current.model == 'gpt-4o' and current.api_key == SECRET
    assert SECRET not in repr(current)
    context.project.db.get.assert_called_with(DbCollections.ADMIN_INFO, doc_id=ADMIN_INFO_DOCUMENT)
    context.secrets.access_secret_version.assert_called_once_with(
        name=f'{SECRET_NAME}/versions/3', retry=None, timeout=5,
    )

    context.secrets.access_secret_version.side_effect = PermissionDenied(SECRET)
    with pytest.raises(NotReady, match='could not be read') as error:
        context.settings.runtime()
    assert SECRET not in str(error.value)
    assert context.secrets.access_secret_version.call_count == 2


def test_legacy_settings_and_pinned_secret_are_reused(context):
    legacy = {
        **ENV, 'assessment_llm_enabled': True, 'assessment_llm_model': 'gpt-4o',
        'assessment_llm_api_key_version': '7',
    }
    context.project.db.get.return_value = legacy
    context.secrets.access_secret_version.side_effect = None
    context.secrets.access_secret_version.return_value.payload.data = SECRET.encode()

    assert context.settings.public_settings(legacy) == {
        'ai_enabled': True, 'ai_model': 'gpt-4o', 'ai_api_key_configured': True,
    }
    context.secrets.access_secret_version.assert_not_called()
    current = context.settings.runtime()
    assert current.model == 'gpt-4o' and current.api_key == SECRET
    context.secrets.access_secret_version.assert_called_once_with(
        name=f'projects/{PROJECT}/secrets/agoge-assessment-openai-api-key/versions/7',
        retry=None, timeout=5,
    )


def test_generic_admin_updates_take_precedence_over_legacy_settings(context):
    legacy = {
        **ENV, 'assessment_llm_enabled': True, 'assessment_llm_model': 'gpt-4o',
        'assessment_llm_api_key_version': '7',
    }
    context.secrets.access_secret_version.side_effect = None
    context.secrets.access_secret_version.return_value.payload.data = SECRET.encode()
    updates = context.settings.prepare_update(legacy, {
        'ai_enabled': False, 'ai_model': 'gpt-4o-mini', 'ai_api_key': SECRET,
    })
    current = {**legacy, **updates}
    context.project.db.get.return_value = current
    assert context.settings.public_settings(current) == {
        'ai_enabled': False, 'ai_model': 'gpt-4o-mini', 'ai_api_key_configured': True,
    }
    with pytest.raises(NotReady, match='disabled'):
        context.settings.runtime()
    context.secrets.access_secret_version.assert_not_called()
    current['ai_enabled'] = True
    assert context.settings.runtime().model == 'gpt-4o-mini'
    context.secrets.access_secret_version.assert_called_once_with(
        name=f'{SECRET_NAME}/versions/3', retry=None, timeout=5,
    )


@pytest.mark.parametrize('shared', [False, True])
def test_existing_openai_key_can_be_reused(context, shared):
    env = {**ENV, 'ai_enabled': True, 'parent_project': 'agoge-shared'}
    if shared:
        env['shared_api_secrets'] = ['openai_api_key']
    context.project.db.get.return_value = env
    context.secrets.access_secret_version.side_effect = None
    context.secrets.access_secret_version.return_value.payload.data = SECRET.encode()

    assert context.settings.runtime().api_key == SECRET
    key_project = env['parent_project'] if shared else PROJECT
    context.secrets.access_secret_version.assert_called_once_with(
        name=f'projects/{key_project}/secrets/openai_api_key/versions/latest', retry=None, timeout=5,
    )


@pytest.mark.parametrize('concurrent_creation', [False, True])
def test_first_key_save_creates_missing_secret_before_storing_version(context, concurrent_creation):
    context.project.db.get.return_value = {
        **ENV, 'parent_project': 'agoge-shared', 'shared_api_secrets': ['openai_api_key'],
    }
    context.secrets.add_secret_version.side_effect = [
        SecretNotFound('Dedicated secret is missing'),
        context.secrets.add_secret_version.return_value,
    ]
    if concurrent_creation:
        context.secrets.create_secret.side_effect = AlreadyExists('Another request created the secret')

    context.project.update(SimpleNamespace(uid='admin'), {'ai_enabled': True, 'ai_api_key': SECRET})

    assert [request[0] for request in context.secrets.mock_calls] == [
        'add_secret_version', 'create_secret', 'add_secret_version',
    ]
    create_kwargs = context.secrets.create_secret.call_args.kwargs
    create = create_kwargs.get('request', create_kwargs)
    assert create['parent'] == f'projects/{PROJECT}'
    assert create['secret_id'] == AI_OPENAI_SECRET
    assert create['secret']['replication'] == {'automatic': {}}
    assert SECRET not in repr(create)
    assert context.secrets.add_secret_version.call_args_list == [
        call(parent=SECRET_NAME, payload={'data': SECRET.encode()}, retry=None, timeout=5),
    ] * 2
    context.project.db.update.assert_called_once_with(
        DbCollections.ADMIN_INFO, doc_id=ADMIN_INFO_DOCUMENT,
        data={'ai_enabled': True, 'ai_api_key_version': '3'},
    )


def test_secret_version_permission_error_is_actionable_and_sanitized(context):
    context.secrets.add_secret_version.side_effect = PermissionDenied(SECRET)
    with pytest.raises(NotReady, match='Secret Version Adder|secretVersionAdder') as error:
        context.project.update(SimpleNamespace(uid='admin'), {'ai_api_key': SECRET})
    assert AI_OPENAI_SECRET in str(error.value)
    assert SECRET not in str(error.value)
    context.secrets.create_secret.assert_not_called()
    context.project.db.update.assert_not_called()


def test_secret_creation_permission_error_is_actionable_and_sanitized(context):
    context.secrets.add_secret_version.side_effect = SecretNotFound('Dedicated secret is missing')
    context.secrets.create_secret.side_effect = PermissionDenied(SECRET)

    with pytest.raises(NotReady, match=r'(?i)create') as error:
        context.project.update(SimpleNamespace(uid='admin'), {'ai_api_key': SECRET})

    assert AI_OPENAI_SECRET in str(error.value)
    assert SECRET not in str(error.value)
    context.secrets.add_secret_version.assert_called_once()
    context.project.db.update.assert_not_called()


def test_disabled_secret_manager_returns_enablement_guidance(context):
    context.secrets.add_secret_version.side_effect = PermissionDenied(
        SECRET, error_info=ErrorInfo(reason='SERVICE_DISABLED'),
    )
    with pytest.raises(NotReady, match=f'Enable the Secret Manager API in {PROJECT}') as error:
        context.project.update(SimpleNamespace(uid='admin'), {'ai_api_key': SECRET})

    assert SECRET not in str(error.value)
    context.secrets.create_secret.assert_not_called()
    context.project.db.update.assert_not_called()
