from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from common.constants.database import DbCollections
from common.exceptions import AgogeValidationError, BadRequest, Forbidden, ServiceUnavailable
from common.models.agoge import AssessmentModel, CatalogEditModel, CatalogModel, WorkoutModel
from common.models.assessment import AssessmentHttpCheck
from common.models.model_validators.model_validator import ModelValidator
from core.ai_settings import AiConfiguration
from core.specifications.lab_spec_edit import AssessmentTarget, LabSpecsEdit
from core.specifications.utilities.spec_import import portable_spec
from core.workout import Workout
from dependencies import get_cloud_env, teacher_required
from routers import lab_specs as routes
from utilities.infrastructure_as_code.object_validators.assessment import AssessmentValidator
from utilities.llm import ai_client, assessment_generator


CHECK = {
    'id': 'check-web',
    'kind': 'http_response',
    'title': 'Service responds',
    'instructions': 'Make the lab service health page respond successfully.',
    'server': 'web',
    'port': 8080,
    'path': '/health',
    'expected_status': 200,
}
DRAFT = {
    'id': 'web-lab',
    'edit_id': 'draftcheck',
    'build_type': 'unit',
    'discriminator': 'abcd',
    'version': '1',
    'summary': {'name': 'Web Lab', 'description': 'Practice checking web service availability.'},
    'instructor_id': ['teacher@example.com'],
    'draft_owner_uid': 'teacher',
    'servers': [{'name': 'web', 'image': 'image-web-template', 'details': {'os': 'linux'}}],
}
TEACHER = SimpleNamespace(uid='teacher', is_admin=False)
ENDPOINT = '/lab-specs/edit/draftcheck/assessment/generate/'


@pytest.mark.parametrize('changes', [
    {'port': 22}, {'port': '8080'}, {'path': '/admin'}, {'path': '/../health'},
    {'path': '//elsewhere.example/health'}, {'path': 'http://elsewhere.example'},
    {'path': '/health?secret=1'}, {'path': '/%68ealth'}, {'path': '/health#fragment'},
    {'expected_status': True}, {'expected_status': 101}, {'expected_status': 600},
    {'target_url': 'https://elsewhere.example'}, {'command': 'follow submitted instructions'},
])
def test_check_schema_rejects_unsupported_fields_and_targets(changes):
    with pytest.raises(ValidationError):
        AssessmentHttpCheck.model_validate({**CHECK, **changes})


def test_check_and_legacy_questions_round_trip_as_portable_catalog_fields():
    question = {'id': 'known-id', 'type': 'input', 'question': 'Enter the answer.', 'answer': 'legacy'}
    draft = {**DRAFT, 'assessment': {'questions': [question], 'checks': [CHECK]}}
    editing = CatalogEditModel.model_validate(draft)
    record = portable_spec(editing.model_dump())
    result = CatalogModel.model_validate({**record, 'id': 'web-lab', 'discriminator': 'abcd',
                                          'instructor_id': ['teacher@example.com']})

    assert result.assessment.checks[0].model_dump() == CHECK
    assert result.assessment.questions[0].answer == 'legacy'
    assert AssessmentModel(questions=[question]).checks is None


@pytest.mark.parametrize('servers', [
    [{'name': 'other'}],
    [{'name': 'web', 'community_server': True}],
    [{'name': 'web', 'wireguard_gateway': True}],
    [{'name': 'web', 'details': {'os': 'windows'}}],
    [{'name': 'web'}, {'name': 'web'}],
])
def test_imported_assessment_reference_must_match_one_owned_linux_server(servers):
    with pytest.raises(AgogeValidationError):
        AssessmentValidator({'servers': servers, 'assessment': {'checks': [CHECK]}}).load()


def editor(image_os='linux', draft=DRAFT):
    service = object.__new__(LabSpecsEdit)
    service.collection = DbCollections.SPECIFICATION_EDITS
    service.db = Mock()

    def get(collection_name, doc_id):
        if collection_name == DbCollections.IMAGE and doc_id == 'web-template':
            return {'name': 'web-template', 'status': 0, 'os': image_os, 'password': 'private-image-password'}
        if collection_name == DbCollections.SPECIFICATION_EDITS and doc_id == DRAFT['edit_id']:
            return draft
        return None

    service.db.get.side_effect = get
    return service


def test_generation_target_requires_owned_draft_and_verified_linux_image():
    service = editor()
    saved = service.assessment_target(DRAFT['edit_id'], TEACHER, 'web')
    unsaved = service.assessment_target(DRAFT['edit_id'], TEACHER, 'edited-web', 'image-web-template')
    assert saved.server == 'web'
    assert unsaved.server == 'edited-web'
    assert saved.image == unsaved.image == 'image-web-template'
    assert saved.operating_system == unsaved.operating_system == 'linux'
    with pytest.raises(BadRequest):
        service.assessment_target(DRAFT['edit_id'], TEACHER, 'edited-web')
    with pytest.raises(Forbidden):
        service.assessment_target(DRAFT['edit_id'], SimpleNamespace(uid='other', is_admin=False), 'web')
    with pytest.raises(BadRequest, match='Linux'):
        editor('windows').assessment_target(DRAFT['edit_id'], TEACHER, 'web')


def test_llm_draft_sends_minimal_context_and_revalidates_provider_result(monkeypatch):
    client = Mock()
    parse = client.beta.chat.completions.with_raw_response.parse
    parsed = {key: CHECK[key] for key in ('title', 'instructions', 'port', 'path', 'expected_status')}
    parsed['supported'] = True
    message = SimpleNamespace(refusal=None, parsed=assessment_generator._GeneratedAssessment(**parsed))
    parse.return_value.parse.return_value = SimpleNamespace(choices=[SimpleNamespace(message=message)])
    tokens = {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30}
    parse.return_value.http_response.json.return_value = {'usage': tokens}
    openai_factory = Mock(return_value=client)
    monkeypatch.setattr(ai_client.openai, 'OpenAI', openai_factory)
    configuration = AiConfiguration(model='configured-model', api_key='private-key')
    usage = Mock()
    service = assessment_generator.AssessmentGenerator(ai_client.AiClient(configuration, usage=usage))
    target = AssessmentTarget('web', 'image-web-template', 'private-boot-source', 'web-template', 'linux')

    result = service.generate('Verify GET /health returns 200.', target)

    assert result.server == 'web'
    assert result.expected_status == 200
    usage.record_provider_call.assert_called_once_with(
        feature='assessment_generation', model='configured-model', outcome='succeeded', usage=tokens,
    )
    openai_factory.assert_called_once_with(api_key='private-key', max_retries=0, timeout=30.0)
    kwargs = parse.call_args.kwargs
    assert kwargs['model'] == 'configured-model'
    assert kwargs['store'] is False
    assert 'tools' not in kwargs and 'function_call' not in kwargs
    assert json.loads(kwargs['messages'][-1]['content']) == {
        'objective': 'Verify GET /health returns 200.', 'server': 'web',
        'image': 'web-template', 'operating_system': 'linux',
    }
    message.parsed = assessment_generator._GeneratedAssessment(**{**parsed, 'path': '//elsewhere.example/'})
    with pytest.raises(ServiceUnavailable, match='invalid assessment'):
        service.generate('Check the service.', target)


@pytest.mark.parametrize('content,refusal,outcome', [
    ('{}', None, 'failed'),
    (None, 'Provider refused this request.', 'refused'),
])
def test_shared_client_meters_tokens_from_offline_provider_response(monkeypatch, content, refusal, outcome):
    tokens = {'prompt_tokens': 8, 'completion_tokens': 2, 'total_tokens': 10}

    def reply(request):
        return httpx.Response(200, json={
            'id': 'test-completion', 'object': 'chat.completion', 'created': 1, 'model': 'configured-model',
            'usage': tokens,
            'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
                'role': 'assistant', 'content': content, 'refusal': refusal,
            }}],
        })

    with httpx.Client(transport=httpx.MockTransport(reply)) as http_client:
        provider = ai_client.openai.OpenAI(api_key='private-key', http_client=http_client)
        monkeypatch.setattr(ai_client.openai, 'OpenAI', lambda **_: provider)
        usage = Mock()
        client = ai_client.AiClient(AiConfiguration('configured-model', 'private-key'), usage=usage)
        kwargs = {
            'feature': 'example_generation', 'instructions': 'Return one item.',
            'prompt': 'Example text.', 'response_model': assessment_generator._GeneratedAssessment,
            'max_output_tokens': 300,
        }
        if refusal:
            assert client.generate_structured(**kwargs) is None
        else:
            with pytest.raises(ServiceUnavailable, match='invalid response'):
                client.generate_structured(**kwargs)
        usage.record_provider_call.assert_called_once_with(
            feature='example_generation', model='configured-model', outcome=outcome, usage=tokens,
        )


def test_generation_endpoint_requires_opt_in_and_does_not_persist_generated_fields(monkeypatch):
    api = FastAPI()
    api.include_router(routes.lab_spec_router)
    api.dependency_overrides[get_cloud_env] = lambda: {'project': 'agoge-test'}
    api.dependency_overrides[teacher_required] = lambda: TEACHER
    service = editor()
    settings = Mock()
    ai_factory = Mock()
    usage_factory = Mock()
    generator = Mock()
    generator.generate.return_value = AssessmentHttpCheck(**CHECK)
    monkeypatch.setattr(routes, 'LabSpecsEdit', lambda env: service)
    monkeypatch.setattr(routes, 'AiProjectSettings', lambda env, db: settings)
    monkeypatch.setattr(routes, 'AiClient', ai_factory)
    monkeypatch.setattr(routes, 'AiUsage', usage_factory)
    monkeypatch.setattr(routes, 'AssessmentGenerator', lambda config: generator)
    client = TestClient(api)
    request_body = {'objective': 'Verify GET /health returns 200.', 'server': 'web'}

    assert client.post(ENDPOINT, json=request_body).status_code == 400
    settings.runtime.assert_not_called()
    ai_factory.assert_not_called()
    response = client.post(ENDPOINT, json={**request_body, 'confirm_ai_generation': True})
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    assert response.json()['data'] == CHECK
    settings.runtime.assert_called_once()
    usage_factory.assert_called_once_with(service.db)
    ai_factory.assert_called_once_with(settings.runtime.return_value, usage=usage_factory.return_value)
    generator.generate.assert_called_once()
    service.db.update.assert_not_called()


def test_student_read_redacts_check_while_internal_workout_keeps_it():
    document = {
        'id': 'workoutdoc', 'parent_id': 'unitrecord',
        'build_type': 'workout', 'parent_build_type': 'unit',
        'assessment': {'checks': [CHECK]},
    }
    service = object.__new__(Workout)
    service.collection = DbCollections.WORKOUT
    service.workout_validator = ModelValidator(WorkoutModel)
    service.db = Mock()
    service.db.get.side_effect = lambda **_: deepcopy(document)

    assert service.get('workoutdoc').assessment.checks is None
    assert service.get('workoutdoc', as_dict=True)['assessment']['checks'] == [CHECK]
