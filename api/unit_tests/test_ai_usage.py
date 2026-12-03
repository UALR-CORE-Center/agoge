from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.cloud.firestore import Increment
import pytest

from common.constants.database import DbCollections, DbOperators
from common.models.users import AgogeUser
from core import ai_usage
from core.ai_usage import AiTokens, AiUsage
from dependencies import get_cloud_env, get_current_user
from routers import project as project_routes


USAGE_ENDPOINT = '/project/ai-usage/'


@pytest.mark.parametrize('usage', [
    SimpleNamespace(prompt_tokens=12, completion_tokens=8, total_tokens=20),
    {'input_tokens': 12, 'output_tokens': 8, 'total_tokens': 20},
])
def test_provider_metadata_normalizes_to_input_output_and_total_tokens(usage):
    assert AiTokens.from_provider(usage) == AiTokens(12, 8, 20)


@pytest.mark.parametrize('usage', [
    None, {'input_tokens': 0, 'output_tokens': 0},
    {'input_tokens': -1, 'output_tokens': 2, 'total_tokens': 1},
    {'input_tokens': False, 'output_tokens': 0, 'total_tokens': 0},
    {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 1 << 63},
])
def test_missing_or_invalid_metrics_are_unknown(usage):
    assert AiTokens.from_provider(usage) is None


def test_daily_document_keys_and_atomic_counts(monkeypatch):
    today = date(2026, 12, 2)
    monkeypatch.setattr(ai_usage, '_utc_today', lambda: today)
    db = Mock()
    service = AiUsage(db)
    collection = db.db.collection.return_value
    write = collection.document.return_value.set

    service.record_provider_call(feature='assessment_generation', model='gpt-example', outcome='succeeded', usage={
        'prompt_tokens': 12, 'completion_tokens': 8, 'total_tokens': 20, 'prompt': 'private',
    })
    service.record_provider_call(feature='assessment_generation', model='gpt-example', outcome='failed')
    service.record_provider_call(feature='rubric_generation', model='gpt-example', outcome='refused')
    today = date(2026, 12, 3)
    service.record_provider_call(feature='assessment_generation', model='gpt-example', outcome='succeeded')

    assert all(call.args == (DbCollections.AI_USAGE.value,) for call in db.db.collection.call_args_list)
    keys = [call.args[0] for call in collection.document.call_args_list]
    assert keys[0] == keys[1]
    assert len(set(keys)) == 3
    assert all(call.kwargs == {'merge': True, 'retry': None, 'timeout': 5} for call in write.call_args_list)

    first, second, third, _ = [call.args[0] for call in write.call_args_list]
    assert first['day'] == '2026-12-02'
    assert first['feature'] == 'assessment_generation'
    assert first['model'] == 'gpt-example'
    increments = {field: value.value for field, value in first.items() if isinstance(value, Increment)}
    assert increments == {'requests': 1, 'succeeded': 1, 'input_tokens': 12, 'output_tokens': 8, 'total_tokens': 20}
    assert set(first) == set(increments) | {'day', 'feature', 'model'}
    assert second['failed'].value == second['requests_without_token_usage'].value == 1
    assert third['refused'].value == 1


def test_token_shaped_model_label_is_redacted_in_usage(monkeypatch):
    monkeypatch.setattr(ai_usage, '_utc_today', lambda: date(2026, 12, 2))
    db = Mock()
    AiUsage(db).record_provider_call(feature='assessment_generation', model='sk-test-key', outcome='failed')
    write = db.db.collection.return_value.document.return_value.set
    assert write.call_args.args[0]['model'] == 'unknown'


def test_usage_outage_logs_only_failure_type(monkeypatch):
    logger = Mock()
    monkeypatch.setattr(ai_usage, 'logger', logger)
    db = Mock()
    db.db.collection.side_effect = RuntimeError('private cloud credentials')
    AiUsage(db).record_provider_call(feature='assessment_generation', model='gpt-example', outcome='succeeded')
    logger.warning.assert_called_once_with('Could not record AI usage.', error_type='RuntimeError')


def test_summary_uses_inclusive_utc_date_range_and_groups_totals(monkeypatch):
    monkeypatch.setattr(ai_usage, '_utc_today', lambda: date(2026, 12, 2))
    db = Mock()
    db.query.return_value = [
        {'day': '2026-12-01', 'feature': 'assessment_generation', 'model': 'gpt-example',
         'requests': 2, 'succeeded': 2, 'input_tokens': 20, 'output_tokens': 10, 'total_tokens': 30},
        {'day': '2026-12-02', 'feature': 'assessment_generation', 'model': 'gpt-example',
         'requests': 1, 'failed': 1, 'requests_without_token_usage': 1},
        {'day': '2026-12-02', 'feature': 'rubric_generation', 'model': 'gpt-example',
         'requests': 1, 'refused': 1, 'input_tokens': 2, 'output_tokens': 1, 'total_tokens': 3},
    ]

    summary = AiUsage(db).summary(30)

    db.query.assert_called_once_with(DbCollections.AI_USAGE, filters=[
        ('day', DbOperators.GREATER_THAN_EQ, '2026-11-03'),
        ('day', DbOperators.LESS_THAN_EQ, '2026-12-02'),
    ])
    assert (summary['date_from'], summary['date_to']) == ('2026-11-03', '2026-12-02')
    assert summary['totals'] == {
        'requests': 4, 'succeeded': 2, 'failed': 1, 'refused': 1,
        'input_tokens': 22, 'output_tokens': 11, 'total_tokens': 33, 'requests_without_token_usage': 1,
    }
    assessment, rubric = summary['breakdown']
    assert assessment['feature'] == 'assessment_generation'
    assert assessment['model'] == 'gpt-example'
    assert assessment['requests'] == 3
    assert rubric['feature'] == 'rubric_generation'
    assert rubric['requests'] == 1


def test_usage_endpoint_is_admin_only_and_bounds_the_report(monkeypatch):
    user = AgogeUser(uid='instructor', email='instructor@example.edu', permissions={'instructor': True})
    env = {'project': 'tenant-site'}
    db = Mock()
    db.query.return_value = []
    project = Mock(return_value=SimpleNamespace(db=db))
    monkeypatch.setattr(project_routes, 'Project', project)
    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_cloud_env] = lambda: env
    client = TestClient(app)

    assert client.get(USAGE_ENDPOINT).status_code == 403
    project.assert_not_called()
    user.permissions = {'admin': True}
    assert client.get(USAGE_ENDPOINT, params={'days': 0}).status_code == 422
    assert client.get(USAGE_ENDPOINT, params={'days': 91}).status_code == 422
    project.assert_not_called()

    response = client.get(USAGE_ENDPOINT, params={'days': 1, 'project': 'unrelated-project'})
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    usage = response.json()['data']
    assert usage['date_to'] == usage['date_from']
    assert usage['totals']['requests'] == 0
    assert usage['breakdown'] == []
    project.assert_called_once_with(env)

    db.query.side_effect = RuntimeError('private cloud credentials')
    response = client.get(USAGE_ENDPOINT)
    assert response.status_code == 503
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.json()['detail'] == 'AI usage is temporarily unavailable.'
