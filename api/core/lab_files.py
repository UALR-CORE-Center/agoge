"""Shared lab file metadata, checkout leases and immutable versions."""

import logging
import re
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from google.api_core.exceptions import NotFound as FirestoreNotFound, PermissionDenied as FirestorePermissionDenied

from common.constants.database import (
    LAB_FILES_DATABASE_NAME,
    LAB_FILES_SETTINGS_COLLECTION,
    LAB_FILES_STORAGE_DOCUMENT,
    DatabaseTypes,
    DbCollections,
)
from common.document_database.factory import DocumentDatabaseFactory
from common.exceptions import BadRequest, Conflict, Forbidden, NotFound, NotReady, ServiceUnavailable
from common.models.users import AgogeUser
from common.utilities.gcp.cloud_logger import LoggerNames

from .lab_file_storage import LabFileStorage


CHECKOUT_DURATION = timedelta(hours=24)
COPY_STEP_LEASE = timedelta(seconds=40)
MAX_FILE_SIZE = 5 * 1024**4
FILE_KINDS = {'raspberry_pi_image', 'configuration', 'other'}
FILE_FIELDS = ('name', 'description', 'kind', 'board_model', 'architecture')
UPLOAD_FIELDS = ('filename', 'size', 'crc32c', 'change_note')
VERSION_FIELDS = ('id', 'number', 'filename', 'size', 'crc32c', 'change_note', 'created_at')
ID_PATTERN = re.compile(r'[a-f0-9]{32}')
GENERATION_PATTERN = re.compile(r'[1-9][0-9]{0,19}')
FILENAME_CONTROL_PATTERN = re.compile(r'[\x00-\x1f\x7f]')
LOGGER = logging.getLogger(__name__)
SHARED_LIBRARY_SETUP_MESSAGE = (
    'Ask an Agoge administrator to check the connection under Project settings → Shared Lab files.'
)
_REGISTRATION_TIMEOUT = 6


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise BadRequest('Invalid lab file or version ID.')
    return value


def _text(value: str, label: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise BadRequest(f'{label} must be text.')
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise BadRequest(f'{label} must be {"between 1 and" if required else "at most"} {limit} characters.')
    return value


def _file_fields(values: dict) -> dict:
    kind = values.get('kind')
    if not isinstance(kind, str) or kind not in FILE_KINDS:
        raise BadRequest('Choose a supported lab file type.')
    board_model = _text(values.get('board_model', ''), 'Board model', 80)
    architecture = _text(values.get('architecture', ''), 'Architecture', 80)
    if kind == 'raspberry_pi_image' and not (board_model and architecture):
        raise BadRequest('Enter the board model and architecture for a Raspberry Pi image.')
    return {
        'name': _text(values.get('name'), 'Name', 100, required=True),
        'description': _text(values.get('description', ''), 'Description', 1000),
        'kind': kind,
        'board_model': board_model,
        'architecture': architecture,
    }


def _upload_fields(values: dict) -> dict:
    filename = _text(values.get('filename'), 'File name', 255, required=True)
    if '/' in filename or '\\' in filename or filename in ('.', '..') or FILENAME_CONTROL_PATTERN.search(filename):
        raise BadRequest('Use a file name without path separators or control characters.')
    size = values.get('size')
    if type(size) is not int or not 0 < size <= MAX_FILE_SIZE:
        raise BadRequest('File size must be between 1 byte and 5 TiB.')
    crc32c = values.get('crc32c')
    try:
        checksum = b64decode(crc32c, validate=True)
        if len(checksum) != 4 or b64encode(checksum).decode('ascii') != crc32c:
            raise ValueError
    except (Base64Error, TypeError, ValueError):
        raise BadRequest('A valid base64 CRC32C checksum is required.') from None
    return {
        'filename': filename,
        'size': size,
        'crc32c': crc32c,
        'change_note': _text(values.get('change_note', ''), 'Change note', 500),
    }


def _new_checkout(user: AgogeUser, now: datetime) -> dict:
    return {
        'id': uuid4().hex,
        'owner_uid': user.uid,
        'owner_name': user.name or user.email,
        'expires_at': now + CHECKOUT_DURATION,
    }


def _active_checkout(file: dict, now: datetime) -> dict | None:
    checkout = file.get('checkout')
    if checkout and checkout['expires_at'] > now:
        return checkout
    return None


def _version_view(version: dict) -> dict:
    return {field: version[field] for field in VERSION_FIELDS}


class LabFiles:
    def __init__(self, env_dict: dict, db=None, storage=None, clock=None):
        self.project = env_dict['project']
        self.parent_project = env_dict.get('parent_project') or self.project
        try:
            self.db = db if db is not None else DocumentDatabaseFactory.create_db_object(
                db_type=DatabaseTypes.firestore,
                project_id=self.parent_project,
                database_name=LAB_FILES_DATABASE_NAME,
                log_name=LoggerNames.API,
            )
        except (FirestoreNotFound, FirestorePermissionDenied, RuntimeError) as error:
            raise ServiceUnavailable(SHARED_LIBRARY_SETUP_MESSAGE) from error
        if self.db.db is None:
            raise ServiceUnavailable(SHARED_LIBRARY_SETUP_MESSAGE)
        self.files = self.db.db.collection(DbCollections.LAB_FILES.value)
        self.copies = self.db.db.collection(DbCollections.LAB_FILE_COPIES.value)
        self.storage = storage if storage is not None else LabFileStorage(
            self.parent_project, project_number=self._storage_project_number(),
        )
        self.now = clock if clock is not None else _now

    def _storage_project_number(self) -> str:
        doc = self.db.db.collection(LAB_FILES_SETTINGS_COLLECTION).document(LAB_FILES_STORAGE_DOCUMENT)
        try:
            configuration = doc.get(timeout=_REGISTRATION_TIMEOUT, retry=None).to_dict() or {}
        except (FirestoreNotFound, FirestorePermissionDenied) as error:
            raise ServiceUnavailable(SHARED_LIBRARY_SETUP_MESSAGE) from error
        project_number = str(configuration.get('project_number'))
        if not GENERATION_PATTERN.fullmatch(project_number):
            raise ServiceUnavailable(SHARED_LIBRARY_SETUP_MESSAGE)
        return project_number

    def _file_view(self, file: dict, user: AgogeUser, now: datetime, *, source: str = 'site') -> dict:
        owner_project = file.get('owner_project')
        can_edit = source == 'site' and owner_project == self.project
        checkout = _active_checkout(file, now) if can_edit else None
        version = file.get('current_version')
        item = {
            'id': file['id'],
            **{field: file[field] for field in FILE_FIELDS},
            'source': source,
            'owner_project': owner_project,
            'can_edit': can_edit,
            'checkout': {
                'by': checkout['owner_name'],
                'expires_at': checkout['expires_at'].isoformat(),
                'mine': checkout['owner_uid'] == user.uid,
            } if checkout else None,
            'current_version': _version_view(version) if version else None,
        }
        pending = file.get('pending_upload')
        if checkout and checkout['owner_uid'] == user.uid and pending and pending['checkout_id'] == checkout['id']:
            item['pending_upload'] = {'id': pending['id'], 'filename': pending['filename']}
        return item

    def _visible(self, file: dict, user: AgogeUser) -> bool:
        return bool(file.get('current_version') or (
            file.get('owner_project') == self.project and (file['creator_uid'] == user.uid or user.is_admin)
        ))

    def list_files(self, user: AgogeUser) -> list[dict]:
        now = self.now()
        files = []
        for snapshot in self.files.stream():
            file = snapshot.to_dict()
            if self._visible(file, user):
                files.append(self._file_view(file, user, now))
        try:
            shared_files = self._shared_files()
        except ServiceUnavailable:
            LOGGER.warning('The shared lab file library could not be loaded.')
        else:
            files.extend(self._file_view(file, user, now, source='shared') for file in shared_files.values())
        return sorted(files, key=lambda item: (item['source'] != 'site', item['name'].casefold(), item['id']))

    def create(self, user: AgogeUser, values: dict) -> dict:
        file_id = uuid4().hex
        now = self.now()
        file = {
            'id': file_id,
            **_file_fields(values),
            'owner_project': self.project,
            'creator_uid': user.uid,
            'checkout': _new_checkout(user, now),
            'pending_upload': None,
            'current_version': None,
            'last_version_number': 0,
        }
        self.files.document(file_id).create(file)
        return self._file_view(file, user, now)

    def checkout(self, file_id: str, user: AgogeUser) -> dict:
        ref = self._file_ref(file_id)

        def claim(transaction):
            now = self.now()
            file = self._read_file(ref, user, transaction, for_edit=True)
            checkout = _active_checkout(file, now)
            if checkout:
                if checkout['owner_uid'] != user.uid:
                    raise Conflict('Another instructor has this lab file checked out.')
                checkout = {**checkout, 'expires_at': now + CHECKOUT_DURATION}
                updates = {'checkout': checkout}
            else:
                updates = {'checkout': _new_checkout(user, now), 'pending_upload': None}
            transaction.update(ref, updates)
            return self._file_view({**file, **updates}, user, now)

        return self.db.transaction(claim)

    def cancel(self, file_id: str, user: AgogeUser) -> dict:
        ref = self._file_ref(file_id)

        def release(transaction):
            now = self.now()
            file = self._read_file(ref, user, transaction, for_edit=True)
            checkout = _active_checkout(file, now)
            if checkout and checkout['owner_uid'] != user.uid:
                raise Conflict('Only the instructor who checked out the lab file can cancel the checkout.')
            updates = {'checkout': None, 'pending_upload': None}
            transaction.update(ref, updates)
            return self._file_view({**file, **updates}, user, now)

        return self.db.transaction(release)

    def begin_upload(self, file_id: str, user: AgogeUser, values: dict, origin: str | None = None) -> dict:
        ref = self._file_ref(file_id)
        upload_id = uuid4().hex
        fields = _upload_fields(values)

        def reserve(transaction):
            now = self.now()
            file = self._read_file(ref, user, transaction, for_edit=True)
            checkout = self._require_checkout(file, user, now)
            transaction.update(ref, {
                'checkout': {**checkout, 'expires_at': now + CHECKOUT_DURATION},
                'pending_upload': {**fields, 'id': upload_id, 'checkout_id': checkout['id']},
            })

        self.db.transaction(reserve)
        upload_url = self.storage.begin_upload(
            file_id,
            upload_id,
            origin=origin,
            size_bytes=fields['size'],
            content_type='application/octet-stream',
            crc32c=fields['crc32c'],
        )
        return {'upload_id': upload_id, 'upload_url': upload_url}

    def finish_upload(self, file_id: str, upload_id: str, user: AgogeUser) -> dict:
        ref = self._file_ref(file_id)
        version_ref = self._version_ref(ref, upload_id)

        # Read the file and version together so a repeated request can recognize
        # a completed check-in even if its upload reservation has been cleared.
        def upload_state(transaction):
            file = self._read_file(ref, user, transaction, for_edit=True)
            if self._published_upload(version_ref, user, transaction):
                return self._file_view(file, user, self.now()), None
            return None, self._require_upload(file, upload_id, user, self.now())

        result, upload = self.db.transaction(upload_state)
        if result is not None:
            return result
        generation = self.storage.verify_upload(
            file_id,
            upload_id,
            size_bytes=upload['size'],
            crc32c=upload['crc32c'],
        )

        def publish(transaction):
            now = self.now()
            file = self._read_file(ref, user, transaction, for_edit=True)
            if self._published_upload(version_ref, user, transaction):
                return self._file_view(file, user, now)
            upload = self._require_upload(file, upload_id, user, now)
            version = {
                **{field: upload[field] for field in UPLOAD_FIELDS},
                'id': upload_id,
                'number': file['last_version_number'] + 1,
                'created_at': now.isoformat(),
                'generation': generation,
                'publisher_uid': user.uid,
            }
            updates = {
                'checkout': None,
                'pending_upload': None,
                'current_version': _version_view(version),
                'last_version_number': version['number'],
            }
            transaction.create(version_ref, version)
            transaction.update(ref, updates)
            return self._file_view({**file, **updates}, user, now)

        return self.db.transaction(publish)

    def versions(self, file_id: str, user: AgogeUser, source: str = 'site') -> list[dict]:
        if self._is_curated(source):
            versions = self._shared_file(file_id)['versions'].values()
        else:
            ref = self._file_ref(file_id)
            self._read_file(ref, user)
            versions = [snapshot.to_dict() for snapshot in ref.collection('versions').stream()]
        return [_version_view(version) for version in sorted(
            versions, key=lambda version: version['number'], reverse=True,
        )]

    def download(self, file_id: str, version_id: str, user: AgogeUser, source: str = 'site') -> dict:
        if self._is_curated(source):
            file = self._shared_file(file_id)
            version = file['versions'].get(_identifier(version_id))
        else:
            ref = self._file_ref(file_id)
            self._read_file(ref, user)
            version = self._version_ref(ref, version_id).get().to_dict()
        if not version:
            raise NotFound('Lab file version was not found.')
        return {'url': self.storage.download(
            file_id,
            version_id,
            generation=version['generation'],
            filename=version['filename'],
        )}

    def restore(self, file_id: str, version_id: str, user: AgogeUser) -> dict:
        ref = self._file_ref(file_id)
        version_ref = self._version_ref(ref, version_id)

        def restore_version(transaction):
            now = self.now()
            file = self._read_file(ref, user, transaction, for_edit=True)
            if _active_checkout(file, now):
                raise Conflict('Check in or cancel the active checkout before restoring a version.')
            version = version_ref.get(transaction=transaction).to_dict()
            if not version:
                raise NotFound('Lab file version was not found.')
            updates = {
                'current_version': _version_view(version),
                'checkout': None,
                'pending_upload': None,
            }
            transaction.update(ref, updates)
            return self._file_view({**file, **updates}, user, now)

        return self.db.transaction(restore_version)

    def copy(self, file_id: str, name: str, user: AgogeUser, request_id: str, source: str = 'shared') -> dict:
        _identifier(file_id)
        _identifier(request_id)
        curated = self._is_curated(source)
        name = _text(name, 'Name', 100, required=True)
        operation_id = sha256(f'{self.project}:{user.uid}:{request_id}'.encode()).hexdigest()
        ref = self.copies.document(operation_id)
        initial = None
        if not ref.get().exists:
            if curated:
                file = self._shared_file(file_id)
                version = file['versions'][file['current_version']['id']]
            else:
                source_ref = self._file_ref(file_id)
                file = self._read_file(source_ref, user)
                if not file['current_version']:
                    raise Conflict('Publish this lab file before copying it.')
                version = self._version_ref(source_ref, file['current_version']['id']).get().to_dict()
                if not version:
                    raise NotFound('Lab file version was not found.')
            initial = {
                'owner_uid': user.uid,
                'owner_project': self.project,
                'source': source,
                'source_file_id': file_id,
                'source_version': version,
                'fields': _file_fields({**file, 'name': name}),
                'file_id': uuid4().hex,
                'version_id': uuid4().hex,
                'rewrite_token': None,
                'ready': False,
            }

        step_id = uuid4().hex

        def claim_step(transaction):
            existing = ref.get(transaction=transaction).to_dict()
            operation = existing or initial
            if operation is None:
                # An operation is only removed by administrative maintenance.
                raise Conflict('Start a new request to copy this lab file.')
            if (operation['owner_project'] != self.project or operation['owner_uid'] != user.uid
                    or operation['source_file_id'] != file_id or operation['source'] != source
                    or operation['fields']['name'] != name):
                raise Conflict('This copy request already belongs to a different source or name.')
            if operation['ready']:
                return None, self._copy_status(operation, user, transaction)
            now = self.now()
            if (lease := operation.get('step_lease')) and lease['expires_at'] > now:
                return None, {'status': 'copying'}
            lease = {'id': step_id, 'expires_at': now + COPY_STEP_LEASE}
            if existing:
                transaction.update(ref, {'step_lease': lease})
            else:
                transaction.create(ref, {**operation, 'step_lease': lease})
            return operation, None

        operation, status = self.db.transaction(claim_step)
        if status is not None:
            return status
        source_version = operation['source_version']
        try:
            progress = self.storage.advance_copy(
                file_id,
                source_version['id'],
                source_generation=source_version['generation'],
                file_id=operation['file_id'],
                version_id=operation['version_id'],
                token=operation['rewrite_token'],
                size_bytes=source_version['size'],
                crc32c=source_version['crc32c'],
            )
        except (BadRequest, Conflict, NotFound, NotReady, ServiceUnavailable):
            self._save_copy_step(ref, step_id, user)
            raise
        return self._save_copy_step(ref, step_id, user, progress)

    def _save_copy_step(self, ref, step_id: str, user: AgogeUser, progress: dict | None = None) -> dict:
        def save(transaction):
            operation = ref.get(transaction=transaction).to_dict()
            if operation is None:
                raise Conflict('Start a new request to copy this lab file.')
            lease = operation.get('step_lease')
            if operation['ready'] or not lease or lease['id'] != step_id:
                return self._copy_status(operation, user, transaction)
            updates = {'step_lease': None}
            if progress is None:
                transaction.update(ref, updates)
                return {'status': 'copying'}
            if not progress['generation']:
                transaction.update(ref, {**updates, 'rewrite_token': progress['token']})
                return {'status': 'copying'}
            item = self._publish_copy(operation, progress['generation'], user, transaction)
            transaction.update(ref, {**updates, 'rewrite_token': None, 'ready': True})
            return {'status': 'ready', 'item': item}

        return self.db.transaction(save)

    def _copy_status(self, operation: dict, user: AgogeUser, transaction) -> dict:
        if not operation['ready']:
            return {'status': 'copying'}
        file = self._read_file(self._file_ref(operation['file_id']), user, transaction)
        return {'status': 'ready', 'item': self._file_view(file, user, self.now())}

    def _publish_copy(self, operation: dict, generation: str, user: AgogeUser, transaction) -> dict:
        now = self.now()
        version = {
            **_version_view(operation['source_version']),
            'id': operation['version_id'],
            'number': 1,
            'created_at': now.isoformat(),
            'generation': generation,
            'publisher_uid': user.uid,
        }
        file = {
            'id': operation['file_id'],
            **operation['fields'],
            'owner_project': operation['owner_project'],
            'creator_uid': user.uid,
            'checkout': _new_checkout(user, now),
            'current_version': _version_view(version),
            'last_version_number': 1,
            'pending_upload': None,
        }
        ref = self._file_ref(operation['file_id'])
        transaction.create(ref, file)
        transaction.create(self._version_ref(ref, version['id']), version)
        return self._file_view(file, user, now)

    def _file_ref(self, file_id: str):
        return self.files.document(_identifier(file_id))

    @staticmethod
    def _version_ref(file_ref, version_id: str):
        return file_ref.collection('versions').document(_identifier(version_id))

    def _read_file(self, ref, user: AgogeUser, transaction=None, *, for_edit: bool = False) -> dict:
        file = ref.get(transaction=transaction).to_dict()
        if not file or not self._visible(file, user):
            raise NotFound('Lab file was not found.')
        if for_edit and file.get('owner_project') != self.project:
            raise Forbidden('Only the managing site can edit this lab file. You can create a copy for your site.')
        return file

    @staticmethod
    def _require_checkout(file: dict, user: AgogeUser, now: datetime) -> dict:
        checkout = _active_checkout(file, now)
        if not checkout or checkout['owner_uid'] != user.uid:
            raise Conflict('Check out this lab file before checking in a version.')
        return checkout

    def _require_upload(self, file: dict, upload_id: str, user: AgogeUser, now: datetime) -> dict:
        checkout = self._require_checkout(file, user, now)
        upload = file.get('pending_upload')
        if not upload or upload['id'] != upload_id or upload['checkout_id'] != checkout['id']:
            raise Conflict('This upload is no longer active. Start a new check-in.')
        return upload

    @staticmethod
    def _published_upload(version_ref, user: AgogeUser, transaction) -> bool:
        version = version_ref.get(transaction=transaction).to_dict()
        if not version:
            return False
        if version['publisher_uid'] != user.uid:
            raise Forbidden('Only the uploading instructor can finish this check-in.')
        return True

    @staticmethod
    def _is_curated(source: str) -> bool:
        if source not in ('site', 'shared'):
            raise BadRequest('Unknown lab file source.')
        return source == 'shared'

    def _shared_file(self, file_id: str) -> dict:
        _identifier(file_id)
        file = self._shared_files().get(file_id)
        if file is None:
            raise NotFound('Shared lab file was not found.')
        return file

    def _shared_files(self) -> dict[str, dict]:
        manifest = self.storage.shared_catalog()
        if manifest is None:
            return {}
        try:
            files = {}
            entries = manifest['files']
            if not isinstance(entries, list):
                raise ValueError
            for entry in entries:
                file_id = _identifier(entry['id'])
                if file_id in files or not isinstance(entry['versions'], list):
                    raise ValueError
                versions = {}
                numbers = set()
                for raw in entry['versions']:
                    version = self._shared_version(file_id, raw)
                    if version['id'] in versions or version['number'] in numbers:
                        raise ValueError
                    versions[version['id']] = version
                    numbers.add(version['number'])
                current = versions[_identifier(entry['current_version_id'])]
                files[file_id] = {
                    **_file_fields(entry),
                    'id': file_id,
                    'versions': versions,
                    'current_version': _version_view(current),
                }
            return files
        except (BadRequest, KeyError, OverflowError, TypeError, ValueError):
            raise ServiceUnavailable('The shared lab file catalog is invalid.') from None

    @staticmethod
    def _shared_version(file_id: str, raw: dict) -> dict:
        version_id = _identifier(raw['id'])
        number = raw['number']
        generation = raw['generation']
        created_at = datetime.fromisoformat(raw['created_at'])
        if (
            type(number) is not int or number < 1
            or not isinstance(generation, str) or not GENERATION_PATTERN.fullmatch(generation)
            or raw['object_name'] != f'files/{file_id}/versions/{version_id}'
            or created_at.tzinfo is None
        ):
            raise ValueError
        return {
            **_upload_fields(raw),
            'id': version_id,
            'number': number,
            'generation': generation,
            'created_at': created_at.astimezone(timezone.utc).isoformat(),
        }
