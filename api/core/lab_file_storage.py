"""Private Cloud Storage transfers for immutable lab file versions."""

from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import timedelta
from time import monotonic
from urllib.parse import parse_qs, quote, urlsplit

import google.auth
from google.api_core.exceptions import GoogleAPIError, NotFound as StorageNotFound
from google.api_core.exceptions import PreconditionFailed as StoragePreconditionFailed
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.cloud import storage
from google.resumable_media.common import DataCorruption, InvalidResponse
from requests.exceptions import RequestException

from common.exceptions import BadRequest, Conflict, NotFound, NotReady, ServiceUnavailable
from common.utilities.gcp.storage_signing import storage_signing_kwargs


_PROJECT_ID = re.compile(r'[a-z][a-z0-9-]{0,29}')
_FILE_ID = re.compile(r'[a-f0-9]{32}')
_MEDIA_TYPE = re.compile(r'[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+')
_GENERATION = re.compile(r'[1-9][0-9]{0,19}')
_REQUEST_TIMEOUT = 15
_COPY_STEP_TIMEOUT = 18
_COPY_CALL_TIMEOUT = 6
_DOWNLOAD_LIFETIME = timedelta(minutes=15)
_MANIFEST_LIMIT = 1024 * 1024
_STORAGE_HOST = 'storage.googleapis.com'
_PROVIDER_ERRORS = (GoogleAPIError, GoogleAuthError, RequestException, InvalidResponse, DataCorruption)


class LabFileStorage:
    def __init__(self, project: str, storage_client: storage.Client | None = None, *,
                 project_number: str | int | None = None) -> None:
        self._project = project
        self._project_number = str(project_number)
        self._storage = storage_client
        self._bucket_name = self._bucket_for(project)
        self._local_bucket: storage.Bucket | None = None

    @property
    def storage(self) -> storage.Client:
        if self._storage is None:
            self._storage = storage.Client(project=self._project)
        return self._storage

    def begin_upload(self, file_id: str, version_id: str, *, size_bytes: int,
                     content_type: str, crc32c: str, origin: str | None = None) -> str:
        name = self._object_name(file_id, version_id)
        self._validate_upload(size_bytes, crc32c)
        if not isinstance(content_type, str) or len(content_type) > 127 or not _MEDIA_TYPE.fullmatch(content_type):
            raise BadRequest('Provide a valid MIME type for the lab file.')
        if origin is not None:
            self._validate_origin(origin)

        self._site_bucket()
        path = f'/{self._bucket_name}/{name}'
        headers = {
            'Content-Type': 'application/octet-stream',
            'x-goog-resumable': 'start',
            'x-goog-if-generation-match': '0',
            'x-goog-meta-expected-size': str(size_bytes),
            'x-goog-meta-expected-crc32c': crc32c,
            'x-goog-meta-original-content-type': content_type,
        }
        if origin is not None:
            headers['Origin'] = origin
        # The XML endpoint applies the bucket CORS configuration and exposes Range
        # to browsers during resumable transfers.
        try:
            credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
            with AuthorizedSession(credentials) as session:
                response = session.post(f'https://{_STORAGE_HOST}{path}', headers=headers, data=b'',
                                        timeout=_REQUEST_TIMEOUT, allow_redirects=False)
        except _PROVIDER_ERRORS as exc:
            raise ServiceUnavailable('Lab file storage could not start the upload. Try again.') from exc
        if response.status_code == 412:
            raise Conflict('This lab file version already contains an upload.')
        if response.status_code != 201:
            raise ServiceUnavailable('Lab file storage could not start the upload. Try again.')
        return self._upload_location(response.headers.get('Location', ''), path)

    def verify_upload(self, file_id: str, version_id: str, *, size_bytes: int, crc32c: str) -> str:
        name = self._object_name(file_id, version_id)
        self._validate_upload(size_bytes, crc32c)
        try:
            blob = self._site_bucket().get_blob(name, timeout=_REQUEST_TIMEOUT, retry=None)
        except _PROVIDER_ERRORS as exc:
            raise ServiceUnavailable('Lab file storage could not verify the upload. Try again.') from exc
        if blob is None:
            raise NotReady('The upload has not finished. Retry after uploading the entire file.')
        if blob.size != size_bytes or blob.crc32c != crc32c:
            raise BadRequest('The uploaded file does not match the declared size and checksum.')
        return self._stored_generation(blob)

    def download(self, file_id: str, version_id: str, *, generation: str, filename: str,
                 source_project: str | None = None) -> str:
        name = self._object_name(file_id, version_id)
        generation_number = self._generation_number(generation)
        try:
            bucket = (self.storage.bucket(self._bucket_for(source_project, shared=True))
                      if source_project is not None else self._site_bucket())
            blob = bucket.get_blob(
                name, generation=generation_number, timeout=_REQUEST_TIMEOUT, retry=None,
            )
            if blob is None:
                raise NotFound('This lab file version could not be found in storage.')
            return blob.generate_signed_url(
                version='v4', method='GET', expiration=_DOWNLOAD_LIFETIME,
                generation=generation_number, response_type='application/octet-stream',
                response_disposition=f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
                **storage_signing_kwargs(),
            )
        except (*_PROVIDER_ERRORS, AttributeError, ValueError) as exc:
            raise ServiceUnavailable('Lab file storage could not prepare the download. Try again.') from exc

    def advance_copy(self, source_file_id: str, source_version_id: str, *, source_generation: str, file_id: str,
                     version_id: str, size_bytes: int, crc32c: str, source_project: str | None = None,
                     token: str | None = None) -> dict[str, str | None]:
        """Run one copy step, or recover a copy that finished before its state was saved."""
        source_name = self._object_name(source_file_id, source_version_id)
        destination_name = self._object_name(file_id, version_id)
        generation = self._generation_number(source_generation)
        self._validate_upload(size_bytes, crc32c)
        deadline = monotonic() + _COPY_STEP_TIMEOUT
        try:
            current_bucket = self._site_bucket(timeout=self._copy_timeout(deadline))
            destination = current_bucket.get_blob(destination_name, timeout=self._copy_timeout(deadline), retry=None)
            if destination is not None:
                return self._verified_copy(destination, size_bytes, crc32c)

            bucket = (self.storage.bucket(self._bucket_for(source_project, shared=True))
                      if source_project is not None else current_bucket)
            if token is None:
                source = bucket.get_blob(
                    source_name, generation=generation, timeout=self._copy_timeout(deadline), retry=None,
                )
                if source is None:
                    raise NotFound('The source lab file version could not be found in storage.')
                if source.size != size_bytes or source.crc32c != crc32c:
                    raise Conflict('The source lab file in storage differs from the catalog version.')
            else:
                source = bucket.blob(source_name, generation=generation)

            destination = current_bucket.blob(destination_name)
            try:
                next_token, _, _ = destination.rewrite(
                    source, token=token, if_generation_match=0, if_source_generation_match=generation,
                    timeout=self._copy_timeout(deadline), retry=None,
                )
            except StoragePreconditionFailed as exc:
                destination = current_bucket.get_blob(destination_name, timeout=self._copy_timeout(deadline), retry=None)
                if destination is None:
                    raise Conflict('The selected lab file version changed while it was being copied.') from exc
                return self._verified_copy(destination, size_bytes, crc32c)
            if next_token is not None:
                return {'generation': None, 'token': next_token}
            return self._verified_copy(destination, size_bytes, crc32c)
        except StorageNotFound as exc:
            raise NotFound('The source lab file version could not be found in storage.') from exc
        except _PROVIDER_ERRORS as exc:
            if token is not None and getattr(exc, 'code', None) == 410:
                # GCS returns 410 after a rewrite token expires. The next step can
                # start fresh, provided the destination did not already complete.
                return {'generation': None, 'token': None}
            raise ServiceUnavailable('Lab file storage could not copy the selected version. Try again.') from exc

    def shared_catalog(self, source_project: str) -> dict | None:
        bucket_name = self._bucket_for(source_project, shared=True)
        try:
            blob = self.storage.bucket(bucket_name).get_blob('catalog.json', timeout=_REQUEST_TIMEOUT, retry=None)
            if blob is None:
                return None
            if blob.size is None or blob.size > _MANIFEST_LIMIT:
                raise ServiceUnavailable('The shared lab file catalog exceeds its 1 MiB limit.')
            raw = blob.download_as_bytes(
                raw_download=True, if_generation_match=int(self._stored_generation(blob)),
                timeout=_REQUEST_TIMEOUT, checksum='crc32c', retry=None,
            )
            catalog = json.loads(raw)
            if not isinstance(catalog, dict):
                raise ValueError('Expected a catalog object.')
            return catalog
        except (*_PROVIDER_ERRORS, ValueError, RecursionError) as exc:
            raise ServiceUnavailable('Lab file storage could not read the shared lab file catalog.') from exc

    def _site_bucket(self, *, timeout: float = _REQUEST_TIMEOUT) -> storage.Bucket:
        if self._local_bucket is not None:
            return self._local_bucket
        if not _GENERATION.fullmatch(self._project_number):
            raise ServiceUnavailable('The site project number is missing or invalid for Lab files.')
        try:
            bucket = self.storage.get_bucket(self._bucket_name, timeout=timeout, retry=None)
        except _PROVIDER_ERRORS as exc:
            raise ServiceUnavailable('Ask a site administrator to configure the Lab Files Bucket.') from exc
        policy = bucket.iam_configuration
        if (str(bucket.project_number) != self._project_number or not policy.uniform_bucket_level_access_enabled
                or policy.public_access_prevention != 'enforced'):
            raise ServiceUnavailable('Lab file storage does not match the site’s private bucket configuration.')
        self._local_bucket = bucket
        return bucket

    @staticmethod
    def _bucket_for(project: str, *, shared: bool = False) -> str:
        if not isinstance(project, str) or not _PROJECT_ID.fullmatch(project):
            raise ServiceUnavailable('The lab file storage project is not configured correctly.')
        return f'{project}-shared-lab-files' if shared else f'{project}-lab-files'

    @staticmethod
    def _object_name(file_id: str, version_id: str) -> str:
        if not all(isinstance(value, str) and _FILE_ID.fullmatch(value) for value in (file_id, version_id)):
            raise BadRequest('Invalid lab file or version identifier.')
        return f'files/{file_id}/versions/{version_id}'

    @staticmethod
    def _generation_number(generation: str) -> int:
        if not _GENERATION.fullmatch(str(generation)):
            raise BadRequest('Invalid lab file version generation.')
        return int(generation)

    @staticmethod
    def _stored_generation(blob: storage.Blob) -> str:
        if not _GENERATION.fullmatch(str(blob.generation)):
            raise ServiceUnavailable('Lab file storage did not return a version generation.')
        return str(blob.generation)

    @classmethod
    def _verified_copy(cls, blob: storage.Blob, size_bytes: int, crc32c: str) -> dict[str, str | None]:
        if blob.size != size_bytes or blob.crc32c != crc32c:
            raise Conflict('The copied lab file does not match the selected version.')
        return {'generation': cls._stored_generation(blob), 'token': None}

    @staticmethod
    def _copy_timeout(deadline: float) -> float:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ServiceUnavailable('Lab file storage timed out. Retry the copy.')
        return min(remaining, _COPY_CALL_TIMEOUT)

    @staticmethod
    def _upload_location(location: str, path: str) -> str:
        try:
            url = urlsplit(location)
            upload_ids = parse_qs(url.query).get('upload_id', [])
            if (url.scheme == 'https' and url.netloc == _STORAGE_HOST and url.path == path and not url.fragment
                    and len(upload_ids) == 1 and all(32 < ord(character) < 127 for character in location)):
                return location
        except ValueError:
            pass
        raise ServiceUnavailable('Lab file storage did not return a valid upload session. Try again.')

    @staticmethod
    def _validate_upload(size_bytes: int, crc32c: str) -> None:
        if type(size_bytes) is not int or size_bytes < 1:
            raise BadRequest('The lab file must contain at least one byte.')
        if not isinstance(crc32c, str) or len(crc32c) != 8:
            raise BadRequest('Provide a valid CRC32C checksum for the lab file.')
        try:
            checksum = base64.b64decode(crc32c, validate=True)
        except binascii.Error as exc:
            raise BadRequest('Provide a valid CRC32C checksum for the lab file.') from exc
        if len(checksum) != 4 or base64.b64encode(checksum).decode('ascii') != crc32c:
            raise BadRequest('Provide a valid CRC32C checksum for the lab file.')

    @staticmethod
    def _validate_origin(origin: str) -> None:
        if not isinstance(origin, str) or any(not 32 < ord(character) < 127 for character in origin):
            raise BadRequest('Invalid upload origin.')
        try:
            url = urlsplit(origin)
            port = url.port
        except ValueError as exc:
            raise BadRequest('Invalid upload origin.') from exc
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
                or port == 0 or origin != f'{url.scheme}://{url.netloc}' or '\\' in url.netloc):
            raise BadRequest('Invalid upload origin.')
