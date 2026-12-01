from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from common.constants.database import DbCollections
from common.exceptions import AgogeValidationError, BadRequest, Conflict, Forbidden
from common.models.users import AgogeUser
from core.specifications.lab_spec_edit import LabSpecsEdit
from core.specifications.utilities.spec_import import SpecResources, inspect_spec, revision, starter_spec


ENV = {'project': 'agoge-test', 'zone': 'us-central1-a', 'region': 'us-central1'}
OWNER = AgogeUser(uid='owner', email='owner@example.com', permissions={'instructor': True})
EDITOR = AgogeUser(uid='editor', email='editor@example.com', permissions={'instructor': True})
OUTSIDER = AgogeUser(uid='outsider', email='outsider@example.com', permissions={'instructor': True})


@pytest.fixture
def edit_service(monkeypatch):
    manager_path = 'core.specifications.utilities.lab_spec_base'
    service = LabSpecsEdit.__new__(LabSpecsEdit)
    service.collection = DbCollections.SPECIFICATION_EDITS
    service.db = MagicMock()
    service.env_dict = ENV
    service.logger = MagicMock()
    cloud_env = MagicMock()
    cloud_env.get_env.return_value = ENV
    monkeypatch.setattr(f'{manager_path}.CloudEnv', lambda **kwargs: cloud_env)
    monkeypatch.setattr(f'{manager_path}.DocumentDatabaseFactory.create_db_object', lambda **kwargs: service.db)
    monkeypatch.setattr(f'{manager_path}.PubSubManager', MagicMock())
    monkeypatch.setattr(SpecResources, 'image', lambda *_: ('available', None))
    monkeypatch.setattr(SpecResources, 'machine', lambda *_: ('available', 'X86_64'))

    published = {
        **starter_spec(), 'id': 'published#1234', 'discriminator': '1234',
        'instructor_id': [OWNER.email, EDITOR.email], 'catalog_owner_uid': OWNER.uid,
        'creation_timestamp': 1000,
    }
    draft = {
        **deepcopy(published), 'parent_id': published['id'], 'edit_id': 'editortest',
        'draft_owner_uid': EDITOR.uid, 'status': 'edit', 'catalog_revision': revision(published),
    }
    parent_ref, draft_ref = MagicMock(), MagicMock()
    parent_ref.get.return_value = SimpleNamespace(exists=True, to_dict=lambda: published)
    draft_ref.get.return_value = SimpleNamespace(exists=True, to_dict=lambda: draft)
    service.db.db.collection.side_effect = lambda collection: SimpleNamespace(
        document=lambda _: parent_ref if collection == DbCollections.CATALOG.value else draft_ref,
    )
    service.db.get.side_effect = lambda collection_name, doc_id: (
        draft if collection_name == DbCollections.SPECIFICATION_EDITS else
        published if collection_name == DbCollections.CATALOG else {}
    )
    transaction = MagicMock()
    service.db.transaction.side_effect = lambda callback: callback(transaction)
    return service, published, draft, transaction, parent_ref, draft_ref


def test_listed_coinstructor_owns_new_draft_without_changing_published_owner(edit_service):
    service, published, draft, transaction, parent_ref, draft_ref = edit_service
    with pytest.raises(Forbidden):
        service.publish(draft['edit_id'], {}, OUTSIDER)
    transaction.set.assert_not_called()

    changes = {'summary': {'name': 'Renamed Lab', 'tags': ['ethics']}}
    report = service.validate(draft['edit_id'], changes, EDITOR)
    assert report['valid']
    assert report['normalized_spec']['summary']['tags'][0]['id'] == 'ethics'
    assert 'catalog_revision' not in report['normalized_spec']
    transaction.set.assert_not_called()

    assert service.publish(draft['edit_id'], changes, EDITOR) == published['id']
    transaction.delete.assert_called_once_with(draft_ref)
    written = transaction.set.call_args.args
    assert written[0] is parent_ref
    assert written[1]['summary']['name'] == 'Renamed Lab'
    assert written[1]['catalog_owner_uid'] == OWNER.uid
    assert written[1]['instructor_id'] == published['instructor_id']
    assert 'draft_owner_uid' not in written[1]


def test_invalid_or_stale_publishing_leaves_both_documents(edit_service):
    service, published, draft, transaction, *_ = edit_service
    with pytest.raises(AgogeValidationError, match='at least one server'):
        service.publish(draft['edit_id'], {'servers': []}, EDITOR)
    published['summary']['name'] = 'Concurrent change'
    with pytest.raises(Conflict, match='changed'):
        service.publish(draft['edit_id'], {}, EDITOR)
    transaction.set.assert_not_called()
    transaction.delete.assert_not_called()


def test_cancel_and_export_draft_never_touch_published_document(edit_service, monkeypatch):
    service, _published, draft, transaction, parent_ref, draft_ref = edit_service
    monkeypatch.setattr(SpecResources, 'image', MagicMock(side_effect=AssertionError('no cloud on download')))
    exported = service.download(draft['edit_id'], {'servers': [], 'summary': {'name': ''}}, EDITOR)
    assert exported['filename'] == 'agoge-lab-draft.json'
    assert exported['spec']['servers'] == []
    assert 'draft_owner_uid' not in exported['spec']
    service.delete_edit(draft['edit_id'], EDITOR)
    transaction.delete.assert_called_once_with(draft_ref)
    transaction.set.assert_not_called()
    parent_ref.get.assert_not_called()


def test_unified_editor_reports_invalid_machine_and_starts_from_real_image_options(edit_service, monkeypatch):
    service, _, draft, transaction, *_ = edit_service
    servers = deepcopy(draft['servers'])
    servers[0].update({'image': 'image-alternate', 'machine_type': 'bad-type'})
    monkeypatch.setattr(SpecResources, 'machine', lambda *_: ('missing', None))
    report = service.validate(draft['edit_id'], {'servers': servers}, EDITOR)
    assert not report['valid']
    assert {error['path'] for error in report['errors']} >= {'servers.0.machine_type', 'servers.0.image'}
    transaction.set.assert_not_called()


def test_digital_twin_and_managed_catalog_types_do_not_require_cloud_topology(edit_service, monkeypatch):
    service, _, _, _, *_ = edit_service
    virtual = {'lab_type': 'digital_twin', 'build_type': 'digital_twin', 'version': '1',
               'summary': {'name': 'VR demo', 'description': 'Classroom demo'}}
    managed = {**virtual, 'lab_type': 'connected_cloud', 'build_type': 'unit', 'unit_type': 'community',
               'managed_cloud_connection': True, 'student_image': 'ubuntu-student'}
    lookup = MagicMock(return_value=('projects/agoge-test/global/images/image-ubuntu-student', []))
    monkeypatch.setattr('core.specifications.utilities.spec_import.student_image_boot_source', lookup)
    for spec in (virtual, managed):
        report, _ = inspect_spec(spec, ENV, OWNER, verify_machines=True)
        assert report['valid'], report
    lookup.assert_called_once_with(ENV, service.db, 'ubuntu-student')

    report, _ = inspect_spec({**virtual, 'networks': [{'name': 'unexpected'}]}, ENV, OWNER)
    assert not report['valid']
    assert 'cannot define cloud topology' in report['errors'][0]['message']
    report, _ = inspect_spec({**managed, 'student_image': None}, ENV, OWNER)
    assert not report['valid']
    assert report['errors'][0]['path'] == 'student_image'


def test_typed_draft_cannot_be_switched_on_save(edit_service):
    service, _, draft, *_ = edit_service
    draft['lab_type'] = 'solo'
    with pytest.raises(BadRequest, match='assigned'):
        service.validate(draft['edit_id'], {'lab_type': 'digital_twin'}, EDITOR)
