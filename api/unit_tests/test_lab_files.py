from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from common.exceptions import BadRequest, Conflict, NotFound, NotReady, ServiceUnavailable
from common.models.users import AgogeUser
from core.lab_files import CHECKOUT_DURATION, COPY_STEP_LEASE, LabFiles


class Document:
    def __init__(self, db, path):
        self.db = db
        self.path = path

    def get(self, transaction=None):
        if transaction is not None:
            assert not transaction.writes, 'Firestore reads precede writes'
        value = self.db.get(self.path)
        return SimpleNamespace(exists=value is not None, to_dict=lambda: deepcopy(value))

    def create(self, value):
        assert self.path not in self.db
        self.db[self.path] = deepcopy(value)

    def collection(self, name):
        return Collection(self.db, (*self.path, name))


class Collection:
    def __init__(self, db, path):
        self.db = db
        self.path = path

    def document(self, name):
        return Document(self.db, (*self.path, name))

    def stream(self):
        return [
            Document(self.db, path).get()
            for path in self.db
            if path[:-1] == self.path
        ]


class Database:
    def __init__(self):
        self.records = {}
        self.db = SimpleNamespace(collection=lambda name: Collection(self.records, (name,)))

    def transaction(self, callback):
        writes = []
        transaction = SimpleNamespace(
            writes=writes,
            create=lambda ref, value: writes.append(lambda: ref.create(value)),
            update=lambda ref, value: writes.append(lambda: self.records[ref.path].update(deepcopy(value))),
        )
        result = callback(transaction)
        for apply in writes:
            apply()
        return result


OWNER = AgogeUser(uid='owner', name='Instructor One', email='one@example.edu')
OTHER = AgogeUser(uid='other', name='Instructor Two', email='two@example.edu')
FILE_FIELDS = {'name': 'Space lab configuration', 'kind': 'configuration'}
UPLOAD_FIELDS = {'filename': 'lab.yaml', 'size': 10, 'crc32c': 'AAAAAA==', 'change_note': 'New config'}
SHARED_ID = 'a' * 32
SHARED_VERSION = 'b' * 32
COPY_REQUEST = 'c' * 32
COPY_NAME = 'My Pi image'


@pytest.fixture
def lab_files(monkeypatch):
    monkeypatch.delenv('AGOGE_LAB_FILES_SHARED_PROJECT', raising=False)
    clock = SimpleNamespace(now=datetime(2026, 12, 3, tzinfo=timezone.utc))
    storage = Mock()
    storage.begin_upload.return_value = 'https://example.org/upload'
    storage.verify_upload.return_value = '1234567890'
    storage.download.return_value = 'https://example.org/download'
    service = LabFiles(
        {'project': 'site-project', 'parent_project': 'shared-parent'},
        db=Database(), storage=storage, clock=lambda: clock.now,
    )
    return service, storage, clock


def start(site, file_id, user=OWNER):
    return site.begin_upload(file_id, user, UPLOAD_FIELDS)['upload_id']


def publish(site, file_id, user=OWNER):
    return site.finish_upload(file_id, start(site, file_id, user), user)


def test_first_check_in_is_retryable_and_keeps_draft_private(lab_files):
    site, storage, _ = lab_files
    file = site.create(OWNER, FILE_FIELDS)
    file_id = file['id']
    assert file['checkout']['mine']
    assert file['current_version'] is None
    assert not site.list_files(OTHER)
    with pytest.raises(NotFound):
        site.checkout(file_id, OTHER)

    upload_id = start(site, file_id)
    storage.verify_upload.side_effect = NotReady()
    with pytest.raises(NotReady):
        site.finish_upload(file_id, upload_id, OWNER)
    assert site.list_files(OWNER)[0]['current_version'] is None
    with pytest.raises(NotFound):
        site.download(file_id, upload_id, OWNER)

    storage.verify_upload.side_effect = None
    checked_in = site.finish_upload(file_id, upload_id, OWNER)
    assert checked_in == site.finish_upload(file_id, upload_id, OWNER)
    assert storage.verify_upload.call_count == 2
    assert checked_in['checkout'] is None
    assert checked_in['current_version']['number'] == 1
    assert 'generation' not in checked_in['current_version']
    assert site.list_files(OTHER) == [checked_in]


def test_cancelled_first_upload_keeps_recoverable_draft(lab_files):
    site, storage, _ = lab_files
    file_id = site.create(OWNER, FILE_FIELDS)['id']
    stale_upload = start(site, file_id)
    cancelled = site.cancel(file_id, OWNER)
    assert site.list_files(OWNER) == [cancelled]
    assert cancelled['checkout'] is None
    assert cancelled['current_version'] is None
    with pytest.raises(Conflict):
        site.finish_upload(file_id, stale_upload, OWNER)
    storage.verify_upload.assert_not_called()
    site.checkout(file_id, OWNER)
    assert publish(site, file_id)['current_version']['number'] == 1


def test_publish_rechecks_checkout_after_verifying_storage(lab_files):
    site, storage, _ = lab_files
    file_id = site.create(OWNER, FILE_FIELDS)['id']
    initial = publish(site, file_id)['current_version']
    site.checkout(file_id, OWNER)
    assert site.list_files(OTHER)[0]['checkout']['by'] == OWNER.name
    assert site.download(file_id, initial['id'], OTHER) == {'url': 'https://example.org/download'}
    with pytest.raises(Conflict):
        site.checkout(file_id, OTHER)
    with pytest.raises(Conflict):
        site.cancel(file_id, OTHER)
    with pytest.raises(Conflict):
        site.restore(file_id, initial['id'], OWNER)
    pending = start(site, file_id)

    def cancel_while_checking(*args, **kwargs):
        site.cancel(file_id, OWNER)
        return '2345678901'

    storage.verify_upload.side_effect = cancel_while_checking
    with pytest.raises(Conflict):
        site.finish_upload(file_id, pending, OWNER)
    assert site.list_files(OTHER)[0]['current_version'] == initial
    assert site.versions(file_id, OWNER) == [initial]


def test_expiry_and_restore_preserve_monotonic_version_numbers(lab_files):
    site, _, clock = lab_files
    file_id = site.create(OWNER, FILE_FIELDS)['id']
    first = publish(site, file_id)['current_version']
    site.checkout(file_id, OWNER)
    stale = start(site, file_id)
    clock.now += CHECKOUT_DURATION
    assert site.list_files(OTHER)[0]['checkout'] is None
    site.checkout(file_id, OTHER)
    with pytest.raises(Conflict):
        site.finish_upload(file_id, stale, OWNER)
    second = publish(site, file_id, OTHER)['current_version']
    assert second['number'] == 2
    restored = site.restore(file_id, first['id'], OTHER)
    assert restored['current_version'] == first
    site.checkout(file_id, OTHER)
    third = publish(site, file_id, OTHER)['current_version']
    assert third['number'] == 3
    assert site.versions(file_id, OWNER) == [third, second, first]


def configure_shared(site, storage):
    version = {
        **UPLOAD_FIELDS, 'id': SHARED_VERSION, 'number': 4, 'generation': '1234567890',
        'object_name': f'files/{SHARED_ID}/versions/{SHARED_VERSION}',
        'created_at': '2026-11-10T12:00:00Z', 'private_field': 'never show this',
    }
    entry = {
        'id': SHARED_ID,
        'name': 'Pi test image',
        'kind': 'raspberry_pi_image',
        'board_model': 'Raspberry Pi 5',
        'architecture': 'arm64',
        'current_version_id': SHARED_VERSION,
        'versions': [version],
    }
    site.shared_project = 'shared-parent'
    storage.shared_catalog.return_value = {'files': [entry]}
    return entry


def test_shared_history_uses_curated_bucket_and_hides_storage_details(lab_files):
    site, storage, _ = lab_files
    entry = configure_shared(site, storage)
    shared = site.list_files(OWNER)[0]
    assert shared['source'] == 'shared'
    assert site.versions(SHARED_ID, OWNER, 'shared') == [shared['current_version']]
    assert 'generation' not in shared['current_version']
    assert 'object_name' not in shared['current_version']
    assert 'private_field' not in shared['current_version']
    with pytest.raises(NotFound):
        site.versions(SHARED_ID, OWNER)
    site.download(SHARED_ID, SHARED_VERSION, OWNER, 'shared')
    storage.download.assert_called_once_with(
        SHARED_ID, SHARED_VERSION, generation='1234567890',
        filename=UPLOAD_FIELDS['filename'], source_project='shared-parent',
    )
    entry['versions'][0]['object_name'] = 'private/elsewhere'
    with pytest.raises(ServiceUnavailable):
        site.download(SHARED_ID, SHARED_VERSION, OWNER, 'shared')
    assert site.list_files(OWNER) == []


def test_copy_resumes_pinned_generation_and_is_idempotent(lab_files):
    site, storage, _ = lab_files
    entry = configure_shared(site, storage)
    storage.advance_copy.side_effect = [
        {'generation': None, 'token': 'private-rewrite-token'},
        {'generation': '9876543210', 'token': None},
    ]

    assert site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST) == {'status': 'copying'}
    assert [item['source'] for item in site.list_files(OWNER)] == ['shared']
    # A later catalog update must not alter an already authorized copy.
    entry['versions'][0]['generation'] = '5555555555'
    result = site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST)
    item = result['item']
    assert result == site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST)
    assert result['status'] == 'ready'
    assert item['name'] == COPY_NAME
    assert item['source'] == 'site'
    assert item['checkout']['mine']
    assert item['current_version']['number'] == 1
    assert [file['source'] for file in site.list_files(OWNER)] == ['site', 'shared']
    assert storage.advance_copy.call_count == 2
    assert storage.advance_copy.call_args.kwargs == {
        'source_project': 'shared-parent',
        'source_generation': '1234567890',
        'size_bytes': UPLOAD_FIELDS['size'],
        'crc32c': UPLOAD_FIELDS['crc32c'],
        'file_id': item['id'],
        'version_id': item['current_version']['id'],
        'token': 'private-rewrite-token',
    }
    with pytest.raises(Conflict):
        site.copy(SHARED_ID, 'Different name', OWNER, COPY_REQUEST)


def test_copy_step_lease_recovers_after_worker_disappears(lab_files):
    site, storage, clock = lab_files
    configure_shared(site, storage)

    def first_step(*args, **kwargs):
        assert site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST) == {'status': 'copying'}
        # Simulate a stopped worker that loses the response and never releases its lease.
        raise RuntimeError('worker stopped')

    storage.advance_copy.side_effect = first_step
    with pytest.raises(RuntimeError):
        site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST)
    assert site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST) == {'status': 'copying'}
    assert storage.advance_copy.call_count == 1

    clock.now += COPY_STEP_LEASE
    storage.advance_copy.side_effect = None
    storage.advance_copy.return_value = {'generation': '3456789012', 'token': None}
    assert site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST)['status'] == 'ready'
    assert storage.advance_copy.call_count == 2


def test_unavailable_shared_catalog_does_not_hide_local_files(lab_files):
    site, storage, _ = lab_files
    local = site.create(OWNER, FILE_FIELDS)
    configure_shared(site, storage)
    storage.shared_catalog.side_effect = ServiceUnavailable()
    assert site.list_files(OWNER) == [local]
    site.shared_project = 'some-other-project'
    with pytest.raises(ServiceUnavailable):
        site.copy(SHARED_ID, COPY_NAME, OWNER, COPY_REQUEST)
    assert storage.shared_catalog.call_count == 1


@pytest.mark.parametrize('changes', [
    {'size': True}, {'size': 0}, {'crc32c': 'AAAAAQ'}, {'crc32c': 'AAAAAB=='}, {'filename': '../lab.yaml'},
])
def test_reject_invalid_upload_metadata_before_reserving(lab_files, changes):
    site, storage, _ = lab_files
    file_id = site.create(OWNER, FILE_FIELDS)['id']
    with pytest.raises(BadRequest):
        site.begin_upload(file_id, OWNER, {**UPLOAD_FIELDS, **changes})
    storage.begin_upload.assert_not_called()
