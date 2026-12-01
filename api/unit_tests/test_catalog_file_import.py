from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import UploadFile
from google.api_core.exceptions import Forbidden as GoogleForbidden, NotFound as GoogleNotFound
import pytest
from starlette.datastructures import FormData

from common.constants.database import DbCollections
from common.exceptions import AgogeValidationError, BadRequest, Conflict, Forbidden, NotFound
from common.models.users import AgogeUser
from core.specifications.lab_specs import LabSpecs
from core.specifications.utilities.spec_import import (
    SpecResources, inspect_spec, portable_spec, require_replacement, revision, starter_spec,
)
from utilities.infrastructure_as_code.object_validators.networks import NetworksValidator


ENV = {'project': 'agoge-test', 'zone': 'us-central1-a', 'region': 'us-central1'}
INSTRUCTOR = AgogeUser(uid='teacher-1', email='instructor@example.edu', permissions={'instructor': True})
OTHER = AgogeUser(uid='teacher-2', email='other@example.edu', permissions={'instructor': True})


@pytest.fixture
def preflight(monkeypatch):
    module = 'core.specifications.utilities.lab_spec_base'
    mock_env = MagicMock()
    mock_env.get_env.return_value = ENV
    db = MagicMock()
    db.get.return_value = {}
    monkeypatch.setattr(f'{module}.CloudEnv', lambda **_: mock_env)
    monkeypatch.setattr(f'{module}.DocumentDatabaseFactory.create_db_object', lambda **_: db)
    monkeypatch.setattr(f'{module}.PubSubManager', MagicMock())
    monkeypatch.setattr(SpecResources, 'image', lambda *_: ('available', None))
    return db


def test_validation_uses_implicit_network_and_accepts_nullable_historical_fields(preflight):
    spec = starter_spec()
    spec['networks'] = None
    spec['routes'] = None
    spec['servers'][0]['nics'] = None
    report, manager = inspect_spec(spec, ENV, INSTRUCTOR)

    assert report['valid']
    assert manager.spec['networks'][0]['name'] == 'external'
    assert manager.spec['servers'][0]['nics'] == []
    assert spec['networks'] is None
    preflight.update.assert_not_called()


def test_missing_image_removal_requires_opt_in_and_checks_remaining_topology(preflight, monkeypatch):
    spec = starter_spec()
    spec['servers'].append({'name': 'unavailable', 'image': 'image-missing'})
    monkeypatch.setattr(SpecResources, 'image', lambda self, image, *_: (
        ('missing', None) if image == 'image-missing' else ('available', None)
    ))

    report, _ = inspect_spec(spec, ENV, INSTRUCTOR)
    assert not report['valid']
    assert report['missing_resources'][0]['path'] == 'servers.1.image'
    assert report['normalized_spec']['servers'] == spec['servers']

    repaired, _ = inspect_spec(spec, ENV, INSTRUCTOR, remove_missing=True)
    assert repaired['valid']
    assert repaired['removed_resources'][0]['path'] == 'servers.1'
    assert [server['name'] for server in repaired['normalized_spec']['servers']] == ['workstation']

    spec['routes'] = [{
        'name': 'unused-route', 'network': 'external', 'dest_range': '172.16.1.0/24',
        'next_hop_instance': 'unavailable',
    }]
    repaired, _ = inspect_spec(spec, ENV, INSTRUCTOR, remove_missing=True)
    assert not repaired['valid']
    assert any('next-hop server unavailable' in error['message'] for error in repaired['errors'])
    assert repaired['normalized_spec']['routes'] == spec['routes']
    preflight.update.assert_not_called()


def test_all_removed_servers_remain_a_validation_error(preflight, monkeypatch):
    monkeypatch.setattr(SpecResources, 'image', lambda *_: ('missing', None))
    report, manager = inspect_spec(starter_spec(), ENV, INSTRUCTOR, remove_missing=True)
    assert not report['valid'] and manager is None
    assert report['errors'][0]['path'] == 'servers'
    assert report['normalized_spec']['servers'] == []


def test_unverifiable_resource_is_never_removed(preflight, monkeypatch):
    spec = starter_spec()
    monkeypatch.setattr(SpecResources, 'image', lambda *_: ('unverified', None))
    report, _ = inspect_spec(spec, ENV, INSTRUCTOR, remove_missing=True)
    assert not report['valid']
    assert not report['removed_resources']
    assert 'permissions' in report['errors'][0]['message']
    assert report['normalized_spec']['servers'] == spec['servers']


def test_missing_script_removal_preserves_questions_and_surfaces_required_script(preflight, monkeypatch):
    spec = starter_spec()
    spec['assessment'] = {
        'assessment_script': {
            'script': 'startup_scripts/check.py', 'script_language': 'python',
            'operating_system': 'linux', 'server': 'workstation',
        },
        'questions': [{'type': 'input', 'question': 'What is the result?', 'script_assessment': True}],
    }
    monkeypatch.setattr(SpecResources, 'script', lambda *_: 'missing')
    report, _ = inspect_spec(spec, ENV, INSTRUCTOR, remove_missing=True)
    assert not report['valid']
    assert report['removed_resources'][0]['path'] == 'assessment.assessment_script'
    assert report['normalized_spec']['assessment']['questions'] == spec['assessment']['questions']


def test_cloud_image_checks_respect_source_project_and_distinguish_missing(monkeypatch):
    resources = SpecResources(ENV)
    compute = MagicMock()
    resources.compute = compute
    compute.get.side_effect = NotFound('missing')
    assert resources.image('image-absent') == ('missing', None)
    compute.get.assert_called_with(resource='image-absent', project='agoge-test', fallback_to_shared=True)

    compute.get.side_effect = GoogleForbidden('access denied')
    assert resources.image('projects/other-project/global/images/image-example') == ('unverified', None)
    compute.get.assert_called_with(resource='image-example', project='other-project', fallback_to_shared=False)

    compute.get.side_effect = None
    compute.get.return_value = SimpleNamespace(image=SimpleNamespace(
        status='READY', self_link='https://www.googleapis.com/compute/v1/projects/debian-cloud/global/images/debian-12-v1',
    ))
    assert resources.image('projects/debian-cloud/global/images/family/debian-12') == (
        'available', 'projects/debian-cloud/global/images/debian-12-v1',
    )
    compute.get.assert_called_with(resource='debian-12', project='debian-cloud', fallback_to_shared=False, family=True)


def test_startup_bucket_denial_is_unverified_and_missing_blob_is_distinct(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr('core.specifications.utilities.spec_import.storage.Client', lambda **_: client)
    resources = SpecResources(ENV)
    client.get_bucket.side_effect = GoogleNotFound('bucket unavailable')
    assert resources.script('check.py') == 'unverified'
    client.get_bucket.side_effect = None
    client.get_bucket.return_value.blob.return_value.exists.return_value = False
    assert resources.script('else.py') == 'missing'


def test_portable_spec_preserves_declarative_fields_and_omits_runtime_data():
    record = starter_spec()
    record['id'] = 'existing#1234'
    record['catalog_owner_uid'] = INSTRUCTOR.uid
    record['wireguard_lease'] = {'private': 'value'}
    record['servers'][0].update({'startup_script': "#!/bin/sh\ntrue", 'service_accounts': [{'email': 'runtime'}]})
    record['lms_integration'] = {'lms_connection': {'course_code': 123, 'api_key': 'temporary-secret'}}
    export = portable_spec(record)
    assert set(record) - set(export) == {'id', 'catalog_owner_uid', 'wireguard_lease'}
    assert export['servers'][0]['startup_script'] == record['servers'][0]['startup_script']
    assert 'service_accounts' not in export['servers'][0]
    assert export['lms_integration']['lms_connection'] == {'course_code': 123}


def test_validation_reports_schema_path_without_submitted_value(preflight):
    spec = starter_spec()
    spec['servers'][0]['human_interaction'] = [{'protocol': 'ssh', 'password': ['secret-input']}]
    result, manager = inspect_spec(spec, ENV, INSTRUCTOR)
    assert not result['valid'] and manager is None
    assert 'human_interaction' in result['errors'][0]['path']
    assert 'secret-input' not in str(result['errors'])


def test_firewall_gateway_generation_is_idempotent():
    spec = starter_spec()
    spec['firewalls'] = [{'gateway': 'gateway'}]
    NetworksValidator(spec).load()
    NetworksValidator(spec).load()
    assert [network['name'] for network in spec['networks']] == ['external', 'gateway']


def test_replace_checks_permissions_lock_and_revision_inside_transaction():
    specs = LabSpecs.__new__(LabSpecs)
    specs.collection = DbCollections.CATALOG
    specs.db = MagicMock()
    doc = specs.db.db.collection.return_value.document.return_value
    snapshot = doc.get.return_value
    snapshot.exists = True
    tx = MagicMock()
    specs.db.transaction.side_effect = lambda operation: operation(tx)

    old = {**starter_spec(), 'id': 'existing#1234', 'discriminator': '1234',
           'instructor_id': [INSTRUCTOR.email], 'catalog_owner_uid': INSTRUCTOR.uid, 'creation_timestamp': 42}
    snapshot.to_dict.return_value = old
    with pytest.raises(Forbidden):
        require_replacement(old, OTHER)
    with pytest.raises(Conflict):
        require_replacement({**old, 'status': 'edit'}, INSTRUCTOR)
    with pytest.raises(Conflict):
        specs._replace(old['id'], starter_spec(), 'stale', INSTRUCTOR)
    tx.set.assert_not_called()

    updated = deepcopy(old)
    updated['summary']['name'] = 'Updated training lab'
    updated['catalog_owner_uid'] = OTHER.uid
    updated['instructor_id'] = [OTHER.email]
    assert specs._replace(old['id'], updated, revision(old), INSTRUCTOR) == old['id']
    persisted = tx.set.call_args.args[1]
    assert persisted['summary']['name'] == 'Updated training lab'
    for field in ('id', 'discriminator', 'creation_timestamp', 'catalog_owner_uid', 'instructor_id'):
        assert persisted[field] == old[field]


@pytest.mark.asyncio
async def test_invalid_files_and_missing_resources_cannot_save(preflight, monkeypatch):
    specs = LabSpecs.__new__(LabSpecs)
    specs.env_dict = ENV
    specs.collection = DbCollections.CATALOG
    specs.db = preflight
    with pytest.raises(BadRequest, match='one lab specification'):
        await specs.read_uploaded_json(UploadFile(BytesIO(b'[]'), filename='lab.json'))
    with pytest.raises(BadRequest, match='Invalid JSON'):
        await specs.read_uploaded_json(UploadFile(BytesIO(b'{"servers":NaN}'), filename='lab.json'))

    monkeypatch.setattr(SpecResources, 'image', lambda *_: ('missing', None))
    import json
    file = UploadFile(BytesIO(json.dumps(starter_spec()).encode()), filename='lab.json')
    with pytest.raises(AgogeValidationError, match='was not found'):
        await specs.upload_file(file, FormData({'remove_missing': 'true'}), INSTRUCTOR)
    specs.db.transaction.assert_not_called()


def test_check_and_remove_missing_site_instructions_without_touching_external_links(preflight):
    spec = starter_spec()
    spec['summary']['teacher_instructions_url'] = 'a' * 32
    spec['summary']['student_instructions_url'] = 'https://example.edu/lab-guide'

    report, _ = inspect_spec(spec, ENV, INSTRUCTOR)
    assert not report['valid']
    assert report['missing_resources'][0]['path'] == 'summary.teacher_instructions_url'
    assert report['normalized_spec']['summary'] == spec['summary']
    preflight.get.assert_any_call(collection_name=DbCollections.INSTRUCTIONS, doc_id='a' * 32)

    repaired, _ = inspect_spec(spec, ENV, INSTRUCTOR, remove_missing=True)
    assert repaired['valid']
    assert repaired['removed_resources'][0]['path'] == 'summary.teacher_instructions_url'
    assert 'teacher_instructions_url' not in repaired['normalized_spec']['summary']
    assert repaired['normalized_spec']['summary']['student_instructions_url'] == 'https://example.edu/lab-guide'
    preflight.delete.assert_not_called()


def test_instruction_permission_failure_does_not_remove_reference(preflight):
    spec = starter_spec()
    spec['summary']['student_instructions_url'] = 'b' * 32
    def lookup(collection_name, doc_id):
        if collection_name == DbCollections.INSTRUCTIONS:
            raise GoogleForbidden('access denied')
        return {}

    preflight.get.side_effect = lookup

    report, _ = inspect_spec(spec, ENV, INSTRUCTOR, remove_missing=True)
    assert not report['valid']
    assert report['errors'][0]['path'] == 'summary.student_instructions_url'
    assert not report['removed_resources']
    assert report['normalized_spec']['summary'] == spec['summary']
