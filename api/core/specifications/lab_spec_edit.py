from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re

from common.constants.build_constants import BuildConstants
from common.constants.database import (
    DbCollections,
    DatabaseTypes,
    DATABASE_NAME
)
from common.constants.states import ImageStatus, SpecificationStates
from common.document_database.factory import DocumentDatabaseFactory
from common.exceptions import BadRequest, Conflict, Forbidden, NotFound, AgogeValidationError
from common.models.agoge import CatalogEditModel
from common.models.model_validators.model_validator import ModelValidator
from common.models.users import AgogeUser
from common.utilities.gcp.cloud_env import CloudEnv
from common.utilities.gcp.cloud_logger import Logger, LoggerNames
from common.utilities.gcp.compute.image_ownership import image_source

from utilities.infrastructure_as_code.object_validators.assessment import supports_http_assessment
from utilities.infrastructure_as_code.object_validators.summary import SummaryValidator

from .utilities.edit_manager import SpecEditManager
from .utilities.language_lookup import LanguageLookup
from .utilities.spec_import import inspect_spec, issue, may_edit, portable_spec, revision


_EDITABLE_SECTIONS = {
    'summary', 'unit_type', 'lab_type', 'student_image', 'managed_cloud_connection', 'ctf',
    'networks', 'servers', 'web_applications', 'assessment', 'lms_quiz',
}


@dataclass(frozen=True)
class AssessmentTarget:
    server: str
    image: str
    image_source: str
    image_name: str
    operating_system: str


class LabSpecsEdit:
    def __init__(
        self,
        env_dict: dict
    ) -> None:
        self.log_name = LoggerNames.API
        self.env = CloudEnv(log_name=self.log_name, env_dict=env_dict)
        self.env_dict = self.env.get_env()
        self.collection = DbCollections.SPECIFICATION_EDITS
        self.db = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            log_name=self.log_name
        )
        self.logger = Logger(self.log_name, class_name=self.__class__.__name__)

    def get(
        self,
        edit_id: str,
        requester: AgogeUser,
    ) -> CatalogEditModel:
        return CatalogEditModel(**self._draft(edit_id, requester))

    def list(self, requester: AgogeUser) -> list[CatalogEditModel]:
        specs = self.db.query(collection_name=self.collection) or []
        visible = [spec for spec in specs if self._can_manage_draft(spec, requester)]
        return ModelValidator(model=CatalogEditModel).load(visible, halt_on_error=False) if visible else []

    @staticmethod
    def _can_manage_draft(spec: dict, requester: AgogeUser) -> bool:
        owner_uid = spec.get('draft_owner_uid') or spec.get('catalog_owner_uid')
        return not owner_uid or requester.is_admin or requester.uid == owner_uid

    def _draft(self, edit_id: str, requester: AgogeUser) -> dict:
        spec = self.db.get(collection_name=self.collection, doc_id=edit_id)
        if not spec:
            raise NotFound(message="No specification found for given ID")
        if not self._can_manage_draft(spec, requester):
            raise Forbidden("Only the specification owner or an administrator can open this draft.")
        return spec

    def assessment_target(
        self, edit_id: str, requester: AgogeUser, server: str, image: str | None = None,
    ) -> AssessmentTarget:
        draft = self._draft(edit_id, requester)
        owner = draft.get('draft_owner_uid') or draft.get('catalog_owner_uid')
        if not requester.is_admin and owner != requester.uid:
            raise Forbidden('Reopen this lab as an owned draft before using assessment checks.')
        if draft.get('build_type') not in (BuildConstants.BuildType.UNIT, BuildConstants.BuildType.ESCAPE_ROOM):
            raise BadRequest('Choose a lab with a learner server for this assessment check.')

        configured = [
            entry for entry in draft.get('servers') or []
            if isinstance(entry, dict) and entry.get('name') == server
        ]
        if len(configured) > 1 or (configured and not supports_http_assessment(configured[0])):
            raise BadRequest('Choose a server assigned to the learner\'s Workout.')
        # Generation may use a selected image for an unsaved form row.
        # Callers that execute a check require the saved row by omitting image.
        selected_image = image if image is not None else configured[0].get('image') if configured else None
        if not isinstance(selected_image, str) or not re.fullmatch(r'[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', selected_image):
            raise BadRequest('Choose a registered server image for the selected lab server.')
        image_name = selected_image.removeprefix('image-')
        record = self.db.get(collection_name=DbCollections.IMAGE, doc_id=image_name)
        if not record and image_name != selected_image:
            record = self.db.get(collection_name=DbCollections.IMAGE, doc_id=selected_image)
        if not record or record.get('status') not in (ImageStatus.CHECKED_IN.value, '0'):
            raise BadRequest('Choose a checked-in server image for the selected lab server.')
        if str(record.get('os', '')).casefold() != 'linux':
            raise BadRequest('HTTP assessment checks currently require a Linux server.')
        if record.get('nested'):
            raise BadRequest('Choose a Linux server image without nested guests for an HTTP assessment check.')

        return AssessmentTarget(
            server=server, image=selected_image, image_source=image_source(record),
            image_name=image_name, operating_system='linux',
        )

    def create(
        self,
        requester: AgogeUser,
        lab_type: BuildConstants.LabType = BuildConstants.LabType.SOLO,
    ) -> dict:
        lab_spec = SpecEditManager(env_dict=self.env_dict)
        lab_spec.create_base_spec(requester, lab_type)
        edit_id = lab_spec.edit_id

        self.logger.info(f'creating blank lab specification {edit_id} for user {requester.uid}',
                         user=requester.uid, edit_id=edit_id)
        return {'build_id': edit_id}

    def edit(
        self,
        edit_id: str,
        data: dict,
        requester: AgogeUser,
    ) -> dict:
        """
        Edits data stored in SpecificationEdit datastore
        Args:
            edit_id ():
            data ():
        Returns:
        """
        if data.get('form_type') == 'review':
            published_id = self.publish(edit_id, {}, requester)
            return self.db.get(collection_name=DbCollections.CATALOG, doc_id=published_id)
        self._draft(edit_id, requester)
        lab_spec = SpecEditManager(env_dict=self.env_dict)
        lab_spec.load(edit_id=edit_id, form=data)
        valid, msg = lab_spec.is_valid()
        if not valid:
            raise AgogeValidationError(message=msg)

        lab_spec.save()
        return lab_spec.spec

    def validate(self, edit_id: str, data: dict, requester: AgogeUser) -> dict:
        _, report, _ = self._validate_publication(edit_id, data, requester)
        return report

    def download(self, edit_id: str, data: dict, requester: AgogeUser) -> dict:
        spec = self._merge_draft(self._draft(edit_id, requester), data)
        summary = spec.get('summary')
        name = summary.get('name') if isinstance(summary, dict) else ''
        filename = re.sub(r'[^a-zA-Z0-9_.-]+', '-', name).strip('-.') if isinstance(name, str) else ''
        return {'spec': spec, 'filename': f'{filename or "agoge-lab"}-draft.json'}

    def publish(self, edit_id: str, data: dict, requester: AgogeUser) -> str:
        draft, report, manager = self._validate_publication(edit_id, data, requester)
        if manager is None:
            problems = [*report['errors'], *report['missing_resources']]
            raise AgogeValidationError('\n'.join(
                f'{item["path"]}: {item["message"]}' if item['path'] else item['message']
                for item in problems
            ))

        catalog = self.db.db.collection(DbCollections.CATALOG.value)
        draft_ref = self.db.db.collection(self.collection.value).document(edit_id)
        parent_id = draft.get('parent_id') if draft.get('status') == SpecificationStates.EDIT else None
        discriminator = draft['discriminator']
        spec_id = parent_id or SpecEditManager._get_id_from_name(manager.spec['summary']['name'], discriminator)
        catalog_ref = catalog.document(spec_id)

        def commit(transaction):
            current = draft_ref.get(transaction=transaction)
            if not current.exists:
                raise NotFound('This specification draft has been closed.')
            current_draft = current.to_dict()
            if revision(current_draft) != revision(draft):
                raise Conflict('The draft was changed in another window. Reopen it before saving.')
            target = catalog_ref.get(transaction=transaction)
            if parent_id:
                if not target.exists:
                    raise NotFound('This catalog lab no longer exists.')
                published = target.to_dict()
                self._require_publish_revision(draft, published, requester)
                identity = published
            else:
                if target.exists:
                    raise Conflict('A catalog lab already uses this draft ID. Create a new draft before saving.')
                identity = draft
            result = portable_spec(manager.spec)
            result['id'] = spec_id
            result['discriminator'] = discriminator
            result['instructor_id'] = identity.get('instructor_id') or [requester.email]
            result['creation_timestamp'] = identity.get('creation_timestamp') or manager.spec['creation_timestamp']
            if owner := identity.get('catalog_owner_uid') or draft.get('catalog_owner_uid'):
                result['catalog_owner_uid'] = owner
            transaction.set(catalog_ref, result)
            transaction.delete(draft_ref)
            return spec_id

        return self.db.transaction(commit)

    def _validate_publication(self, edit_id: str, data: dict, requester: AgogeUser):
        draft = self._draft(edit_id, requester)
        previous = None
        if draft.get('status') == SpecificationStates.EDIT and (parent_id := draft.get('parent_id')):
            previous = self.db.get(collection_name=DbCollections.CATALOG, doc_id=parent_id)
            if not previous:
                raise NotFound('This catalog lab no longer exists.')
            self._require_publish_revision(draft, previous, requester)

        spec = self._merge_draft(draft, data)
        options_errors = self._apply_server_options(spec, draft)
        summary = spec.get('summary')
        if isinstance(summary, dict):
            if isinstance(summary.get('name'), str) and not SummaryValidator._validate_name(summary['name']):
                options_errors.append(issue('summary.name', 'Use a name of up to 100 characters that starts and ends with a letter or number.'))
            author = summary.get('author')
            if author and isinstance(author, str) and not SummaryValidator._validate_author(author):
                options_errors.append(issue('summary.author', 'Use up to 50 letters, numbers, and spaces for the author.'))
        report, manager = inspect_spec(spec, self.env_dict, requester, previous=previous, verify_machines=True)
        if options_errors:
            report['errors'] = [*options_errors, *report['errors']]
            report['valid'] = False
            manager = None
        return draft, report, manager

    @staticmethod
    def _merge_draft(draft: dict, data: dict) -> dict:
        spec = portable_spec(draft)
        for field, value in data.items():
            if field not in _EDITABLE_SECTIONS:
                raise BadRequest(f'Unsupported editor field: {field}')
            if field in {'lab_type', 'managed_cloud_connection'}:
                default = False if field == 'managed_cloud_connection' else None
                if value is not None and value != draft.get(field, default):
                    raise BadRequest('The lab type is assigned when the draft is created.')
                continue
            if field == 'summary' and isinstance(value, dict) and isinstance(spec.get('summary'), dict):
                spec['summary'].update(deepcopy(value))
            else:
                spec[field] = deepcopy(value)

        summary = spec.get('summary')
        if isinstance(summary, dict) and isinstance(summary.get('tags'), list):
            tags = summary['tags']
            if tags and all(isinstance(tag, str) for tag in tags):
                try:
                    summary['tags'] = BuildConstants.TeachingConcepts.map(tags)
                except KeyError:
                    raise BadRequest('Select a teaching concept from the existing list.') from None
        for key in ('assessment', 'lms_quiz', 'lms_integration'):
            section = spec.get(key)
            script = section.get('assessment_script') if isinstance(section, dict) else None
            if isinstance(script, dict) and isinstance(script.get('script'), str) and not script.get('script_language'):
                try:
                    script['script_language'] = LanguageLookup.get_language(script['script']).lower()
                except ValueError:
                    # Report the invalid/missing language during validation.
                    pass
        if isinstance(spec.get('web_applications'), list):
            for app in spec['web_applications']:
                if not isinstance(app, dict) or 'url' in app:
                    continue
                directory, host = app.get('starting_directory'), app.get('host_name')
                if isinstance(directory, str) and isinstance(host, str) and host.strip():
                    app['starting_directory'] = f'/{directory.lstrip("/")}'
                    app['url'] = host + app['starting_directory']
        if isinstance(spec.get('servers'), list):
            for server in spec['servers']:
                if not isinstance(server, dict):
                    continue
                deny = server.get('deny_outbound')
                tags = server.get('tags') or []
                if isinstance(deny, bool) and isinstance(tags, list):
                    server.pop('deny_outbound')
                    server['tags'] = [tag for tag in tags if tag != 'deny-outbound']
                    if deny:
                        server['tags'].append('deny-outbound')
                if isinstance(server.get('nics'), list):
                    for nic in server['nics']:
                        if isinstance(nic, dict) and isinstance(nic.get('ip_aliases'), str):
                            nic['ip_aliases'] = [alias.strip() for alias in nic['ip_aliases'].split(',') if alias.strip()]
        return portable_spec(spec)

    def _apply_server_options(self, spec: dict, draft: dict) -> list[dict]:
        """Apply the existing browser option rules without dropping authored fields."""
        errors = []
        if not isinstance(spec.get('servers'), list):
            return errors
        originals = [
            (server.get('name'), server.get('image'))
            for server in draft.get('servers') or [] if isinstance(server, dict)
        ]
        registered = {}
        for index, server in enumerate(spec['servers']):
            if not isinstance(server, dict):
                continue
            if 'deny_outbound' in server:
                errors.append(issue(f'servers.{index}.tags', 'Use a valid list of tags for this server.'))

            image_name = server.get('image')
            if (not isinstance(image_name, str) or '/' in image_name or
                    (server.get('name'), image_name) in originals):
                continue
            image_id = SpecEditManager._extract_image_id_from_name(image_name)
            if not image_id:
                errors.append(issue(f'servers.{index}.image', 'Choose a registered server image.'))
                continue
            if image_id not in registered:
                registered[image_id] = self.db.get(collection_name=DbCollections.IMAGE, doc_id=image_id)
            image = registered[image_id]
            if not image or image.get('status') not in (ImageStatus.CHECKED_IN.value, '0'):
                errors.append(issue(f'servers.{index}.image', 'Choose a checked-in server image.'))
                continue
            connections = image.get('human_interaction')
            if isinstance(connections, dict):
                connections = [connections]
            server['human_interaction'] = [
                {key: value for key, value in connection.items() if key != 'ssh_key'}
                for connection in (connections or []) if isinstance(connection, dict)
            ] + SpecEditManager._nested_guest_connections(server.get('human_interaction'))
            server['details'] = {
                'os': image.get('os'),
                'description': image.get('description', 'Agoge managed server'),
                'labels': image.get('labels', []),
            }
            if not server.get('machine_type') and image.get('machine_type'):
                server['machine_type'] = image['machine_type']
        return errors

    @staticmethod
    def _require_publish_revision(draft: dict, current: dict, requester: AgogeUser) -> None:
        snapshot_revision = draft.get('catalog_revision')
        if snapshot_revision is not None and revision(current) != snapshot_revision:
            raise Conflict('The catalog lab changed after you opened the editor. Reopen it before saving.')
        if not may_edit(current, requester):
            raise Forbidden('Only the lab owner, a listed instructor, or an administrator can save changes.')
        if snapshot_revision is None and current.get('status') != SpecificationStates.EDIT:
            raise Conflict('This older draft no longer owns the catalog edit. Reopen the lab before saving.')

    def process_action(
        self,
        spec_id: str,
        data: dict,
        requester: AgogeUser
    ) -> dict:
        spec_action = data.get('spec_action')
        if not spec_action:
            raise BadRequest(message="Missing or invalid specification action")

        lab_spec = SpecEditManager(env_dict=self.env_dict)
        if spec_action in [SpecificationStates.EDIT, SpecificationStates.COPY]:
            self.logger.info(
                f'processing action {SpecificationStates(spec_action).name} on specification with id {spec_id}',
                spec_id=spec_id,
                action=spec_action
            )
            spec_db = self.db.get(collection_name=DbCollections.CATALOG, doc_id=spec_id)

            if not spec_db:
                raise NotFound("No specification found for given ID")

            if spec_action == SpecificationStates.EDIT and not may_edit(spec_db, requester):
                raise Forbidden("Only the specification owner, a listed instructor, or an administrator can edit this lab.")

            lab_spec.create_spec_copy(spec_db, spec_action, requester=requester)
        else:
            raise BadRequest(message="Invalid or missing specification action")

        # Temporary object created; Redirect to edit pages
        edit_id = lab_spec.edit_id
        return {'build_id': edit_id}

    def delete_edit(
        self,
        edit_id: str,
        requester: AgogeUser,
    ) -> None:
        self._draft(edit_id, requester)
        draft_ref = self.db.db.collection(self.collection.value).document(edit_id)
        catalog = self.db.db.collection(DbCollections.CATALOG.value)

        def cancel(transaction):
            snapshot = draft_ref.get(transaction=transaction)
            if not snapshot.exists:
                raise NotFound('This specification draft has been closed.')
            draft = snapshot.to_dict()
            if not self._can_manage_draft(draft, requester):
                raise Forbidden('Only the specification owner or an administrator can close this draft.')
            if (
                draft.get('catalog_revision') is None
                and draft.get('status') == SpecificationStates.EDIT
                and (parent_id := draft.get('parent_id'))
            ):
                parent = catalog.document(parent_id)
                parent_snapshot = parent.get(transaction=transaction)
                if parent_snapshot.exists:
                    current = parent_snapshot.to_dict()
                    if current.get('status') == SpecificationStates.EDIT:
                        current.pop('status')
                        transaction.set(parent, current)
            transaction.delete(draft_ref)

        self.db.transaction(cancel)

    @staticmethod
    def _parse_boolean(value):
        return str(value).lower() in ['true', '1', 'on']
