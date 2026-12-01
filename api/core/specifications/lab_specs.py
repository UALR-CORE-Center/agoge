import json
import math
import re
from datetime import datetime, timezone
from fastapi import File, UploadFile
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from common.constants.buckets import Buckets
from common.constants.database import (
    DbCollections,
    DatabaseTypes,
    DATABASE_NAME
)
from common.document_database.factory import DocumentDatabaseFactory
from common.exceptions import BadRequest, Conflict, NotFound, AgogeValidationError, ContentTooLarge
from common.models.agoge import CatalogModel
from common.models.model_validators.model_validator import ModelValidator
from common.models.response import CatalogListItem
from common.utilities.gcp.bucket_manager import BucketManager
from common.utilities.gcp.cloud_env import CloudEnv
from common.utilities.gcp.cloud_logger import Logger, LoggerNames

from .utilities.language_lookup import LanguageLookup
from .utilities.file_manager import SpecFileManager
from .utilities.spec_import import (
    inspect_spec, may_edit, portable_spec, require_replacement, revision, starter_spec,
)


class LabSpecs:
    def __init__(
        self,
        env_dict: dict
    ) -> None:
        self.class_name = self.__class__.__name__
        self.log_name = LoggerNames.API
        self.logger = Logger(self.log_name, class_name=self.class_name)
        self.env = CloudEnv(log_name=self.log_name, env_dict=env_dict)
        self.env_dict = self.env.get_env()
        self.collection = DbCollections.CATALOG
        self.db = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            log_name=self.log_name
        )
        self.model_validator = ModelValidator(model=CatalogModel)

    def get(
        self,
        spec_id: str
    ) -> CatalogModel:
        if spec := self.db.get(collection_name=self.collection, doc_id=spec_id):
            return self.model_validator.load(data=spec, halt_on_error=False)
        raise NotFound(message="No specification found for given ID")

    def list(self, requester=None) -> list[CatalogListItem]:
        if specs := self.db.query(collection_name=self.collection):
            if requester is not None:
                permitted = []
                for spec in specs:
                    editable = may_edit(spec, requester)
                    permitted.append({**spec, 'can_replace': editable, 'can_edit': editable})
                specs = permitted
            return ModelValidator(model=CatalogListItem).load(data=specs, halt_on_error=False)
        raise NotFound

    def download(self, spec_id: str, requester) -> dict:
        spec = self._catalog_record(spec_id)
        filename = re.sub(r'[^a-zA-Z0-9_.-]+', '-', spec_id).strip('-.') or 'agoge-lab'
        editable = may_edit(spec, requester)
        result = {
            'spec': portable_spec(spec),
            'filename': f'{filename}.json',
            'can_replace': editable,
        }
        if editable:
            result['replace_revision'] = revision(spec)
        return result

    @staticmethod
    def template() -> dict:
        return {'spec': starter_spec(), 'filename': 'agoge-lab-template.json'}

    async def validate_file(self, file: UploadFile, form_data: FormData, requester) -> dict:
        file_contents = await self.read_uploaded_json(file)
        return await run_in_threadpool(self._preflight_upload, file_contents, form_data, requester)

    def _preflight_upload(self, file_contents: dict, form_data: FormData, requester) -> dict:
        previous = self._replacement_candidate(form_data, requester)
        report, _ = inspect_spec(
            file_contents, self.env_dict, requester,
            remove_missing=self._parse_boolean(form_data.get('remove_missing', False)),
            previous=previous,
        )
        return report

    async def upload_file(
        self,
        file: UploadFile,
        form_data: FormData,
        requester,
    ) -> str:
        file_contents = await self.read_uploaded_json(file)
        return await run_in_threadpool(self._save_uploaded, file_contents, form_data, requester)

    def _save_uploaded(self, file_contents: dict, form_data: FormData, requester) -> str:
        sync_servers = self._parse_boolean(form_data.get('sync_servers', False))
        image_servers = self._parse_boolean(form_data.get('image_servers', False))
        previous = self._replacement_candidate(form_data, requester)
        if sync_servers or image_servers:
            # Historical integrations explicitly use these first to import images.
            if previous is not None:
                raise BadRequest('Replace a catalog file separately from importing server images.')
            lab_spec = SpecFileManager(env_dict=self.env_dict)
            lab_spec.load(portable_spec(file_contents))
            lab_spec.spec['id'] = 'validation'
            lab_spec.spec['instructor_id'] = [requester.email]
            CatalogModel.model_validate({**lab_spec.spec, 'discriminator': 'validation'})
            valid, message = lab_spec.is_valid()
            if not valid:
                raise AgogeValidationError(message)
            spec_id = self._save_new(lab_spec.spec, requester)
            lab_spec.spec['id'] = spec_id
            lab_spec.sync_computer_images(create=image_servers)
            return spec_id

        report, lab_spec = inspect_spec(file_contents, self.env_dict, requester, previous=previous)
        if lab_spec is None:
            issues = [*report['errors'], *report['missing_resources']]
            raise AgogeValidationError('\n'.join(
                f'{item["path"]}: {item["message"]}' if item['path'] else item['message']
                for item in issues
            ))
        if previous is None:
            return self._save_new(lab_spec.spec, requester)
        submitted_revision = form_data.get('replace_revision')
        if submitted_revision != report['replace_revision']:
            raise Conflict('This lab changed since it was validated. Validate the file again before replacing it.')
        return self._replace(
            str(form_data['replace_spec_id']), lab_spec.spec, submitted_revision, requester,
        )

    def _catalog_record(self, spec_id: str) -> dict:
        if not spec_id or '/' in spec_id or spec_id in ('.', '..') or len(spec_id.encode()) > 1500:
            raise BadRequest('Invalid catalog lab ID.')
        if spec := self.db.get(collection_name=self.collection, doc_id=spec_id):
            return spec
        raise NotFound('No catalog lab found for that ID.')

    def _replacement_candidate(self, form_data: FormData, requester) -> dict | None:
        spec_id = form_data.get('replace_spec_id')
        if spec_id is None or spec_id == '':
            return None
        if not isinstance(spec_id, str):
            raise BadRequest('Invalid catalog lab ID.')
        record = self._catalog_record(spec_id)
        require_replacement(record, requester)
        return record

    def _save_new(self, spec: dict, requester) -> str:
        name = spec['summary']['name']
        data = {
            **portable_spec(spec),
            'instructor_id': [requester.email],
            'catalog_owner_uid': requester.uid,
            'creation_timestamp': datetime.now(timezone.utc).timestamp(),
        }
        collection = self.db.db.collection(self.collection.value)
        for _ in range(8):
            discriminator = SpecFileManager.generate_discriminator()
            spec_id = SpecFileManager._get_id_from_name(name, discriminator)
            document = collection.document(spec_id)

            def create(transaction):
                if document.get(transaction=transaction).exists:
                    return False
                transaction.set(document, {**data, 'id': spec_id, 'discriminator': discriminator})
                return True

            if self.db.transaction(create):
                return spec_id
        raise Conflict('Agoge could not allocate a new catalog ID. Try uploading again.')

    def _replace(self, spec_id: str, spec: dict, validated_revision: str, requester) -> str:
        document = self.db.db.collection(self.collection.value).document(spec_id)

        def replace(transaction):
            snapshot = document.get(transaction=transaction)
            if not snapshot.exists:
                raise NotFound('This catalog lab no longer exists.')
            current = snapshot.to_dict()
            require_replacement(current, requester)
            if revision(current) != validated_revision:
                raise Conflict('This lab changed since it was validated. Validate the file again before replacing it.')
            data = portable_spec(spec)
            data['id'] = spec_id
            for key in ('creation_timestamp', 'discriminator', 'instructor_id', 'catalog_owner_uid'):
                if key in current:
                    data[key] = current[key]
            transaction.set(document, data)
            return spec_id

        return self.db.transaction(replace)

    def delete(
        self,
        spec_id: str,
    ) -> None:
        if self.db.get(collection_name=self.collection, doc_id=spec_id):
            self.db.delete(collection_name=self.collection, doc_id=spec_id)
            return
        raise NotFound(message="Could not find specification with given ID")

    def list_startup_scripts(self):
        bucket_mgr = BucketManager(log_name=self.log_name, env_dict=self.env_dict)
        scripts = bucket_mgr.get_scripts()
        return scripts

    async def upload_script(
        self,
        file: File,
        form_data: FormData
    ) -> None:
        filename = form_data.get('filename') or file.filename
        if not filename:
            raise BadRequest(message='No selected file')

        # Validates filename and extension
        LanguageLookup.validate(filename)

        bucket_mgr = BucketManager(log_name=self.log_name, env_dict=self.env_dict)
        try:
            contents = await file.read()
            bucket_mgr.put(
                bucket=Buckets.Folders.STARTUP_SCRIPTS.value,
                name=filename,
                file_content=contents,
                from_file=False
            )
        except Exception as e:
            raise BadRequest(message=f'Error processing file: {str(e)}')

        return Buckets.Folders.STARTUP_SCRIPTS.value + filename

    async def read_uploaded_json(
        self,
        file: UploadFile = File(...),
        max_size_mb: int = 5
    ) -> dict:
        """
        - Streams the upload in chunks.
        - Rejects files over `max_size_mb`.
        - Ensures the file is valid JSON.
        Returns a Python dict if successful.
        """
        if not file.filename:
            raise BadRequest(message="No selected file")

        if not file.filename.lower().endswith('.json'):
            raise BadRequest(message="Only JSON files are allowed.")

        # Stream in chunks and track size
        max_file_size = max_size_mb * 1024 * 1024
        chunk_size = 1024 * 1024  # 1 MB
        file_contents = bytearray()
        total_size = 0

        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                # end of file
                break

            total_size += len(chunk)
            if total_size > max_file_size:
                raise ContentTooLarge(message=f"File too large (max {max_size_mb} MB).")
            file_contents.extend(chunk)

        def finite_number(value):
            result = float(value)
            if not math.isfinite(result):
                raise ValueError('Non-finite number')
            return result

        try:
            data = json.loads(file_contents, parse_float=finite_number, parse_constant=finite_number)
        except (ValueError, RecursionError):
            raise BadRequest(message="Invalid JSON format.") from None
        if not isinstance(data, dict):
            raise BadRequest(message="The JSON file must contain one lab specification object.")
        return data

    @staticmethod
    def _parse_boolean(value):
        return str(value).lower() in ['true', '1', 'on']
