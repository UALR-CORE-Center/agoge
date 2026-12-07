"""Shared image edits require admin acknowledgment; copies are independent."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from google.api_core.exceptions import AlreadyExists
from google.cloud.compute_v1 import Image
import pytest

from api.core.compute import image as image_module
from api.core.compute.image import ComputeImage
from common.constants.database import DbCollections
from common.constants.google import ImageSource, OperationType
from common.constants.nested import ENABLE_VMX_LICENSE
from common.constants.pub_sub import PubSub
from common.constants.states import ImageStatus, ServerStates
from common.exceptions import BadRequest, Conflict, Forbidden, NotFound, NotReady, OperationTimeout
from common.models.agoge import AgogeImageModel
from common.models.users import AgogeUser
from common.models.model_validators.model_validator import ModelValidator
from common.utilities.gcp.compute.compute_image import ComputeImageAPI
from common.utilities.gcp.compute.image_ownership import image_source_project, is_shared_image


PROJECT = 'site-project'
TEACHER = AgogeUser(uid='teacher', email='instructor@example.edu', permissions={'instructor': True}, settings={})
ADMIN = AgogeUser(uid='admin', email='admin@example.edu', permissions={'admin': True}, settings={})
SHARED_PROJECT = 'shared-project'
SOURCE_URL = ComputeImageAPI.self_link('image-shared-router', SHARED_PROJECT)
LOCAL_URL = ComputeImageAPI.self_link('image-local-router', PROJECT)
SOURCE_RECORD = {
    'name': 'shared-router',
    'image': 'image-shared-router',
    'self_link': SOURCE_URL,
    'image_exists': True,
    'machine_type': 'e2-medium',
    'description': 'Shared WireGuard gateway',
    'tags': ['wireguard-gateway'],
    'os': 'linux',
    'add_disk': '25',
    'human_interaction': [{'protocol': 'ssh', 'username': 'instructor', 'ssh_key': 'ssh-ed25519 test'}],
    'labels': ['vpn', 'teaching'],
    'startup_script': '#!/bin/bash\nsysctl -w net.ipv4.ip_forward=1',
    'base_family': 'ubuntu-2404-lts-amd64',
    'architecture': 'X86_64',
    # Old runtime fields must not leak into the new editable template.
    'status': ImageStatus.CHECKED_OUT.value,
    'state': ServerStates.RUNNING.value,
    'state_timestamp': '2026-09-10T12:00:00Z',
    'dns_record': 'old-server.example.edu',
    'in_use_by': 'old-instructor@example.edu',
    'disks': [{'boot': True, 'autoDelete': True, 'initializeParams': {
        'sourceImage': SOURCE_URL, 'diskSizeGb': 25, 'type': 'pd-standard',
    }}],
}


@pytest.fixture
def editing(monkeypatch):
    service = object.__new__(ComputeImage)
    service.collection = DbCollections.IMAGE
    service.env = SimpleNamespace(project=PROJECT, region='us-central1', zone='us-central1-a')
    service.log_name = 'api'
    service.class_name = 'ComputeImage'
    service.logger = Mock()
    service.db = Mock()
    service.pubsub_manager = Mock()
    service.pubsub_keys = PubSub.EventAttributes
    service.agoge_model_validator = ModelValidator(AgogeImageModel)
    records = {'shared-router': deepcopy(SOURCE_RECORD)}
    service.db.get.side_effect = lambda collection_name, doc_id: records.get(doc_id)
    service.db.query.side_effect = lambda collection_name: list(records.values())
    document = service.db.db.collection.return_value.document.return_value
    events = []

    def create_record(record):
        events.append('record-created')
        if record['name'] in records:
            raise AlreadyExists('Concurrent template creation')
        records[record['name']] = deepcopy(record)

    document.create.side_effect = create_record
    source = Image(name='image-shared-router', self_link=SOURCE_URL, status='READY', architecture='X86_64')
    local = Image(name='image-local-router', self_link=LOCAL_URL, status='READY', architecture='X86_64')
    cloud_images = {(SHARED_PROJECT, source.name): source}
    image_api = Mock()

    def get_image(resource, project=None, fallback_to_shared=True):
        if (project, resource) not in cloud_images:
            raise NotFound('Image not found')
        return cloud_images[project, resource]

    def copy_image(**kwargs):
        events.append('image-copied')
        cloud_images[PROJECT, kwargs['resource_name']] = local
        return True

    image_api.get.side_effect = get_image
    image_api.create.side_effect = copy_image
    image_factory = Mock(return_value=image_api)
    image_factory.self_link = ComputeImageAPI.self_link
    monkeypatch.setattr(image_module, 'ComputeImageAPI', image_factory)
    instance_api, disk_api = Mock(), Mock()
    instance_api.get.side_effect = NotFound('Instance not found')
    disk_api.get.side_effect = NotFound('Disk not found')
    instance_api.zones_with_instance.return_value = []
    disk_api.zones_with_disk.return_value = []
    monkeypatch.setattr(image_module, 'ComputeInstanceAPI', Mock(return_value=instance_api))
    monkeypatch.setattr(image_module, 'ComputeDiskAPI', Mock(return_value=disk_api))
    return SimpleNamespace(
        service=service, records=records, document=document, image_api=image_api,
        instance_api=instance_api, disk_api=disk_api, source=source, local=local,
        cloud_images=cloud_images, events=events,
    )


@pytest.mark.parametrize(('record', 'source_project', 'shared'), [
    ({'self_link': SOURCE_URL, 'image_exists': True}, SHARED_PROJECT, True),
    ({'self_link': LOCAL_URL, 'image_exists': True}, PROJECT, False),
    ({'image': SOURCE_URL}, SHARED_PROJECT, True),
    ({'disks': [{'boot': True, 'initializeParams': {'sourceImage': SOURCE_URL}}]}, SHARED_PROJECT, True),
    ({'self_link': SOURCE_URL}, SHARED_PROJECT, True),
    ({'self_link': SOURCE_URL, 'image_exists': False}, SHARED_PROJECT, False),
    ({'name': 'shared-router', 'image': 'image-shared-router', 'self_link': SOURCE_URL,
      'image_exists': False}, SHARED_PROJECT, True),
    ({'name': 'shared-router', 'image': SOURCE_URL, 'self_link': SOURCE_URL,
      'image_exists': False}, SHARED_PROJECT, True),
    ({'name': 'new-local-router', 'image': SOURCE_URL, 'self_link': SOURCE_URL,
      'image_exists': False}, SHARED_PROJECT, False),
    ({'self_link': 'projects/ubuntu-os-cloud/global/images/ubuntu-test', 'image_exists': False}, 'ubuntu-os-cloud', False),
    ({'name': 'unresolved-template'}, None, False),
])
def test_ownership_supports_shared_local_legacy_and_new_drafts(record, source_project, shared):
    assert image_source_project(record) == source_project
    assert is_shared_image(record, PROJECT) is shared


@pytest.mark.parametrize('method', ['get', 'list_images', 'list_project_images'])
def test_response_ownership_comes_from_source_even_when_saved_flags_are_stale(editing, method):
    editing.records['shared-router'].update(is_shared=False, source_project=PROJECT)
    local = {**deepcopy(SOURCE_RECORD), 'name': 'local-router', 'self_link': LOCAL_URL,
             'is_shared': True, 'source_project': SHARED_PROJECT}
    editing.records['local-router'] = local
    if method == 'get':
        results = [editing.service.get(name) for name in editing.records]
    elif method == 'list_project_images':
        editing.service.db.query.side_effect = lambda collection_name: (
            list(editing.records.values()) if collection_name == DbCollections.IMAGE else []
        )
        results = editing.service.list_project_images()['custom']
    else:
        results = editing.service.list_images()
    assert [(item.name, item.is_shared, item.source_project) for item in results] == [
        ('shared-router', True, SHARED_PROJECT), ('local-router', False, PROJECT),
    ]


@pytest.mark.parametrize('action', [PubSub.Actions.CHECK_OUT, PubSub.Actions.CHECK_IN,
                                  PubSub.Actions.RECHECK_CHECK_IN, PubSub.Actions.START,
                                  PubSub.Actions.STOP, PubSub.Actions.CANCEL])
@pytest.mark.parametrize('image_exists', [True, False])
def test_shared_actions_reject_tampered_client_ownership_before_queueing(editing, action, image_exists):
    editing.records['shared-router']['image_exists'] = image_exists
    with pytest.raises(Forbidden, match='Only administrators'):
        editing.service.process_action_on_list(TEACHER, {
            'action': str(action.value),
            'images': [{'name': 'shared-router', 'is_shared': False, 'source_project': PROJECT,
                        'image_exists': False, 'self_link': LOCAL_URL}],
        })
    editing.service.pubsub_manager.msg.assert_not_called()
    editing.image_api.get.assert_not_called()


@pytest.mark.parametrize('method', ['update', 'delete'])
def test_direct_shared_settings_or_delete_are_rejected(editing, method):
    original = deepcopy(editing.records)
    with pytest.raises(Forbidden if method == 'update' else BadRequest):
        if method == 'update':
            editing.service.update_image('shared-router', {
                'description': 'Modified', 'is_shared': False, 'self_link': LOCAL_URL, 'image_exists': False,
            })
        else:
            editing.service.delete('shared-router')
    assert editing.records == original
    editing.service.db.update.assert_not_called()
    editing.service.pubsub_manager.msg.assert_not_called()


def test_mixed_batch_does_not_partially_queue_before_rejecting_shared_image(editing):
    editing.records['local-router'] = {**SOURCE_RECORD, 'name': 'local-router', 'self_link': LOCAL_URL}
    with pytest.raises(Forbidden, match='Only administrators'):
        editing.service.process_action_on_list(TEACHER, {
            'action': str(PubSub.Actions.CANCEL.value), 'images': ['local-router', 'shared-router'],
        })
    editing.service.pubsub_manager.msg.assert_not_called()


@pytest.mark.parametrize('legacy', [False, True])
def test_copy_creates_new_ready_child_image_and_independent_template(editing, legacy):
    if legacy:
        editing.records['shared-router'].update(self_link=None, image_exists=False)
    original = deepcopy(editing.records['shared-router'])
    result = editing.service.copy_shared_image('shared-router', 'local-router')

    assert editing.records['shared-router'] == original
    editing.image_api.create.assert_called_once_with(
        resource_name='image-local-router', source=SOURCE_URL, source_type=ImageSource.IMAGE,
        project=PROJECT, wait=True, description=SOURCE_RECORD['description'],
    )
    assert editing.events == ['image-copied', 'record-created']
    assert result.name == 'local-router'
    assert result.image == 'image-local-router'
    assert result.self_link == LOCAL_URL
    assert result.is_shared is False
    assert result.source_project == PROJECT
    assert result.image_exists is True
    assert result.status == ImageStatus.CHECKED_IN.value
    assert result.state == ServerStates.START.value
    for field in ['disks', 'state_timestamp', 'in_use_by', 'dns_record']:
        assert getattr(result, field) is None
    for field in ['machine_type', 'description', 'tags', 'os', 'add_disk', 'labels', 'startup_script', 'base_family']:
        assert getattr(result, field) == original[field]
    assert result.human_interaction[0].username == 'instructor'
    assert result.human_interaction[0].ssh_key == 'ssh-ed25519 test'
    assert result.architecture == 'X86_64'
    result.labels.append('local-only')
    assert editing.records['shared-router'] == original
    assert editing.records['local-router']['labels'] == original['labels']
    editing.service.db.update.assert_not_called()
    editing.service.pubsub_manager.msg.assert_not_called()
    assert all(call.kwargs['fallback_to_shared'] is False for call in editing.image_api.get.call_args_list)


@pytest.mark.parametrize('legacy_name', [False, True])
def test_copy_local_image_uses_only_its_saved_site_image(editing, legacy_name):
    source_url = ComputeImageAPI.self_link('image-site-router', PROJECT)
    original = {
        **deepcopy(SOURCE_RECORD), 'name': 'site-router', 'image': 'image-site-router',
        'self_link': None if legacy_name else source_url, 'disks': None, 'zone': 'us-central1-b',
        'is_shared': True, 'source_project': SHARED_PROJECT,
    }
    editing.records['site-router'] = deepcopy(original)
    editing.cloud_images[PROJECT, 'image-site-router'] = Image(
        name='image-site-router', self_link=source_url, status='READY', architecture='X86_64',
    )

    copy = editing.service.copy_image('site-router', 'local-router')

    editing.image_api.get.assert_any_call(resource='image-site-router', project=PROJECT, fallback_to_shared=False)
    editing.image_api.create.assert_called_once_with(
        resource_name='image-local-router', source=source_url, source_type=ImageSource.IMAGE,
        project=PROJECT, wait=True, description=original['description'],
    )
    assert copy.name == 'local-router'
    assert copy.source_project == PROJECT and not copy.is_shared and copy.image_exists
    assert copy.status == ImageStatus.CHECKED_IN.value and copy.state == ServerStates.START.value
    assert copy.zone is None and copy.in_use_by is None and copy.dns_record is None
    assert editing.records['site-router'] == original
    assert editing.events == ['image-copied', 'record-created']
    editing.service.pubsub_manager.msg.assert_not_called()


@pytest.mark.parametrize(('image_exists', 'operation', 'error'), [
    (False, None, BadRequest),
    (True, {'action': 'check_in', 'phase': 'imaging'}, Conflict),
    (True, {'action': 'delete', 'phase': 'deleting'}, Conflict),
])
def test_copy_rejects_unpublished_or_replacing_local_images(editing, image_exists, operation, error):
    editing.records['site-router'] = {
        **SOURCE_RECORD, 'name': 'site-router', 'image': 'image-site-router',
        'self_link': ComputeImageAPI.self_link('image-site-router', PROJECT),
        'image_exists': image_exists, 'image_operation': operation,
    }

    with pytest.raises(error):
        editing.service.copy_image('site-router', 'local-router')

    editing.image_api.get.assert_not_called()
    editing.image_api.create.assert_not_called()
    editing.document.create.assert_not_called()


def test_copy_nested_image_preserves_finalized_guests_with_fresh_runtime_metadata(editing):
    editing.records['shared-router'].update(
        nested={
            'networks': [{'name': 'lab', 'cidr': '10.10.0.0/24', 'mode': 'isolated'}],
            'guests': [{'name': 'guest', 'os_id': 'debian', 'nics': [{'network': 'lab', 'expose': True}],
                        'admin_username': 'admin', 'admin_password': 'example-password'}],
            'exposures': [{'guest': 'guest', 'nic': 0}],
        },
        nested_build={'phase': 'finalized', 'guests': {'guest': 'ready'},
                      'guest_addresses': {'guest': {'0': '10.10.0.2'}}},
    )

    result = editing.service.copy_image('shared-router', 'local-router')

    assert result.nested_build.phase == 'finalized'
    assert result.nested_build.guests == {'guest': 'ready'}
    assert result.nested_build.guest_addresses == {}
    assert editing.records['local-router']['nested']['exposures'] == [{'guest': 'guest', 'nic': 0}]
    assert editing.image_api.create.call_args.kwargs['licenses'] == [ENABLE_VMX_LICENSE]


@pytest.mark.parametrize('name', ['', 'WrongCase', 'name_with_underscore', '-name', 'name-',
                                 '1name', 'a' * 55, 'image-local-router', 'agoge', 'google', None])
def test_invalid_copy_names_stop_before_compute_mutation(editing, name):
    with pytest.raises(BadRequest):
        editing.service.copy_shared_image('shared-router', name)
    editing.image_api.create.assert_not_called()
    editing.document.create.assert_not_called()


def test_longest_allowed_name_leaves_room_for_manual_snapshot_suffix(editing):
    server_name = 'a' * 54
    editing.service._validate_new_name(server_name)
    assert len(f'{server_name}-manual-0') == 63


@pytest.mark.parametrize('collision', ['template', 'image', 'instance', 'disk'])
def test_copy_rejects_existing_destination_resources_without_replacing_them(editing, collision):
    if collision == 'template':
        editing.records['local-router'] = {'name': 'local-router', 'description': 'Existing'}
    elif collision == 'image':
        editing.cloud_images[PROJECT, 'image-local-router'] = editing.local
    elif collision == 'instance':
        editing.instance_api.zones_with_instance.return_value = ['us-central1-b']
    else:
        editing.disk_api.zones_with_disk.return_value = ['us-central1-b']
    original = deepcopy(editing.records)
    with pytest.raises(Conflict):
        editing.service.copy_shared_image('shared-router', 'local-router')
    assert editing.records == original
    editing.image_api.create.assert_not_called()
    editing.document.create.assert_not_called()


@pytest.mark.parametrize('case', ['missing', 'same-local-image-name', 'same-server-name', 'same-image-name', 'family'])
def test_copy_requires_saved_source_and_distinct_concrete_names(editing, case):
    name = 'local-router'
    exception = BadRequest
    if case == 'missing':
        editing.records.clear()
        exception = NotFound
    elif case == 'same-local-image-name':
        editing.records['shared-router']['self_link'] = LOCAL_URL
    elif case == 'same-server-name':
        name = 'shared-router'
    elif case == 'same-image-name':
        editing.records['shared-router']['self_link'] = SOURCE_URL.replace('image-shared-router', 'image-local-router')
    else:
        editing.records['shared-router']['self_link'] = SOURCE_URL.replace('image-shared-router', 'family/my-family')
    with pytest.raises(exception):
        editing.service.copy_shared_image('shared-router', name)
    editing.image_api.create.assert_not_called()
    editing.document.create.assert_not_called()


@pytest.mark.parametrize('failure', ['source-not-ready', 'source-missing', 'source-project-mismatch',
                                    'copy-timeout', 'copy-error', 'local-not-ready', 'local-destination-mismatch'])
def test_failed_copy_never_publishes_an_editable_record(editing, failure):
    exception = NotReady
    if failure == 'source-not-ready':
        editing.source.status = 'PENDING'
    elif failure == 'source-missing':
        editing.cloud_images.clear()
        exception = NotFound
    elif failure == 'source-project-mismatch':
        editing.source.self_link = SOURCE_URL.replace(SHARED_PROJECT, 'wrong-project')
        exception = BadRequest
    elif failure == 'copy-timeout':
        editing.image_api.create.side_effect = None
        editing.image_api.create.return_value = False
        exception = OperationTimeout
    elif failure == 'copy-error':
        editing.image_api.create.side_effect = RuntimeError('Copy denied')
        exception = RuntimeError
    elif failure == 'local-not-ready':
        editing.local.status = 'PENDING'
    else:
        editing.local.self_link = SOURCE_URL
        exception = BadRequest
    with pytest.raises(exception):
        editing.service.copy_shared_image('shared-router', 'local-router')
    assert editing.records == {'shared-router': SOURCE_RECORD}
    editing.document.create.assert_not_called()


def test_atomic_template_creation_collision_preserves_competing_record(editing):
    competing = {'name': 'local-router', 'description': 'Created by another request'}
    def race(record):
        editing.records['local-router'] = deepcopy(competing)
        raise AlreadyExists('Concurrent template creation')
    editing.document.create.side_effect = race
    with pytest.raises(Conflict, match='already exists'):
        editing.service.copy_shared_image('shared-router', 'local-router')
    assert editing.records['local-router'] == competing
    assert editing.records['shared-router'] == SOURCE_RECORD
    editing.service.db.update.assert_not_called()
    editing.image_api.delete.assert_not_called()


def test_local_checkout_cannot_fall_back_to_a_shared_image(editing):
    editing.records['local-router'] = {
        **SOURCE_RECORD, 'name': 'local-router', 'image': 'image-local-router', 'self_link': LOCAL_URL,
    }
    with pytest.raises(NotFound):
        editing.service.process_action_on_list(TEACHER, {
            'action': str(PubSub.Actions.CHECK_OUT.value), 'images': ['local-router'],
        })
    editing.image_api.get.assert_called_once_with(
        resource='image-local-router', project=PROJECT, fallback_to_shared=False,
    )
    editing.service.pubsub_manager.msg.assert_not_called()


def test_local_checkin_can_retry_when_previous_image_creation_failed(editing):
    editing.records['local-router'] = {
        **SOURCE_RECORD, 'name': 'local-router', 'image': 'image-local-router', 'self_link': LOCAL_URL,
    }
    editing.service.process_action_on_list(TEACHER, {
        'action': str(PubSub.Actions.CHECK_IN.value), 'images': ['local-router'],
    })
    editing.image_api.get.assert_not_called()
    editing.service.pubsub_manager.msg.assert_called_once()
    assert editing.service.pubsub_manager.msg.call_args.kwargs[PubSub.EventAttributes.IMAGE_NAME] == 'local-router'


@pytest.mark.parametrize(('phase', 'token'), [('waiting_for_image', 'new-attempt'), ('failed', None)])
def test_recheck_uses_current_stored_attempt_and_shared_authorization(editing, phase, token):
    operation = {
        'action': 'check_in', 'phase': phase, 'token': token, 'updated_at': '2026-12-02T15:00:00Z',
        'message': 'Agoge could not create the replacement image. Try checking in again.',
    }
    editing.records['shared-router'].update(state=ServerStates.STOPPED.value, image_operation=operation)
    assert editing.service.get('shared-router', requester=ADMIN).can_recheck_image
    assert not editing.service.get('shared-router', requester=TEACHER).can_recheck_image
    editing.service.process_action_on_list(ADMIN, {
        'action': str(PubSub.Actions.RECHECK_CHECK_IN.value),
        'images': [{'name': 'shared-router', 'image_operation': {'token': 'forged'}}],
        'image_check_in_id': 'forged', 'shared_edit_confirmed': True,
    })
    message = editing.service.pubsub_manager.msg.call_args.kwargs
    assert message['action'] == str(PubSub.Actions.RECHECK_CHECK_IN.value)
    assert message['image_check_in_id'] == (token or operation['updated_at'])
    assert message['shared_edit_authorized'] == 'true'


def test_recheck_requires_stored_check_in_and_rejects_whole_batch(editing):
    editing.records['local-router'] = {
        **SOURCE_RECORD, 'name': 'local-router', 'self_link': LOCAL_URL, 'state': ServerStates.STOPPED.value,
        'image_operation': {'action': 'check_in', 'phase': 'waiting_for_image', 'token': 'current',
                            'updated_at': '2026-12-02T15:00:00Z'},
    }
    with pytest.raises(Conflict, match='no check-in to recheck'):
        editing.service.process_action_on_list(ADMIN, {
            'action': str(PubSub.Actions.RECHECK_CHECK_IN.value), 'shared_edit_confirmed': True,
            'images': ['local-router', 'shared-router'],
        })
    editing.service.pubsub_manager.msg.assert_not_called()


@pytest.mark.parametrize('action', [PubSub.Actions.CHECK_IN, PubSub.Actions.START, PubSub.Actions.CANCEL,
                                    PubSub.Actions.DELETE])
def test_pending_check_in_blocks_competing_working_server_mutations(editing, action):
    editing.records['local-router'] = {
        **SOURCE_RECORD, 'name': 'local-router', 'self_link': LOCAL_URL, 'state': ServerStates.STOPPED.value,
        'image_operation': {'action': 'check_in', 'phase': 'waiting_for_image', 'token': 'current',
                            'updated_at': '2026-12-02T15:00:00Z'},
    }
    with pytest.raises(Conflict, match='checking in'):
        if action == PubSub.Actions.DELETE:
            editing.service.delete('local-router')
        else:
            editing.service.process_action_on_list(TEACHER, {'action': str(action.value), 'images': ['local-router']})
    editing.service.pubsub_manager.msg.assert_not_called()


def test_compute_image_get_disabled_fallback_never_queries_shared_project():
    image_api = object.__new__(ComputeImageAPI)
    image_api.project = PROJECT
    image_api.zone = 'us-central1-a'
    image_api.client_type = Mock()
    image_api.client = Mock()
    image_api.logger = Mock()
    image_api._make_request = Mock(side_effect=NotFound('Missing local image'))
    with pytest.raises(NotFound):
        image_api.get('image-local-router', project=PROJECT, fallback_to_shared=False)
    image_api._make_request.assert_called_once()
    assert image_api._make_request.call_args.kwargs['request'].project == PROJECT


def test_compute_copy_insert_uses_source_image_and_waits_for_global_operation():
    image_api = object.__new__(ComputeImageAPI)
    image_api.project = PROJECT
    image_api.client = Mock()
    image_api._make_request = Mock(return_value=True)
    assert image_api.create(
        'image-local-router', source=SOURCE_URL, source_type=ImageSource.IMAGE, project=PROJECT, wait=True,
    ) is True
    image_api._make_request.assert_called_once()
    args = image_api._make_request.call_args.kwargs
    assert args['operation_type'] == OperationType.GLOBAL
    assert args['wait'] is True
    assert args['request'].project == PROJECT
    assert args['request'].image_resource.name == 'image-local-router'
    assert args['request'].image_resource.source_image == SOURCE_URL
    assert not args['request'].image_resource.source_snapshot


@pytest.fixture
def copy_route(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.routers import compute_image as router_module

    app = FastAPI()
    app.include_router(router_module.compute_image_router)
    app.dependency_overrides[router_module.get_cloud_env] = lambda: {'project': PROJECT}
    backend = Mock()
    backend.copy_image.return_value = AgogeImageModel(**{
        **SOURCE_RECORD, 'name': 'local-router', 'image': 'image-local-router', 'self_link': LOCAL_URL,
        'is_shared': False, 'source_project': PROJECT,
    })
    factory = Mock(return_value=backend)
    monkeypatch.setattr(router_module, 'ComputeImage', factory)
    with TestClient(app) as client:
        yield SimpleNamespace(app=app, client=client, backend=backend, factory=factory, module=router_module)


@pytest.mark.parametrize('source_name', ['shared-router', 'site-router'])
def test_copy_route_requires_authentication_and_returns_new_local_template(copy_route, source_name):
    url = f'/compute/images/{source_name}/copy/'
    response = copy_route.client.post(url, json={'server_name': 'local-router'})
    assert response.status_code in (401, 403)
    copy_route.factory.assert_not_called()

    copy_route.app.dependency_overrides[copy_route.module.teacher_required] = lambda: SimpleNamespace(
        email='instructor@example.edu', uid='instructor',
    )
    response = copy_route.client.post(url, json={'server_name': 'local-router'})
    assert response.status_code == 201
    copy_route.backend.copy_image.assert_called_once_with(source_name, 'local-router')
    assert response.json()['data']['name'] == 'local-router'
    assert response.json()['data']['is_shared'] is False
    assert response.json()['data']['source_project'] == PROJECT


@pytest.mark.parametrize('extra', [{'project': 'another-project'}, {'is_shared': False}, {'self_link': LOCAL_URL}])
def test_copy_route_rejects_client_destination_and_ownership_fields(copy_route, extra):
    copy_route.app.dependency_overrides[copy_route.module.teacher_required] = lambda: SimpleNamespace(
        email='instructor@example.edu', uid='instructor',
    )
    response = copy_route.client.post('/compute/images/shared-router/copy/', json={
        'server_name': 'local-router', **extra,
    })
    assert response.status_code == 422
    copy_route.factory.assert_not_called()


@pytest.mark.parametrize('requester,allowed', [(TEACHER, False), (ADMIN, True), (None, False)])
@pytest.mark.parametrize('method', ['get', 'list_images', 'list_project_images'])
def test_shared_edit_permission_is_derived_from_requester(editing, requester, allowed, method):
    editing.records['shared-router']['can_edit_shared'] = not allowed
    if method == 'get':
        image = editing.service.get('shared-router', requester=requester)
    elif method == 'list_images':
        image = editing.service.list_images(requester=requester)[0]
    else:
        editing.service.db.query.side_effect = lambda collection_name: (
            list(editing.records.values()) if collection_name == DbCollections.IMAGE else []
        )
        image = editing.service.list_project_images(requester=requester)['custom'][0]
    assert image.can_edit_shared is allowed


@pytest.mark.parametrize('action', [PubSub.Actions.CHECK_OUT, PubSub.Actions.CHECK_IN,
                                  PubSub.Actions.START, PubSub.Actions.STOP, PubSub.Actions.CANCEL])
def test_admin_can_operate_shared_image_without_changing_its_destination(editing, action):
    original = deepcopy(editing.records)
    editing.service.process_action_on_list(ADMIN, {
        'action': str(action.value), 'images': ['shared-router'], 'shared_edit_confirmed': True,
    })
    message = editing.service.pubsub_manager.msg.call_args.kwargs
    assert message['shared_edit_authorized'] == 'true'
    assert message[PubSub.EventAttributes.USER] == ADMIN.email
    assert message[PubSub.EventAttributes.IMAGE_NAME] == 'shared-router'
    if action == PubSub.Actions.CHECK_OUT:
        editing.image_api.get.assert_called_once_with(resource='image-shared-router',
            project=SHARED_PROJECT, fallback_to_shared=False)
    assert editing.records == original


@pytest.mark.parametrize('action', [PubSub.Actions.CHECK_OUT, PubSub.Actions.CHECK_IN, PubSub.Actions.RECHECK_CHECK_IN])
@pytest.mark.parametrize('confirmed', [None, False, 'true', 1])
def test_admin_shared_checkout_and_save_require_explicit_boolean_acknowledgment(editing, action, confirmed):
    with pytest.raises(BadRequest, match='affect multiple sites'):
        editing.service.process_action_on_list(ADMIN, {
            'action': str(action.value), 'images': ['shared-router'], 'shared_edit_confirmed': confirmed,
        })
    editing.service.pubsub_manager.msg.assert_not_called()
    editing.image_api.get.assert_not_called()


def test_teacher_cannot_promote_own_privileges_using_confirmation_fields(editing):
    with pytest.raises(Forbidden):
        editing.service.process_action_on_list(TEACHER, {
            'action': str(PubSub.Actions.CHECK_OUT.value), 'images': ['shared-router'],
            'shared_edit_confirmed': True, 'shared_edit_authorized': 'true', 'is_admin': True,
        })
    editing.service.pubsub_manager.msg.assert_not_called()


def test_local_action_never_inherits_shared_authorization_from_same_batch(editing):
    editing.records['local-router'] = {**SOURCE_RECORD, 'name': 'local-router', 'self_link': LOCAL_URL}
    editing.service.process_action_on_list(ADMIN, {
        'action': str(PubSub.Actions.STOP.value), 'images': ['shared-router', 'local-router'],
    })
    assert [call.kwargs['shared_edit_authorized'] for call in
            editing.service.pubsub_manager.msg.call_args_list] == ['true', 'false']


def test_shared_settings_admin_confirmation_preserves_authoritative_source(editing):
    with pytest.raises(BadRequest, match='affect multiple sites'):
        editing.service.update_image('shared-router', {'description': 'New description'}, requester=ADMIN)
    editing.service.db.update.assert_not_called()
    editing.service.update_image('shared-router', {
        'description': 'New description', 'shared_edit_confirmed': True,
        'self_link': LOCAL_URL, 'is_shared': False, 'source_project': PROJECT,
    }, requester=ADMIN)
    saved = editing.service.db.update.call_args.kwargs['data']
    # Only settings were written; a concurrent check-in retains its source, status and operation.
    assert saved == {'description': 'New description'}


@pytest.mark.parametrize('entrypoint', ['create', 'put'])
def test_build_endpoints_cannot_overwrite_shared_record(editing, entrypoint):
    editing.service.handler = PubSub.Handlers
    editing.service._check_out = Mock()
    original = deepcopy(editing.records)
    data = {'action': str(PubSub.Actions.BUILD.value), 'server_name': 'shared-router',
            'machine_type': 'e2-medium', 'description': 'attempted overwrite',
            'image_template': 'shared-router', 'os': 'linux'}
    with pytest.raises(Conflict):
        if entrypoint == 'create':
            editing.service.create_image_server(TEACHER, data)
        else:
            editing.service.process_action_on_image(TEACHER, data, server_name='shared-router')
    assert editing.records == original
    editing.document.create.assert_not_called()
    editing.service._check_out.assert_not_called()


@pytest.fixture
def snapshots(editing):
    from api.core.compute.snapshot import ComputeSnapshot
    snapshots = object.__new__(ComputeSnapshot)
    snapshots.env = editing.service.env
    snapshots.db = editing.service.db
    snapshots.access = Mock()
    snapshots.logger = Mock()
    snapshots.pubsub_keys = PubSub.EventAttributes
    snapshots.pubsub_manager = Mock()
    return snapshots


@pytest.mark.parametrize('course_object', [PubSub.CourseObjects.TEMPLATE_SERVER, PubSub.CourseObjects.LAB_SERVER])
@pytest.mark.parametrize('action', [PubSub.Actions.SNAPSHOT, PubSub.Actions.RESTORE, PubSub.Actions.DELETE])
def test_shared_snapshots_cannot_bypass_image_warning_flow(snapshots, course_object, action):
    with pytest.raises(BadRequest, match='Manage snapshots on a local copy'):
        snapshots.process_server_action('shared-router', {
            'action': action.value, 'course_object': course_object.value,
            'shared_edit_authorized': 'true', 'shared_edit_confirmed': True,
        }, requester=ADMIN)
    snapshots.pubsub_manager.msg.assert_not_called()


def test_restore_cannot_replace_the_disk_while_check_in_verifies_it(editing, snapshots):
    editing.records['local-router'] = {
        **SOURCE_RECORD, 'name': 'local-router', 'self_link': LOCAL_URL,
        'image_operation': {'action': 'check_in', 'phase': 'waiting_for_image'},
    }
    with pytest.raises(Conflict, match='checking in'):
        snapshots.process_server_action('local-router', {
            'action': PubSub.Actions.RESTORE.value, 'course_object': PubSub.CourseObjects.TEMPLATE_SERVER.value,
        }, requester=TEACHER)
    snapshots.pubsub_manager.msg.assert_not_called()


@pytest.mark.parametrize('endpoint,method', [('/compute/images/', 'post'),
                                            ('/compute/images/shared-router/', 'patch')])
def test_shared_permission_errors_are_returned_as_forbidden(copy_route, endpoint, method):
    copy_route.app.dependency_overrides[copy_route.module.teacher_required] = lambda: TEACHER
    copy_route.backend.process_action_on_list.side_effect = Forbidden('Only administrators can edit shared images.')
    copy_route.backend.update_image.side_effect = Forbidden('Only administrators can edit shared images.')
    response = getattr(copy_route.client, method)(endpoint, json={
        'action': str(PubSub.Actions.CHECK_OUT.value), 'images': ['shared-router'],
        'shared_edit_confirmed': True,
    })
    assert response.status_code == 403
    assert 'Only administrators' in response.json()['detail']


def test_shared_nonadmin_responses_hide_connection_material_without_mutating_copy_source(editing):
    original = deepcopy(editing.records['shared-router'])
    restricted = editing.service.get('shared-router', requester=TEACHER)
    assert restricted.human_interaction == []
    assert restricted.dns_record is None
    assert restricted.startup_script is None
    admin = editing.service.get('shared-router', requester=ADMIN)
    assert admin.human_interaction[0].username == 'instructor'
    assert admin.dns_record == original['dns_record']
    assert editing.records['shared-router'] == original
    copied = editing.service.copy_shared_image('shared-router', 'local-router')
    assert copied.human_interaction[0].username == 'instructor'
