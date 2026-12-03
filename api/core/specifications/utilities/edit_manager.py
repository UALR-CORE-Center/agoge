import copy
import re
from typing import Type
from pydantic import BaseModel, HttpUrl, ValidationError
from datetime import datetime
from enum import Enum

from common.constants.build_constants import BuildConstants
from common.constants.database import DbCollections
from common.constants.states import SpecificationStates
from common.exceptions import AgogeValidationError
from common.models.agoge import CtfSpecModel, NetworkModel, FirewallRuleModel, RouteModel, ServerModel
from common.models.users import AgogeUser
from common.utilities.id_generator import IdGenerator

from utilities.infrastructure_as_code.object_validators import (
    AssessmentValidator,
    CtfValidator,
    FirewallRulesValidator,
    NestedServersValidator,
    NetworksValidator,
    RoutesValidator,
    ServersValidator,
    SummaryValidator,
    WebApplicationsValidator
)
from .language_lookup import LanguageLookup
from .lab_spec_base import LabSpecBase
from .spec_import import revision


class FormTypes(str, Enum):
    ASSESSMENT = 'assessment'
    CTF = 'ctf'
    NETWORKS = 'networks'
    REVIEW = 'review'
    SUMMARY = 'summary'
    SERVERS = 'servers'
    WEB_APPS = 'web_applications'
    FIREWALL_RULES = 'firewall_rules'


# TODO: This should be reworked to use Pydantic Models as much as possible

class SpecEditManager(LabSpecBase):
    """Handles temporary storing of specifications"""

    def __init__(self, env_dict: dict) -> None:
        super().__init__(env_dict=env_dict)
        self.class_name = self.__class__.__name__
        self.spec_form = None
        self.catalog = False
        self.form_type = None

    @property
    def edit_id(self) -> str:
        """Retrieve specification edit id.

        Returns (str): edit_id
        """
        return self.spec.get('edit_id') if self.spec else None

    @staticmethod
    def generate_edit_id() -> str:
        return IdGenerator.build_id()

    @staticmethod
    def _map_concepts(tags) -> list[dict]:
        if tags:
            concept_map = {concept.name: concept.value for concept in BuildConstants.TeachingConcepts}
            return [{'id': tag.lower(), 'name': concept_map[tag]} for tag in tags]
        return []

    @staticmethod
    def _generate_schema(objects, model: Type[BaseModel]):
        for obj in objects:
            model(**obj)
            yield obj

    @staticmethod
    def _get_form_type(form: dict) -> str:
        form_key = form.get('form_type')
        if form_key not in [form_type.value for form_type in FormTypes]:
            raise ValueError("Could not determine form type")

        return form_key

    @staticmethod
    def _extract_image_id_from_name(image: str) -> str:
        if isinstance(image, str):
            if image.startswith('image-'):
                return image.split('image-')[1]
            return image
        raise ValueError(f"SpecEditManager:_extract_image_id_from_name - Expected str got {type(image)}")

    @staticmethod
    def _default_author(requester: AgogeUser) -> str:
        invalid_name_chars = set('?;:._-')
        name = requester.name
        if '@' in name:
            name = name.split('@')[0]

        return ''.join(c for c in name if c not in invalid_name_chars)

    def load(
        self,
        edit_id: str = None,
        spec: dict = None,
        form=None
    ) -> None:
        self.spec = self.db.get(collection_name=DbCollections.SPECIFICATION_EDITS, doc_id=edit_id)
        if form:
            self.spec_form = self._form_to_dict(form)
        elif spec:
            self.spec = spec
        else:
            self.logger.error(f"Missing values for edit_id or spec. At least one required!")
            raise ValueError

    def is_valid(self) -> tuple[bool, str]:
        if not self.validated:
            try:
                self._validate_spec()
            except AgogeValidationError as e:
                print(e)
                return False, str(e)
            self.validated = True
        return True, "Spec is valid"

    def save(self) -> None:
        # Validate before any write so an invalid spec is never persisted to the edits or catalog collection
        if not self.is_valid()[0]:
            raise AgogeValidationError("Cannot save invalid spec")

        if self.catalog:
            edit_id = self.edit_id

            # Save to Catalog
            self.spec = self.clean()
            spec_id = self.spec.get('id')

            self.logger.info(f'publishing specification edit to id {spec_id}', spec_id=spec_id)
            self.db.update(
                collection_name=self.catalog_collection,
                doc_id=spec_id,
                data=self.spec
            )

            # Delete Edit
            self.db.delete(collection_name=self.edit_collection, doc_id=edit_id)
        else:
            self.logger.info(f'saving changes to specification edit with id {self.edit_id}', edit_id=self.edit_id)
            self.db.update(
                collection_name=self.edit_collection,
                doc_id=self.edit_id,
                data=self.spec
            )

    def delete(
        self,
        edit_id: str
    ) -> None:
        self.db.delete(collection_name=self.edit_collection, doc_id=edit_id)

    def clean(self) -> dict:
        """Prepares specification to be saved to project catalog.
        returns: Cleaned specification object to use in future builds
        """
        cleaned = {}
        summary = self.spec.get('summary', {})
        self.spec['unit_type'] = self.spec.get(
            'unit_type',
            summary.pop('unit_type', BuildConstants.UnitType.SOLO.value)
        )
        summary.pop('unit_type', None)
        ignore_keys = ['edit_id', 'draft_owner_uid', 'catalog_revision', 'promiscuous_mode', 'network_map', 'parent_id', 'status']
        for key, val in self.spec.items():
            if key not in ignore_keys:
                cleaned[key] = val
            elif key == 'id':
                # Make sure that the Catalog ID is updated to match possible name changes
                spec_id = self._get_id_from_name(
                    self.spec['summary']['name'],
                    self.spec['discriminator']
                )
                cleaned[key] = self.spec['id'] = spec_id
        return cleaned

    def create_spec_copy(
        self,
        spec_db: dict,
        action: SpecificationStates,
        requester: AgogeUser
    ) -> None:
        """Takes input Datastore specification record and creates a temporary copy
        to use for edits
        """
        # Create temporary copy to save future spec changes
        self.spec = copy.deepcopy(spec_db)
        self.spec['unit_type'] = self.spec.get(
            'unit_type',
            self.spec.get('summary', {}).pop(
                'unit_type', BuildConstants.UnitType.SOLO.value
            )
        )
        self.spec.get('summary', {}).pop('unit_type', None)
        self.spec['edit_id'] = self.generate_edit_id()
        self.spec['parent_id'] = spec_db['id']
        self.spec['draft_owner_uid'] = requester.uid
        self.spec['status'] = action
        if action == SpecificationStates.COPY:
            discriminator = self.generate_discriminator()
            self.spec['discriminator'] = discriminator
            self.spec['id'] = self._get_id_from_name(spec_db['summary']['name'], discriminator)
            self.spec['instructor_id'] = [requester.email]
            self.spec['catalog_owner_uid'] = requester.uid
            if requester.name:
                self.spec['summary']['author'] = self._default_author(requester)

        # Check this revision at publication so opening an editor never locks
        # the published lab or makes student build templates unavailable.
        if action == SpecificationStates.EDIT:
            self.spec['catalog_revision'] = revision(spec_db)
        self.db.update(collection_name=self.edit_collection, doc_id=self.spec['edit_id'], data=self.spec)

    def create_base_spec(
        self, requester: AgogeUser, lab_type: BuildConstants.LabType = BuildConstants.LabType.SOLO,
    ) -> None:
        if requester.name:
            author = self._default_author(requester)
        else:
            author = 'Agoge Author'
        build_type = (BuildConstants.BuildType.DIGITAL_TWIN if lab_type == BuildConstants.LabType.DIGITAL_TWIN
                      else BuildConstants.BuildType.UNIT)
        self.spec = {
            'build_type': build_type.value,
            'lab_type': lab_type.value,
            'discriminator': self.generate_discriminator(),
            'edit_id': self.generate_edit_id(),
            'id': 'temp-id',
            'instructor_id': [requester.email],
            'catalog_owner_uid': requester.uid,
            'status': SpecificationStates.EDIT,
            'unit_type': lab_type.unit_type,
            'summary': {
                "name": "New Agoge Lab",
                "description": "Agoge Lab Description",
                "author": author,
            },
            'version': '1',
        }
        if lab_type.has_cloud_connection:
            self.spec['managed_cloud_connection'] = True
        elif lab_type != BuildConstants.LabType.DIGITAL_TWIN:
            self.spec.update({
                'assessment': {},
                'firewall_rules': [],
                'networks': [copy.deepcopy(BuildConstants.Networks.WORKOUT_DEFAULT_NETWORK_CONFIG)],
                'servers': [],
            })
        self.db.update(collection_name=self.edit_collection, doc_id=self.spec['edit_id'], data=self.spec)

    def _validate_spec(self) -> None:
        if not (build_type := self.spec.get('build_type')):
            raise AgogeValidationError("Spec does not contain a build_type")

        # Set default placeholder values
        self.spec.setdefault('creation_timestamp', datetime.now().timestamp())
        self.spec.setdefault('unit_type', BuildConstants.UnitType.SOLO.value)
        valid_unit_types = {member.value for member in BuildConstants.UnitType}
        if self.spec['unit_type'] not in valid_unit_types:
            raise AgogeValidationError(f'Invalid unit_type: {self.spec["unit_type"]}')
        if build_type in [BuildConstants.BuildType.UNIT.value, BuildConstants.BuildType.ESCAPE_ROOM.value]:
            instructor_id = self.spec.get('instructor_id', ['instructor@example.com'])
            if not isinstance(instructor_id, list):
                instructor_id = [instructor_id]
            self.spec['instructor_id'] = instructor_id

            # Validate individual specification components
            if summary := self.spec.get('summary'):
                SummaryValidator(self.spec).load(summary)
            if networks := self.spec.get('networks'):
                list(self._generate_schema(networks, NetworkModel))
                network_validator = NetworksValidator(self.spec)
                self.spec.update(network_validator.load())
            if servers := self.spec.get('servers'):
                list(self._generate_schema(servers, ServerModel))
                server_validator = ServersValidator(self.spec).load()
                self.spec.update(server_validator)
                # Every field it checks (image, machine type, NIC 0 aliases, connections) comes from the
                # servers form itself, so unlike the WireGuard listener it can run on partial saves too
                NestedServersValidator(self.spec, image_loader=self._get_image_record).load()
            if routes := self.spec.get('routes'):
                list(self._generate_schema(routes, RouteModel))
                routes_validator = RoutesValidator(self.spec).load()
                self.spec.update(routes_validator)
            if 'firewall_rules' in self.spec or servers:
                if firewall_rules := self.spec.get('firewall_rules'):
                    list(self._generate_schema(firewall_rules, FirewallRuleModel))
                # Partial editor saves may define the gateway before its listener
                # rule. Enforce reachability when the review form publishes the
                # completed specification.
                firewall_validator = FirewallRulesValidator(
                    self.spec,
                    wireguard_port=self.env_dict.get('wireguard_port', 51820),
                    require_wireguard_listener=self.catalog,
                ).load()
                self.spec.update(firewall_validator)
            if self.spec.get('assessment'):
                assessment_validator = AssessmentValidator(self.spec).load()
                self.spec.update(assessment_validator)
            if self.spec.get('web_applications'):
                web_apps = WebApplicationsValidator(self.spec).load()
                self.spec.update(web_apps)

        # Outside the build_type branch so no spec carrying a ctf block skips the flag path checks
        if ctf := self.spec.get('ctf'):
            CtfSpecModel(**ctf)
            # A partial editor save (e.g. renaming a server) may leave flags pointing at the old
            # name; the CTF step is where that is fixed, so only its own save and publish enforce
            # the cross-references. Uploads and direct validation (no form) always do.
            if self.form_type in (None, FormTypes.CTF.value, FormTypes.REVIEW.value):
                CtfValidator(self.spec, image_loader=self._get_image_record).load()

    def _form_to_dict(
        self,
        form: dict
    ) -> dict:
        ignore = ['build_id', 'form_type', 'spec_type', 'unit_type']
        form_type = self._get_form_type(form)
        self.form_type = form_type
        if form_type:
            form_methods = {
                FormTypes.SUMMARY.value: self._parse_summary_form,
                FormTypes.ASSESSMENT.value: self._parse_assessment_form,
                FormTypes.CTF.value: self._parse_ctf_form,
                FormTypes.NETWORKS.value: self._parse_networks_form,
                FormTypes.SERVERS.value: self._parse_servers_form,
                FormTypes.FIREWALL_RULES.value: self._parse_firewall_rules_form,
                FormTypes.WEB_APPS.value: self._parse_web_applications_form,
            }
            parse_form = form_methods.get(form_type)
            if parse_form:
                parse_form(form=form, ignore=ignore)
                return self.spec
            elif form_type == 'review':
                self.catalog = True
                return self.spec
        raise AgogeValidationError(f'Missing or invalid form_type: {form_type}')

    def _parse_summary_form(
        self,
        form: dict,
        **kwargs
    ) -> None:
        if 'version' not in self.spec:
            self.spec['version'] = 1

        # spec.id is the key used in catalog kind once changes are submitted.
        # It does not imply immutability in the specifications_edit kind.
        self.spec['id'] = self._get_id_from_name(form.get('name'), self.spec['discriminator'])

        # If URLs are not explicitly set to None, validation will fail as "" is still
        # considered to be of type str
        teacher_instructions_url = form.get('teacher_instructions_url')
        if not str(teacher_instructions_url):
            teacher_instructions_url = None
        student_instructions_url = form.get('student_instructions_url')
        if not str(student_instructions_url):
            student_instructions_url = None

        self.spec['summary'].update({
            'name': form.get('name'),
            'author': form.get('author'),
            'teacher_instructions_url': teacher_instructions_url,
            'student_instructions_url': student_instructions_url,
            'description': form.get('description'),
            'tags': BuildConstants.TeachingConcepts.map(form.get('tags')),
        })

        unit_type = form.get('unit_type', self.spec.get('unit_type'))
        valid_unit_types = {member.value for member in BuildConstants.UnitType}
        if unit_type not in valid_unit_types:
            raise AgogeValidationError(f'Invalid unit_type: {unit_type}')
        self.spec['unit_type'] = unit_type
        # Earlier versions of the editor incorrectly nested this value in summary.
        self.spec['summary'].pop('unit_type', None)

        # The editor's "CTF" unit type is a solo lab carrying a ctf block. Choosing another
        # unit type drops the block; older clients omit ctf_enabled and leave it untouched.
        ctf_enabled = form.get('ctf_enabled')
        if ctf_enabled is not None:
            if self._parse_boolean_field(ctf_enabled):
                if unit_type != BuildConstants.UnitType.SOLO.value:
                    raise AgogeValidationError('A CTF lab must use the solo unit type')
            else:
                self.spec.pop('ctf', None)

    def _parse_ctf_form(
        self,
        form: dict,
        **kwargs
    ) -> None:
        ctf = form.get('ctf')
        if not ctf:
            self.spec.pop('ctf', None)
            return
        if self.spec.get('unit_type', BuildConstants.UnitType.SOLO.value) != BuildConstants.UnitType.SOLO.value:
            raise AgogeValidationError('A CTF lab must use the solo unit type')
        # Cross-references (servers, unlocks) are checked by CtfValidator in _validate_spec.
        try:
            self.spec['ctf'] = CtfSpecModel(**ctf).model_dump()
        except ValidationError as e:
            # The router maps ValueError (which ValidationError subclasses) to a bare 500.
            problems = '; '.join(
                f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in e.errors()
            )
            raise AgogeValidationError(f'Invalid CTF settings: {problems}') from e

    def _parse_assessment_form(
        self,
        form: dict,
        ignore: list
    ) -> None:
        if questions := form.get('questions'):
            if 'assessment' in self.spec:
                self.spec['assessment']['questions'] = questions
            else:
                self.spec['assessment'] = {'questions': questions}
        if 'checks' in form:
            if self.spec.get('assessment') is None:
                self.spec['assessment'] = {}
            self.spec['assessment']['checks'] = form['checks']
        if assessment_script := form.get('assessment_script'):
            script_name = assessment_script.get('script')
            if script_name:
                language = LanguageLookup.get_language(filename=script_name)
                self.spec['assessment']['assessment_script'] = {
                    'script': script_name,
                    'script_language': language.lower(),
                    'server': assessment_script.get('server'),
                    'operating_system': assessment_script.get('operating_system'),
                }

    def _parse_networks_form(
        self,
        form: dict,
        **kwargs
    ) -> None:
        submitted_networks = form.get('networks')
        if not submitted_networks:
            raise AgogeValidationError('Could not find valid network objects')

        networks = []
        for network in submitted_networks:
            subnet = network.get('subnets', [])
            serialized_network = {
                'name': network.get('name'),
                'reservations': network.get('reservations') or [],
                'subnets': []
            }

            if len(subnet) > 0:
                serialized_network['subnets'].append({
                    'name': 'default',
                    'ip_subnet': subnet[0].get('ip_subnet'),
                    'promiscuous_mode': self._parse_boolean_field(
                        subnet[0].get('promiscuous_mode')
                    )
                })

            networks.append(serialized_network)

        # As long as the generated format above is correct, we can safely replace
        # the stored values with the generated values
        self.spec['networks'] = networks

    def _parse_servers_form(
        self,
        form: dict,
        ignore: list
    ) -> None:
        submitted_servers = form.get('servers')
        if not submitted_servers:
            raise AgogeValidationError('Could not find valid server objects')

        servers = []
        images_db = self.db.query(collection_name=DbCollections.IMAGE)
        images = {image['name']: image for image in images_db}
        for server in submitted_servers:
            image_name = server.get('image')
            if isinstance(image_name, dict):
                image_name = image_name.get('value')
            image_id = self._extract_image_id_from_name(image_name)
            if not (image := images.get(image_id)):
                raise AgogeValidationError(f"Could not find image with given name {image_id}.")

            human_interaction = image.get('human_interaction')
            processed_human_interaction = []
            if human_interaction:
                if isinstance(human_interaction, list):
                    for conn in human_interaction:
                        if 'ssh_key' in conn:
                            del conn['ssh_key']
                        processed_human_interaction.append(conn)
                elif isinstance(human_interaction, dict):
                    if 'ssh_key' in human_interaction:
                        del human_interaction['ssh_key']
                    processed_human_interaction = [human_interaction]
            processed_human_interaction.extend(self._nested_guest_connections(server.get('human_interaction')))

            machine_type = server.get('machine_type')
            processed_machine_type = ""
            if machine_type is not None:
                processed_machine_type = machine_type
            else:
                processed_machine_type = image.get('machine_type', 'e1-standard1')

            processed_server = {
                'name': server.get('name'),
                'image': f"image-{image_id}",
                'hidden': bool(server.get('hidden', False)),
                'community_server': self._parse_boolean_field(
                    server.get('community_server', False)
                ),
                'wireguard_gateway': self._parse_boolean_field(
                    server.get('wireguard_gateway', False)
                ),
                'can_ip_forward': self._parse_boolean_field(server.get('can_ip_forward', False)),
                'machine_type': processed_machine_type,
                'details': {
                    "os": image.get('os'),
                    "description": image.get("description", "Agoge managed server"),
                    "labels": image.get('labels', [])
                },
                'human_interaction': processed_human_interaction,
                'tags': self._parse_tags(server.get('tags')),
                'nics': [],
            }
            if startup_script := server.get('startup_script'):
                processed_server['startup_script'] = startup_script
            elif legacy_startup_scripts := server.get('startup_scripts'):
                if isinstance(legacy_startup_scripts, list):
                    processed_server['startup_script'] = '\n'.join(legacy_startup_scripts)
                else:
                    processed_server['startup_script'] = legacy_startup_scripts
            if routes := server.get('routes'):
                processed_server['routes'] = routes
            for nic in server.get('nics', []):
                processed_nic = {
                    'subnet_name': 'default',
                    'internal_ip': nic.get('internal_ip'),
                    'external_nat': nic.get('external_nat', False),
                    'external_ip_name': nic.get('external_ip_name'),
                    'direct_connect': nic.get('direct_connect', False),
                    'network': nic.get('network'),
                }
                if (ip_aliases := nic.get('ip_aliases')) and ip_aliases != "":
                    if isinstance(ip_aliases, str):
                        cleaned_ip_aliases = re.sub(r"\s+", "", ip_aliases)
                        ip_aliases = cleaned_ip_aliases.split(',')
                    processed_nic['ip_aliases'] = ip_aliases
                processed_server['nics'].append(processed_nic)

            if server.get('deny_outbound'):
                if 'deny-outbound' not in processed_server['tags']:
                    processed_server['tags'].append('deny-outbound')
            servers.append(processed_server)
        self.spec['servers'] = servers

    @staticmethod
    def _nested_guest_connections(submitted) -> list:
        """The editor's "Add connections" output: connections to nested guests, which the image does not carry.

        The parent's own connections still come from the image, so only `nested_guest` ones are taken from the
        form; NestedServersValidator range-checks their alias_index.
        """
        if not isinstance(submitted, list):
            return []
        return [
            {key: value for key, value in connection.items() if key != 'ssh_key'}
            for connection in submitted
            if isinstance(connection, dict) and connection.get('nested_guest')
        ]

    def _parse_web_applications_form(
        self,
        form: dict,
        ignore: list,
    ) -> None:
        submitted_apps = form.get('web_applications')
        if not submitted_apps:
            raise AgogeValidationError("Could not find valid web application objects")

        web_apps = []
        for web_app in submitted_apps:
            hostname = web_app.get('host_name')
            name = web_app.get('name')
            starting_directory = web_app.get('starting_directory')
            if not hostname and not starting_directory and not name:
                raise AgogeValidationError("Missing or invalid values for web application")

            # Validate starting_directory
            if not starting_directory.startswith("/"):
                starting_directory = f"/{starting_directory}"

            web_apps.append({
                'host_name': hostname,
                'name': name,
                'starting_directory': starting_directory,
                'url': f"{hostname}{starting_directory}"
            })

        self.spec['web_applications'] = web_apps

    def _parse_firewall_rules_form(
        self,
        form: dict,
        ignore: list
    ) -> None:
        pass

    @staticmethod
    def _parse_boolean_field(value) -> bool:
        return str(value).lower() in ['true', '1', 'on']

    @staticmethod
    def _parse_tags(value) -> list[str]:
        if not value:
            return []
        if isinstance(value, str):
            value = value.split(',')
        return list(dict.fromkeys(
            tag.strip() for tag in value if isinstance(tag, str) and tag.strip()
        ))


# [ eof ]
