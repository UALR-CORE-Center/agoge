"""Cloud Storage boundaries for the lab file library."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google.api_core.exceptions import Forbidden as StorageForbidden
from google.api_core.exceptions import PreconditionFailed as StoragePreconditionFailed
from google.api_core.exceptions import from_http_status
from google.cloud import storage

from common.exceptions import BadRequest, Conflict, NotFound, NotReady, ServiceUnavailable
from core import lab_file_storage
from core.lab_file_storage import LabFileStorage


PROJECT = 'test-dev-787001'
PROJECT_NUMBER = '123456789'
PARENT = 'parent-project'
FILE_ID = 'a' * 32
VERSION_ID = 'b' * 32
COPY_FILE_ID = 'c' * 32
COPY_VERSION_ID = 'd' * 32
OBJECT = f'files/{FILE_ID}/versions/{VERSION_ID}'
CHECKSUM = 'Tleebw=='
ORIGIN = 'https://lab.example.edu'
UPLOAD_URL = f'https://storage.googleapis.com/{PROJECT}-lab-files/{OBJECT}'
SESSION = f'{UPLOAD_URL}?upload_id=session-token'


@pytest.fixture
def adapter():
    client = Mock(spec=storage.Client)
    bucket = client.get_bucket.return_value
    bucket.project_number = int(PROJECT_NUMBER)
    bucket.iam_configuration.uniform_bucket_level_access_enabled = True
    bucket.iam_configuration.public_access_prevention = 'enforced'
    return LabFileStorage(PROJECT, storage_client=client, project_number=PROJECT_NUMBER)


@pytest.fixture
def transport(monkeypatch):
    credentials = Mock()
    monkeypatch.setattr(lab_file_storage.google.auth, 'default', lambda **kwargs: (credentials, PROJECT))
    request = Mock()
    request.__enter__ = Mock(return_value=request)
    request.__exit__ = Mock()
    session = Mock(return_value=request)
    monkeypatch.setattr(lab_file_storage, 'AuthorizedSession', session)
    return request


def test_resumable_upload_sends_create_only_precondition_size_origin_and_checksum(adapter, transport):
    transport.post.return_value = SimpleNamespace(status_code=201, headers={'Location': SESSION})

    assert adapter.begin_upload(
        FILE_ID, VERSION_ID, size_bytes=1024, content_type='application/octet-stream',
        crc32c=CHECKSUM, origin=ORIGIN,
    ) == SESSION

    assert transport.post.call_args.args == (UPLOAD_URL,)
    request = transport.post.call_args.kwargs
    assert request['headers'] == {
        'Content-Type': 'application/octet-stream', 'Origin': ORIGIN,
        'x-goog-resumable': 'start', 'x-goog-if-generation-match': '0',
        'x-goog-meta-expected-size': '1024', 'x-goog-meta-expected-crc32c': CHECKSUM,
        'x-goog-meta-original-content-type': 'application/octet-stream',
    }
    assert request['data'] == b''
    assert request['allow_redirects'] is False


@pytest.mark.parametrize('location', [
    SESSION.replace('https://', 'http://'), SESSION.replace('storage.googleapis.com', 'example.com'),
    SESSION.replace(PROJECT, PARENT), UPLOAD_URL, SESSION + '#fragment',
])
def test_resumable_upload_rejects_unexpected_session_locations(adapter, transport, location):
    transport.post.return_value = SimpleNamespace(status_code=201, headers={'Location': location})
    with pytest.raises(ServiceUnavailable, match='did not return a valid upload session'):
        adapter.begin_upload(FILE_ID, VERSION_ID, size_bytes=1024, content_type='application/octet-stream', crc32c=CHECKSUM)


@pytest.mark.parametrize('invalid', [
    {'file_id': '../../catalog.json'}, {'size_bytes': 0}, {'crc32c': 'not-checksum'},
    {'origin': 'https://example.edu/path'}, {'origin': 'https://example.edu\r\n'},
    {'origin': 'https://user@example.edu'}, {'content_type': 'application/json;\ninvalid'},
])
def test_upload_rejects_invalid_values_before_using_storage(adapter, invalid):
    kwargs = {
        'file_id': FILE_ID, 'version_id': VERSION_ID, 'size_bytes': 1024,
        'content_type': 'application/octet-stream', 'crc32c': CHECKSUM, 'origin': ORIGIN,
    }
    with pytest.raises(BadRequest):
        adapter.begin_upload(**(kwargs | invalid))
    adapter.storage.get_bucket.assert_not_called()


@pytest.mark.parametrize('wrong_metadata', [
    {'project_number': 987654321}, {'uniform_bucket_level_access_enabled': False},
    {'public_access_prevention': 'inherited'},
])
def test_private_bucket_validation_blocks_upload_to_an_unconfigured_bucket(adapter, transport, wrong_metadata):
    bucket = adapter.storage.get_bucket.return_value
    for field, value in wrong_metadata.items():
        setattr(bucket if field == 'project_number' else bucket.iam_configuration, field, value)
    with pytest.raises(ServiceUnavailable, match='private bucket configuration'):
        adapter.begin_upload(FILE_ID, VERSION_ID, size_bytes=1024, content_type='application/octet-stream', crc32c=CHECKSUM)
    transport.post.assert_not_called()


def test_verify_upload_returns_the_generation_only_when_size_and_checksum_match(adapter):
    get_blob = adapter.storage.get_bucket.return_value.get_blob
    get_blob.return_value = SimpleNamespace(size=1024, crc32c=CHECKSUM, generation=12345)

    assert adapter.verify_upload(FILE_ID, VERSION_ID, size_bytes=1024, crc32c=CHECKSUM) == '12345'
    assert adapter.storage.get_bucket.call_args.args == (f'{PROJECT}-lab-files',)
    assert get_blob.call_args.args == (OBJECT,)

    get_blob.return_value.size = 1023
    with pytest.raises(BadRequest, match='size and checksum'):
        adapter.verify_upload(FILE_ID, VERSION_ID, size_bytes=1024, crc32c=CHECKSUM)
    # A transfer instance caches the validated site bucket after the first use.
    assert adapter.storage.get_bucket.call_count == 1
    get_blob.return_value.size = 1024
    get_blob.return_value.crc32c = 'AAAAAA=='
    with pytest.raises(BadRequest, match='size and checksum'):
        adapter.verify_upload(FILE_ID, VERSION_ID, size_bytes=1024, crc32c=CHECKSUM)


def test_verify_upload_reports_an_incomplete_upload(adapter):
    adapter.storage.get_bucket.return_value.get_blob.return_value = None
    with pytest.raises(NotReady, match='has not finished'):
        adapter.verify_upload(FILE_ID, VERSION_ID, size_bytes=1024, crc32c=CHECKSUM)


def test_download_signs_the_exact_generation_for_attachment(adapter, monkeypatch):
    signer = {'service_account_email': 'agoge@example.net', 'access_token': 'token'}
    monkeypatch.setattr(lab_file_storage, 'storage_signing_kwargs', lambda: signer)
    bucket = adapter.storage.bucket.return_value
    sign = bucket.get_blob.return_value.generate_signed_url
    sign.return_value = 'https://storage.googleapis.com/signed'

    assert adapter.download(
        FILE_ID, VERSION_ID, generation='12345', filename='Pi "é".img', source_project=PARENT,
    ) == 'https://storage.googleapis.com/signed'

    adapter.storage.bucket.assert_called_once_with(f'{PARENT}-shared-lab-files')
    assert bucket.get_blob.call_args.args == (OBJECT,)
    assert bucket.get_blob.call_args.kwargs['generation'] == 12345
    sign.assert_called_once_with(
        version='v4', method='GET', expiration=timedelta(minutes=15), generation=12345,
        response_type='application/octet-stream', response_disposition="attachment; filename*=UTF-8''Pi%20%22%C3%A9%22.img",
        **signer,
    )


def test_download_reports_a_missing_generation(adapter):
    adapter.storage.get_bucket.return_value.get_blob.return_value = None
    with pytest.raises(NotFound):
        adapter.download(FILE_ID, VERSION_ID, generation='12345', filename='disk.img')


@pytest.mark.parametrize('source_project', [None, PROJECT, PARENT])
def test_copy_pins_source_generation_and_continues_object_rewrite(adapter, source_project):
    source = Mock(size=2048, crc32c=CHECKSUM)
    destination = Mock(size=2048, crc32c=CHECKSUM, generation=32145)
    destination.rewrite.side_effect = [('rewrite-token', 1024, 2048), (None, 2048, 2048)]
    destination_object = f'files/{COPY_FILE_ID}/versions/{COPY_VERSION_ID}'
    destination_bucket = adapter.storage.get_bucket.return_value
    source_bucket = adapter.storage.bucket.return_value if source_project else destination_bucket
    if source_project:
        source_bucket.get_blob.return_value = source
        source_bucket.blob.return_value = source
        destination_bucket.get_blob.return_value = None
        destination_bucket.blob.return_value = destination
    else:
        destination_bucket.get_blob.side_effect = [None, source, None]
        destination_bucket.blob.side_effect = [destination, source, destination]

    kwargs = {
        'source_generation': '12345', 'source_project': source_project, 'file_id': COPY_FILE_ID,
        'version_id': COPY_VERSION_ID, 'size_bytes': 2048, 'crc32c': CHECKSUM,
    }
    assert adapter.advance_copy(FILE_ID, VERSION_ID, **kwargs) == {'generation': None, 'token': 'rewrite-token'}
    assert adapter.advance_copy(FILE_ID, VERSION_ID, token='rewrite-token', **kwargs) == {
        'generation': '32145', 'token': None,
    }

    if source_project:
        assert [call.args for call in adapter.storage.bucket.call_args_list] == [(f'{source_project}-shared-lab-files',)] * 2
    else:
        adapter.storage.bucket.assert_not_called()
    source_reads = [call for call in source_bucket.get_blob.call_args_list if call.args == (OBJECT,)]
    assert len(source_reads) == 1
    assert source_reads[0].kwargs['generation'] == 12345
    source_handles = [call for call in source_bucket.blob.call_args_list if call.args == (OBJECT,)]
    assert len(source_handles) == 1
    assert source_handles[0].kwargs['generation'] == 12345
    destination_handles = [call for call in destination_bucket.blob.call_args_list if call.args == (destination_object,)]
    assert len(destination_handles) == 2
    for call, token in zip(destination.rewrite.call_args_list, [None, 'rewrite-token'], strict=True):
        assert call.args == (source,)
        assert call.kwargs['token'] == token
        assert call.kwargs['if_generation_match'] == 0
        assert call.kwargs['if_source_generation_match'] == 12345


def test_copy_recovers_a_matching_destination_before_rewrite(adapter):
    bucket = adapter.storage.get_bucket.return_value
    bucket.get_blob.return_value = Mock(size=2048, crc32c=CHECKSUM, generation=32145)
    assert adapter.advance_copy(
        FILE_ID, VERSION_ID, source_generation='12345', file_id=COPY_FILE_ID, version_id=COPY_VERSION_ID,
        size_bytes=2048, crc32c=CHECKSUM, token='stale',
    ) == {'generation': '32145', 'token': None}
    bucket.blob.assert_not_called()


def test_copy_recovers_only_known_expired_tokens(adapter):
    bucket = adapter.storage.get_bucket.return_value
    bucket.get_blob.return_value = None
    bucket.blob.return_value.rewrite.side_effect = from_http_status(410, 'expired token')

    assert adapter.advance_copy(
        FILE_ID, VERSION_ID, source_generation='12345', file_id=COPY_FILE_ID, version_id=COPY_VERSION_ID,
        size_bytes=2048, crc32c=CHECKSUM, token='stale',
    ) == {'generation': None, 'token': None}


def test_copy_recovers_if_another_step_finished_first(adapter):
    bucket = adapter.storage.get_bucket.return_value
    bucket.get_blob.side_effect = [None, Mock(size=2048, crc32c=CHECKSUM, generation=32145)]
    bucket.blob.return_value.rewrite.side_effect = StoragePreconditionFailed('target already created')

    assert adapter.advance_copy(
        FILE_ID, VERSION_ID, source_generation='12345', file_id=COPY_FILE_ID, version_id=COPY_VERSION_ID,
        size_bytes=2048, crc32c=CHECKSUM, token='stale',
    ) == {'generation': '32145', 'token': None}


def test_copy_rejects_incorrect_destination_bytes(adapter):
    bucket = adapter.storage.get_bucket.return_value
    bucket.get_blob.return_value = Mock(size=2048, crc32c='AAAAAA==', generation=32145)
    with pytest.raises(Conflict, match='does not match the selected version'):
        adapter.advance_copy(
            FILE_ID, VERSION_ID, source_generation='12345', file_id=COPY_FILE_ID, version_id=COPY_VERSION_ID,
            size_bytes=2048, crc32c=CHECKSUM,
        )
    bucket.blob.assert_not_called()


def test_copy_step_ends_when_the_deadline_expires(adapter, monkeypatch):
    monkeypatch.setattr(lab_file_storage, 'monotonic', Mock(side_effect=[0, 19]))

    with pytest.raises(ServiceUnavailable, match='timed out'):
        adapter.advance_copy(
            FILE_ID, VERSION_ID, source_generation='12345', file_id=COPY_FILE_ID, version_id=COPY_VERSION_ID,
            size_bytes=2048, crc32c=CHECKSUM,
        )
    adapter.storage.get_bucket.assert_not_called()


def test_upload_exposes_a_conflict_without_the_provider_response(adapter, transport):
    transport.post.return_value = SimpleNamespace(status_code=412)
    with pytest.raises(Conflict, match='already contains an upload'):
        adapter.begin_upload(FILE_ID, VERSION_ID, size_bytes=1024, content_type='application/octet-stream', crc32c=CHECKSUM)


def test_manifest_is_read_from_the_curated_bucket_and_pinned_to_generation(adapter):
    bucket = adapter.storage.bucket.return_value
    manifest = bucket.get_blob.return_value
    manifest.size = 12
    manifest.generation = 12345
    manifest.download_as_bytes.return_value = b'{"files":[]}'

    assert adapter.shared_catalog(PARENT) == {'files': []}
    adapter.storage.bucket.assert_called_once_with(f'{PARENT}-shared-lab-files')
    assert bucket.get_blob.call_args.args == ('catalog.json',)
    assert manifest.download_as_bytes.call_args.kwargs['if_generation_match'] == 12345


def test_manifest_size_and_format_are_bounded(adapter):
    manifest = adapter.storage.bucket.return_value.get_blob.return_value
    manifest.size = 1024 * 1024 + 1
    manifest.generation = 12345
    with pytest.raises(ServiceUnavailable, match='1 MiB limit'):
        adapter.shared_catalog(PARENT)
    manifest.download_as_bytes.assert_not_called()

    manifest.size = 2
    manifest.download_as_bytes.return_value = b'[]'
    with pytest.raises(ServiceUnavailable, match='could not read the shared lab file catalog'):
        adapter.shared_catalog(PARENT)


def test_manifest_permission_failure_uses_a_safe_error(adapter):
    adapter.storage.bucket.return_value.get_blob.side_effect = StorageForbidden('private bucket response')
    with pytest.raises(ServiceUnavailable, match='could not read the shared lab file catalog') as exc:
        adapter.shared_catalog(PARENT)
    assert 'private bucket response' not in str(exc.value)
