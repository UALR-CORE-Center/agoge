from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.cloud.compute_v1 import AttachedDisk, Disk, Instance, Items, Metadata
import pytest

from common.constants.database import DbCollections
from common.constants.states import ServerStates, UnitStates, WorkoutStates
from common.exceptions import BadRequest, Conflict, NotFound
from common.models.assessment import AssessmentHttpCheck
from common.services import assessment_http_runner as runner
from core.assessment_http_test import AssessmentHttpTest
from dependencies import get_cloud_env, teacher_required
from routers import assessment_http_test as test_router


WORKOUT = 'abcdefghij'
UNIT = 'bcdefghijk'
DRAFT = 'cdefghijkl'
CATALOG = 'project-lab#12345'
SERVER_NAME = WORKOUT + '-web'
PROJECT = 'my-project'
ZONE = 'us-central1-a'
IMAGE = f'projects/{PROJECT}/global/images/my-linux-image'
REQUESTER = SimpleNamespace(email='teacher@example.edu', is_admin=False)


def make_check(**overrides):
    options = {
        'id': 'http-home', 'title': 'Home response', 'instructions': 'Serve the application.',
        'kind': 'http_response', 'server': 'web', 'port': 8080, 'path': '/health', 'expected_status': 200,
    }
    return AssessmentHttpCheck(**{**options, **overrides})


@pytest.fixture
def scoped():
    now = [100.0]
    draft = {'status': 'edit', 'parent_id': CATALOG, 'servers': [{'name': 'web', 'image': IMAGE}]}
    unit = {'id': UNIT, 'test': True, 'assessment_test_catalog_id': CATALOG, 'unit_type': 'solo',
            'state': UnitStates.START.value, 'workspace_settings': {'expires': 200000},
            'instructor_id': [REQUESTER.email.upper()], 'summary': {'name': 'Test lab'}}
    workout = {'id': WORKOUT, 'parent_id': UNIT, 'student_email': REQUESTER.email,
               'state': WorkoutStates.RUNNING.value, 'servers': draft['servers']}
    server = {'name': 'web', 'image': IMAGE, 'parent_id': WORKOUT, 'parent_build_type': 'workout',
              'state': ServerStates.RUNNING.value, 'details': {'os': 'linux'}}
    db = Mock()
    records = {DbCollections.WORKOUT: workout, DbCollections.UNIT: unit, DbCollections.SERVER: server,
               DbCollections.IMAGE: {'name': 'my-linux-image', 'os': 'Linux', 'self_link': IMAGE}}
    db.get.side_effect = lambda collection, doc_id: records[collection]
    db.query.return_value = [workout]
    editor = Mock()
    editor.db = db
    editor._draft.return_value = draft
    editor.assessment_target.return_value = SimpleNamespace(image=IMAGE, image_source=IMAGE)
    instance = Instance(
        id=200, name=SERVER_NAME, status='RUNNING',
        metadata=Metadata(fingerprint='instance-fingerprint', items=[
            Items(key=runner.ASSESSMENT_HTTP_TEST_MARKER, value='1'),
            Items(key='enable-guest-attributes', value='TRUE'),
            Items(key='kept-unrelated', value='important'),
        ]),
        disks=[AttachedDisk(boot=True, source=f'projects/{PROJECT}/zones/{ZONE}/disks/{SERVER_NAME}')],
    )
    instances = Mock()
    instances.get.return_value = instance
    disks = Mock()
    disks.get.return_value = Disk(source_image=IMAGE)

    def update_metadata(**kwargs):
        instance.metadata = kwargs['metadata_resource']
        return Mock()

    instances.set_metadata.side_effect = update_metadata

    class Attributes:
        def __init__(self, data):
            self.query_value = SimpleNamespace(items=[SimpleNamespace(key=key, value=value) for key, value in data.items()])

    def attribute_data(**kwargs):
        metadata = {item.key: item.value for item in instance.metadata.items}
        raw = metadata.get(runner.ASSESSMENT_HTTP_TEST_REQUEST)
        result = {'ready': '1'}
        if raw:
            command = json.loads(raw)
            result['result'] = json.dumps({'nonce': command['nonce'], 'status_code': 200})
        return Attributes(result)

    instances.get_guest_attributes.side_effect = attribute_data

    def pause(seconds):
        now[0] += seconds

    service = AssessmentHttpTest(
        {'project': PROJECT, 'zone': ZONE}, editor=editor, instances=instances, disks=disks,
        clock=lambda: now[0], monotonic=lambda: now[0], pause=pause,
    )
    return SimpleNamespace(service=service, unit=unit, workout=workout, server=server,
                           draft=draft, instances=instances, disks=disks, instance=instance,
                           attribute_data=attribute_data, now=now, editor=editor)


def test_runs_one_checksum_nonce_bounded_http_assertion_on_verified_test_workout(scoped):
    assert scoped.service.list_workouts(DRAFT, REQUESTER) == [{'id': WORKOUT, 'name': 'Test lab', 'servers': ['web']}]
    passed = scoped.service.run(DRAFT, WORKOUT, make_check(), REQUESTER)
    assert passed['status'] == 'passed' and passed['observation'] == {'status_code': 200}
    call = scoped.instances.set_metadata.call_args.kwargs
    assert (call['project'], call['zone'], call['instance']) == (PROJECT, ZONE, SERVER_NAME)
    assert call['metadata_resource'].fingerprint == 'instance-fingerprint'
    metadata = {item.key: item.value for item in call['metadata_resource'].items}
    assert metadata['kept-unrelated'] == 'important'
    command = json.loads(metadata[runner.ASSESSMENT_HTTP_TEST_REQUEST])
    assert set(command) == {'nonce', 'expires_at', 'port', 'path'}
    assert len(command['nonce']) == 32 and command['expires_at'] == 130
    assert command['port'] == 8080 and command['path'] == '/health'

    with pytest.raises(Conflict, match='already running'):
        scoped.service.run(DRAFT, WORKOUT, make_check(), REQUESTER)
    scoped.instances.set_metadata.assert_called_once()


@pytest.mark.parametrize('mutation', [
    ('unit', 'test', False), ('unit', 'assessment_test_catalog_id', 'different#1234'),
    ('workout', 'student_email', 'someone-else@example.edu'), ('workout', 'state', WorkoutStates.READY.value),
])
def test_declines_other_or_unstamped_workouts_before_touching_gce(scoped, mutation):
    target, field, value = mutation
    getattr(scoped, target)[field] = value
    assert scoped.service.list_workouts(DRAFT, REQUESTER) == []
    with pytest.raises(NotFound, match='unavailable'):
        scoped.service.run(DRAFT, WORKOUT, make_check(), REQUESTER)
    scoped.instances.get.assert_not_called()
    scoped.instances.set_metadata.assert_not_called()


def test_requires_exact_server_and_verified_boot_image(scoped):
    scoped.server['image'] = 'different-image'
    assert scoped.service.list_workouts(DRAFT, REQUESTER) == []
    with pytest.raises(BadRequest, match='same server and image'):
        scoped.service.run(DRAFT, WORKOUT, make_check(), REQUESTER)
    scoped.instances.get.assert_not_called()

    scoped.server['image'] = IMAGE
    scoped.disks.get.return_value = Disk(source_image='projects/my-project/global/images/different')
    result = scoped.service.run(DRAFT, WORKOUT, make_check(), REQUESTER)
    assert result['status'] == 'unavailable' and 'boot image' in result['message']
    scoped.instances.set_metadata.assert_not_called()


def test_ignores_unmatched_guest_observation_until_deadline(scoped):
    def stale(**kwargs):
        attrs = scoped.attribute_data(**kwargs)
        attrs.query_value.items.append(SimpleNamespace(
            key='result', value=json.dumps({'nonce': 'stale', 'status_code': 200}),
        ))
        return attrs

    scoped.instances.get_guest_attributes.side_effect = stale
    response = scoped.service.run(DRAFT, WORKOUT, make_check(), REQUESTER)
    assert response['status'] == 'unavailable' and response['observation'] == {}
    assert scoped.instances.get_guest_attributes.call_count <= 6


def test_validated_endpoint_rejects_external_targets_or_nonauthorised_callers(scoped, monkeypatch):
    app = FastAPI()
    app.include_router(test_router.assessment_http_test_router)
    app.dependency_overrides[get_cloud_env] = lambda: {'project': PROJECT, 'zone': ZONE}
    monkeypatch.setattr(test_router, 'AssessmentHttpTest', lambda env: scoped.service)
    client = TestClient(app)
    url = f'/lab-specs/edit/{DRAFT}/assessment-checks/test/'
    payload = {'workout_id': WORKOUT, 'check': make_check().model_dump()}
    assert client.post(url, json=payload).status_code in (401, 403)
    app.dependency_overrides[teacher_required] = lambda: REQUESTER
    invalid = {**payload, 'check': {**payload['check'], 'path': '//169.254.169.254'}}
    assert client.post(url, json=invalid).status_code == 422
    status = client.post(url, json=payload)
    assert status.json()['data']['status'] == 'passed' and status.headers['Cache-Control'] == 'no-store'


def test_runner_does_not_follow_redirects_or_return_body(monkeypatch):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(302)
            self.send_header('Location', 'https://example.invalid/forbidden')
            self.end_headers()

        def log_message(self, *_):
            pass

    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        monkeypatch.setattr(runner, 'ASSESSMENT_HTTP_PORTS', {server.server_port})
        assert runner.local_http_status(server.server_port, '/health') == 302
        thread.join(timeout=1)
    assert requests == ['/health']


@pytest.mark.parametrize('path', [
    'http://example.org/', '//localhost/', '/%2f', '/a?next=http://host', '/x#fragment',
    '/a/../b', '/computeMetadata/v1/instance/', '/a/internal', '/debug', '/api/shutdown',
])
def test_guest_rejects_nonlocal_or_reserved_paths(path):
    assert not runner.is_http_target(8080, path)
