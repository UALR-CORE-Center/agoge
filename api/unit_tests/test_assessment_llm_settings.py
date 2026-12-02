from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core.exceptions import NotFound as SecretNotFound, PermissionDenied

from common.constants.database import ADMIN_INFO_DOCUMENT, DbCollections
from common.exceptions import BadRequest, NotReady
from core.assessment_llm_settings import (
    ASSESSMENT_LLM_SECRET, DEFAULT_ASSESSMENT_LLM_MODEL, AssessmentLlmProjectSettings,
)
from core.project import Project
from dependencies import admin_required, get_cloud_env
from routers import project as routes


PROJECT = 'agoge-test'
SECRET_NAME = f'projects/{PROJECT}/secrets/{ASSESSMENT_LLM_SECRET}'
ENV = {'project': PROJECT}
SECRET = 'example-assessment-key'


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
    settings = AssessmentLlmProjectSettings(ENV, project.db, secrets)
    return SimpleNamespace(project=project, secrets=secrets, settings=settings)


def test_admin_can_enable_assessment_ai_without_reading_back_key(context, monkeypatch):
    app = FastAPI()
    app.include_router(routes.project_router)
    app.dependency_overrides[get_cloud_env] = lambda: ENV
    monkeypatch.setattr(routes, 'Project', lambda *_args, **_kwargs: context.project)
    client = TestClient(app)
    submitted = {
        'assessment_llm_enabled': True,
        'assessment_llm_model': 'gpt-4o',
        'assessment_llm_api_key': SECRET,
    }

    assert client.patch('/project/', json=submitted).status_code in (401, 403)
    context.secrets.add_secret_version.assert_not_called()
    app.dependency_overrides[admin_required] = lambda: SimpleNamespace(uid='admin')

    defaults = client.get('/project/').json()['data']
    assert defaults['assessment_llm_enabled'] is False
    assert defaults['assessment_llm_model'] == DEFAULT_ASSESSMENT_LLM_MODEL
    assert defaults['assessment_llm_api_key_configured'] is False

    response = client.patch('/project/', json=submitted)
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    assert not response.content
    context.secrets.add_secret_version.assert_called_once_with(
        parent=SECRET_NAME, payload={'data': SECRET.encode()}, retry=None, timeout=5,
    )
    stored = context.project.db.update.call_args.kwargs['data']
    assert stored == {
        'assessment_llm_enabled': True,
        'assessment_llm_model': 'gpt-4o',
        'assessment_llm_api_key_version': '3',
    }
    context.project.db.get.return_value = {**ENV, **stored}
    response = client.get('/project/')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    result = response.json()['data']
    assert result['assessment_llm_enabled'] is True
    assert result['assessment_llm_model'] == 'gpt-4o'
    assert result['assessment_llm_api_key_configured'] is True
    assert 'assessment_llm_api_key' not in result
    assert 'assessment_llm_api_key_version' not in result
    assert SECRET not in response.text
    assert SECRET not in repr(context.project.logger.mock_calls)


@pytest.mark.parametrize('field,value', [
    ('assessment_llm_enabled', 'true'),
    ('assessment_llm_model', 'https://wrong.example.test'),
    ('assessment_llm_api_key', 'key with gaps'),
    ('assessment_llm_api_key', 42),
])
def test_invalid_settings_fail_before_saving(context, field, value):
    with pytest.raises(BadRequest):
        context.project.update(SimpleNamespace(uid='admin'), {field: value})
    context.secrets.add_secret_version.assert_not_called()
    context.project.db.update.assert_not_called()


def test_enabling_requires_key_and_blank_patch_preserves_existing(context):
    with pytest.raises(BadRequest, match='Configure an OpenAI API key'):
        context.settings.prepare_update(ENV, {'assessment_llm_enabled': True})
    assert context.settings.prepare_update(ENV, {'assessment_llm_api_key': ''}) == {}
    assert context.settings.prepare_update(ENV, {'assessment_llm_api_key': None}) == {}
    context.secrets.add_secret_version.assert_not_called()


def test_runtime_reads_current_configuration_and_exact_key_version(context):
    with pytest.raises(NotReady, match='disabled'):
        context.settings.runtime()
    context.secrets.access_secret_version.assert_not_called()

    context.project.db.get.return_value = {
        **ENV, 'assessment_llm_enabled': True, 'assessment_llm_model': 'gpt-4o',
        'assessment_llm_api_key_version': '3',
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


@pytest.mark.parametrize('shared', [False, True])
def test_existing_openai_key_can_be_reused(context, shared):
    env = {**ENV, 'assessment_llm_enabled': True, 'parent_project': 'agoge-shared'}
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


def test_missing_secret_resource_returns_sanitized_configuration_error(context):
    context.secrets.add_secret_version.side_effect = PermissionDenied(SECRET)
    with pytest.raises(NotReady, match='could not be saved') as error:
        context.project.update(SimpleNamespace(uid='admin'), {'assessment_llm_api_key': SECRET})
    assert SECRET not in str(error.value)
    context.project.db.update.assert_not_called()
