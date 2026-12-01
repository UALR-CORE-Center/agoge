"""Read-only checks for the catalog JSON import flow."""

from copy import deepcopy
from hashlib import sha256
import json
import re

from google.api_core.exceptions import GoogleAPIError, NotFound as GoogleNotFound
from google.auth.exceptions import GoogleAuthError
from google.cloud import storage
from netaddr import AddrFormatError
from pydantic import ValidationError

from common.constants.buckets import Buckets
from common.constants.build_constants import BuildConstants
from common.constants.database import DbCollections
from common.exceptions import AgogeValidationError, BadRequest, BaseAgogeException, Forbidden, NotFound
from common.models.agoge import CatalogModel
from common.services.wireguard_lab_spec import UBUNTU_GATEWAY_IMAGE
from common.utilities.gcp.cloud_logger import LoggerNames
from common.utilities.gcp.compute.compute_image import ComputeImageAPI
from common.utilities.gcp.compute.compute_machine_type import ComputeMachineTypesAPI
from common.utilities.gcp.compute.image_compatibility import _machine_architecture, normalize_architecture
from core.wireguard_student_image import student_image_boot_source
from utilities.infrastructure_as_code.object_validators.routes import RoutesValidator

from .file_manager import SpecFileManager


# Keep authored fields (including ones outside the catalog list model), while
# dropping record identity and Unit/server values assigned during a build.
_CATALOG_STATE = {
    'id', 'discriminator', 'creation_timestamp', 'catalog_owner_uid', 'can_replace',
    'catalog_revision', 'draft_owner_uid', 'can_edit',
    'edit_id', 'parent_id', 'status', 'instructor_id', 'network_map', 'state',
    'state_timestamp', 'class_id', 'workspace_settings', 'join_code', 'test',
    'wireguard_endpoint', 'wireguard_lease', 'community_proxy_cleanup_pending', 'ctf_event_id',
}
_SERVER_STATE = {
    'state', 'state_timestamp', 'shutoff_timestamp', 'parent_id', 'parent_build_type',
    'wireguard_endpoint_id', 'wireguard_managed', 'community_proxy',
    'guacamole_secret_version_name', 'service_accounts',
}
_IMAGE_NAME = r'[a-z](?:[-a-z0-9]{0,61}[a-z0-9])?'
_IMAGE_REF = re.compile(
    rf'(?:https://(?:www\.googleapis\.com|compute\.googleapis\.com)/compute/v1/)?'
    rf'projects/([a-z0-9][-a-z0-9]{{0,62}})/global/images/(family/)?({_IMAGE_NAME})'
)
_BUILT_IN_SCRIPTS = {'randomized-passwords.ps1', 'randomized-passwords.sh'}
_INSTRUCTION_ID = re.compile(r'[a-f0-9]{32}')
_CLOUD_FIELDS = {
    'networks', 'servers', 'web_applications', 'routes', 'firewalls', 'firewall_rules',
    'assessment', 'lms_integration', 'lms_quiz', 'ctf', 'escape_room',
}


def portable_spec(record: dict) -> dict:
    spec = deepcopy({key: value for key, value in record.items() if key not in _CATALOG_STATE})
    if isinstance(spec.get('servers'), list):
        for server in spec['servers']:
            if isinstance(server, dict):
                for key in _SERVER_STATE:
                    server.pop(key, None)
    for section_key in ('lms_integration', 'lms_quiz'):
        section = spec.get(section_key)
        connection = section.get('lms_connection') if isinstance(section, dict) else None
        if isinstance(connection, dict):
            connection.pop('api_key', None)
    escape_room = spec.get('escape_room')
    if isinstance(escape_room, dict):
        for key in ('responses', 'escaped', 'start_time', 'remaining_time'):
            escape_room.pop(key, None)
        if isinstance(escape_room.get('puzzles'), list):
            for puzzle in escape_room['puzzles']:
                if isinstance(puzzle, dict):
                    puzzle.pop('responses', None)
                    puzzle.pop('correct', None)
    return spec


def starter_spec() -> dict:
    return {
        'build_type': 'unit',
        'unit_type': 'solo',
        'version': '1',
        'summary': {
            'name': 'New Agoge Lab',
            'description': 'Describe what students will do in this lab.',
        },
        'networks': [deepcopy(BuildConstants.Networks.WORKOUT_DEFAULT_NETWORK_CONFIG)],
        'servers': [{
            'name': 'workstation',
            'image': 'image-your-checked-in-template',
            'machine_type': 'e2-medium',
            'nics': [{'network': 'external', 'subnet_name': 'default', 'internal_ip': '10.1.1.10'}],
        }],
        'firewall_rules': [],
    }


def may_edit(record: dict, requester) -> bool:
    if requester.is_admin:
        return True
    if record.get('catalog_owner_uid') == requester.uid:
        return True
    instructors = record.get('instructor_id') or []
    identities = [instructors] if isinstance(instructors, str) else instructors
    if not isinstance(identities, list):
        return False
    return any(
        identity == requester.uid
        or (isinstance(identity, str) and identity.casefold() == requester.email.casefold())
        for identity in identities
    )


def require_replacement(record: dict, requester) -> None:
    if not may_edit(record, requester):
        raise Forbidden('Only the lab owner, a listed instructor, or an administrator can replace this spec. Upload a new copy instead.')


def revision(record: dict) -> str:
    encoded = json.dumps(record, sort_keys=True, separators=(',', ':'), default=str).encode()
    return sha256(encoded).hexdigest()


def issue(path: str, message: str) -> dict:
    return {'path': path, 'message': message}


class SpecResources:
    """Check references with the deployment's read access. Only a 404 is missing."""

    def __init__(self, env: dict):
        self.env = env
        self.compute = None
        self.machine_types = None
        self.bucket = None
        self.images = {}
        self.image_architectures = {}
        self.machines = {}
        self.scripts = {}

    def image(self, value: str, managed_gateway: bool = False) -> tuple[str, str | None]:
        key = (value, managed_gateway)
        if key not in self.images:
            self.images[key] = self._image(value, managed_gateway)
        return self.images[key]

    def _image(self, value: str, managed_gateway: bool) -> tuple[str, str | None]:
        if managed_gateway and value == UBUNTU_GATEWAY_IMAGE:
            # The server-side gateway provisioner uses this trusted family.
            return 'available', None
        relative = value.startswith('global/images/')
        explicit_value = f"projects/{self.env['project']}/{value}" if relative else value
        explicit = _IMAGE_REF.fullmatch(explicit_value)
        if not explicit and not re.fullmatch(_IMAGE_NAME, value):
            return 'invalid', None
        project, family, name = explicit.groups() if explicit else (self.env['project'], None, value)
        try:
            if self.compute is None:
                self.compute = ComputeImageAPI(
                    self.env['project'], self.env['region'], self.env['zone'], log_name=LoggerNames.API,
                )
            family_option = {'family': True} if family else {}
            reply = self.compute.get(resource=name, project=project, fallback_to_shared=not explicit, **family_option)
        except (NotFound, GoogleNotFound):
            return 'missing', None
        except (BaseAgogeException, GoogleAPIError, GoogleAuthError, OSError):
            return 'unverified', None
        image = reply.image if family else reply
        if image.status != 'READY':
            return 'not_ready', None
        self.image_architectures[value] = normalize_architecture(getattr(image, 'architecture', None))
        if family:
            # Lab boot expects a pinned image outside the managed gateway path.
            concrete = image.self_link or ''
            match = _IMAGE_REF.fullmatch(concrete)
            if match is None or match[1] != project or match[2]:
                return 'unverified', None
            return 'available', f'projects/{match[1]}/global/images/{match[3]}'
        return 'available', explicit_value if relative else None

    def machine(self, name: str) -> tuple[str, str | None]:
        if name in self.machines:
            return self.machines[name]
        try:
            if self.machine_types is None:
                self.machine_types = ComputeMachineTypesAPI(
                    self.env['project'], self.env['region'], self.env['zone'], log_name=LoggerNames.API,
                )
            machine = self.machine_types.get_resource(name)
            result = 'available', _machine_architecture(machine)
        except (NotFound, GoogleNotFound):
            result = 'missing', None
        except (BaseAgogeException, GoogleAPIError, GoogleAuthError, OSError):
            result = 'unverified', None
        self.machines[name] = result
        return result

    def script(self, name: str) -> str:
        if name in _BUILT_IN_SCRIPTS:
            return 'available'
        if name not in self.scripts:
            try:
                if self.bucket is None:
                    client = storage.Client(project=self.env['project'])
                    # If the bucket itself is unavailable, no object can be
                    # confirmed missing. Resolve the bucket first.
                    self.bucket = client.get_bucket(f"{self.env['project']}_{Buckets.BUILD_SPEC_BUCKET_SUFFIX}")
                prefix = Buckets.Folders.STARTUP_SCRIPTS.value
                self.scripts[name] = 'available' if self.bucket.blob(prefix + name).exists() else 'missing'
            except (GoogleAPIError, GoogleAuthError, OSError):
                self.scripts[name] = 'unverified'
        return self.scripts[name]


def _check_resources(
    spec: dict, resources: SpecResources, remove_missing: bool, verify_machines: bool = False,
) -> tuple[list, list, list]:
    errors, missing, removed = [], [], []
    servers = spec.get('servers')
    if isinstance(servers, list):
        kept = []
        for index, server in enumerate(servers):
            if not isinstance(server, dict) or not isinstance(server.get('image'), str):
                kept.append(server)
                continue
            image = server['image']
            path = f'servers.{index}.image'
            status, pinned = resources.image(image, server.get('wireguard_gateway') is True)
            if status == 'missing':
                missing.append(issue(path, f'Image {image!r} for server {server.get("name", index)!r} was not found.'))
                if remove_missing:
                    removed.append(issue(f'servers.{index}', f'Removed server {server.get("name", index)!r} from this copy because its image is missing.'))
                    continue
            elif status != 'available':
                messages = {
                    'invalid': 'Use a Compute image name, resource path, or official Compute image URL.',
                    'not_ready': 'The image exists but is not ready. Check it in or select a ready image.',
                    'unverified': 'Agoge could not verify this image. Check its reference and image read permissions.',
                }
                errors.append(issue(path, messages[status]))
            machine_name = server.get('machine_type')
            if verify_machines and status == 'available' and not server.get('wireguard_gateway'):
                machine_path = f'servers.{index}.machine_type'
                if not isinstance(machine_name, str) or not re.fullmatch(_IMAGE_NAME, machine_name):
                    errors.append(issue(machine_path, 'Select a machine type for this server.'))
                else:
                    machine_status, machine_arch = resources.machine(machine_name)
                    image_arch = resources.image_architectures.get(image)
                    if machine_status == 'missing':
                        errors.append(issue(machine_path, 'This machine type is unavailable in the lab deployment zone.'))
                    elif machine_status == 'unverified':
                        errors.append(issue(machine_path, 'Agoge could not verify this machine type. Check Compute read access.'))
                    elif image_arch and machine_arch and image_arch != machine_arch:
                        errors.append(issue(machine_path, f'This machine uses {machine_arch}; the boot image uses {image_arch}.'))
            if pinned:
                server['image'] = pinned
            kept.append(server)
        spec['servers'] = kept

    # Cloud bootstrap resolves an assessment script by its filename in the
    # local startup-script bucket, even when a catalog stores the full path.
    for key in ('assessment', 'lms_integration', 'lms_quiz'):
        section = spec.get(key)
        if not isinstance(section, dict):
            continue
        script = section.get('assessment_script')
        script_name = script.get('script') if isinstance(script, dict) else None
        if not isinstance(script_name, str) or not script_name.strip():
            continue
        path = f'{key}.assessment_script'
        name = script_name.rsplit('/', 1)[-1]
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', name):
            errors.append(issue(f'{path}.script', 'Enter a startup script filename.'))
            continue
        state = resources.script(name)
        if state == 'missing':
            missing.append(issue(f'{path}.script', f'Assessment script {name!r} was not found in the startup script bucket.'))
            if remove_missing:
                del section['assessment_script']
                removed.append(issue(path, f'Removed the missing script {name!r} from this copy.'))
        elif state == 'unverified':
            errors.append(issue(f'{path}.script', 'Agoge could not verify the script. Check the startup script bucket and its read permissions.'))
    return errors, missing, removed


def _check_instructions(spec: dict, db, remove_missing: bool) -> tuple[list, list, list]:
    errors, missing, removed = [], [], []
    summary = spec.get('summary')
    if not isinstance(summary, dict):
        return errors, missing, removed

    # Despite the field name, the editor also stores local document IDs in
    # *_instructions_url. Check only the ID format Agoge generates. External
    # links and legacy filenames are kept as authored.
    for audience in ('teacher', 'student'):
        for suffix in ('url', 'id'):
            key = f'{audience}_instructions_{suffix}'
            document_id = summary.get(key)
            if not isinstance(document_id, str) or not _INSTRUCTION_ID.fullmatch(document_id):
                continue
            path = f'summary.{key}'
            try:
                document = db.get(collection_name=DbCollections.INSTRUCTIONS, doc_id=document_id)
            except (GoogleAPIError, GoogleAuthError, OSError):
                errors.append(issue(path, 'Agoge could not verify this instruction file. Check project access and try again.'))
                continue
            if not document:
                missing.append(issue(path, f'The {audience} instruction file was not found on this site.'))
                if remove_missing:
                    del summary[key]
                    removed.append(issue(path, f'Removed the missing {audience} instruction reference from this copy.'))
            elif document.get('instructions_type') != audience:
                errors.append(issue(path, f'Select a {audience} instruction file.'))
    return errors, missing, removed


def _shape_errors(spec: dict) -> list[dict]:
    errors = []
    lab_type = spec.get('lab_type')
    mode = spec.get('build_type')
    is_twin_only = lab_type == BuildConstants.LabType.DIGITAL_TWIN
    managed = spec.get('managed_cloud_connection') is True
    if mode not in ('unit', 'escape_room', 'digital_twin'):
        errors.append(issue('build_type', 'Choose a supported catalog lab type.'))
    if (mode == 'digital_twin') != is_twin_only:
        errors.append(issue('lab_type', 'The Digital Twin Only build type requires the Digital Twin Only lab type.'))
    try:
        selected_type = BuildConstants.LabType(lab_type) if lab_type is not None else None
    except ValueError:
        selected_type = None  # CatalogModel reports the invalid enum value.
    if selected_type is not None and spec.get('unit_type', 'solo') != selected_type.unit_type:
        errors.append(issue('unit_type', 'The workspace type must match the selected lab type.'))
    summary = spec.get('summary')
    name = summary.get('name') if isinstance(summary, dict) else None
    if not isinstance(name, str) or not re.search(r'[a-z0-9]', name.lower()):
        errors.append(issue('summary.name', 'Enter a lab name with at least one letter or number.'))
    if is_twin_only or managed:
        if any(spec.get(field) for field in _CLOUD_FIELDS):
            label = 'Digital Twin Only' if is_twin_only else 'managed cloud connection'
            errors.append(issue('lab_type', f'A {label} lab cannot define cloud topology or assessment sections.'))
        if managed and lab_type not in (
            BuildConstants.LabType.CONNECTED_CLOUD, BuildConstants.LabType.CONNECTED_CLOUD_DIGITAL_TWIN,
        ):
            errors.append(issue('lab_type', 'The managed cloud connection requires a Cloud Connection lab type.'))
        if managed and mode != 'unit':
            errors.append(issue('build_type', 'A managed Cloud Connection requires a cloud lab build.'))
        if is_twin_only and spec.get('student_image'):
            errors.append(issue('student_image', 'Digital Twin Only does not use a student server image.'))
        if managed and not spec.get('student_image'):
            errors.append(issue('student_image', 'Select a registered student image for the cloud connection.'))
        return errors
    if spec.get('student_image'):
        errors.append(issue('student_image', 'A managed Cloud Connection is required to configure a student image.'))
    if not spec.get('servers') and not spec.get('web_applications'):
        errors.append(issue('servers', 'Add at least one server or web application to build this lab.'))
    if isinstance(spec.get('networks'), list):
        for index, network in enumerate(spec['networks']):
            if isinstance(network, dict) and not network.get('subnets'):
                errors.append(issue(f'networks.{index}.subnets', 'Add at least one subnet to this network.'))
    if isinstance(spec.get('servers'), list):
        names = set()
        for index, server in enumerate(spec['servers']):
            if not isinstance(server, dict) or not isinstance(server.get('name'), str):
                continue
            if server['name'] in names:
                errors.append(issue(f'servers.{index}.name', 'Give each server a unique name.'))
            names.add(server['name'])
        if selected_type is not None:
            has_gateway = any(isinstance(server, dict) and server.get('wireguard_gateway') is True
                              for server in spec['servers'])
            if has_gateway != selected_type.has_cloud_connection:
                errors.append(issue('lab_type', 'A Cloud Connection lab must define a WireGuard gateway or use a managed connection.'))
    return errors


def _assessment_errors(spec: dict) -> list[dict]:
    server_names = {server.get('name') for server in spec.get('servers') or []}
    errors = []
    for key in ('assessment', 'lms_integration', 'lms_quiz'):
        section = spec.get(key) or {}
        script = section.get('assessment_script')
        if script:
            for field in ('script', 'script_language', 'operating_system'):
                if not isinstance(script.get(field), str) or not script[field].strip():
                    errors.append(issue(f'{key}.assessment_script.{field}', f'Enter the assessment script {field.replace("_", " ")}.'))
            if script.get('server') not in server_names:
                errors.append(issue(f'{key}.assessment_script.server', 'Choose a server that is included in this lab.'))
        elif any(isinstance(question, dict) and question.get('script_assessment')
                 for question in section.get('questions') or []):
            errors.append(issue(f'{key}.assessment_script', 'Add a script or update the questions that require one.'))
    return errors


def inspect_spec(
    uploaded: dict, env: dict, requester, *, remove_missing: bool = False,
    previous: dict | None = None, verify_machines: bool = False,
) -> tuple[dict, SpecFileManager | None]:
    """Return a report and, on success, the validated data ready to persist."""
    portable = portable_spec(uploaded)
    manager = SpecFileManager(env_dict=env)
    typed = portable.get('lab_type')
    managed = portable.get('managed_cloud_connection') is True
    if typed == BuildConstants.LabType.DIGITAL_TWIN or managed:
        errors, missing, removed = [], [], []
        if managed and portable.get('student_image'):
            try:
                student_image_boot_source(env, manager.db, portable['student_image'])
            except BadRequest as error:
                errors.append(issue('student_image', error.message))
            except (GoogleAPIError, GoogleAuthError, OSError):
                errors.append(issue('student_image', 'Agoge could not verify the student image. Check project permissions.'))
    else:
        errors, missing, removed = _check_resources(
            portable, SpecResources(env), remove_missing, verify_machines,
        )
    instruction_errors, missing_instructions, removed_instructions = _check_instructions(portable, manager.db, remove_missing)
    errors.extend(instruction_errors)
    missing.extend(missing_instructions)
    removed.extend(removed_instructions)
    spec = deepcopy(portable)
    if spec.get('networks') is None and spec.get('servers'):
        spec['networks'] = [deepcopy(BuildConstants.Networks.WORKOUT_DEFAULT_NETWORK_CONFIG)]
    # Legacy records can carry nullable collection fields. The schema accepts
    # these, while the topology checks expect lists.
    for field in ('servers', 'networks', 'routes', 'firewall_rules', 'firewalls'):
        if spec.get(field) is None:
            spec[field] = []
    if isinstance(spec['servers'], list):
        for server in spec['servers']:
            if isinstance(server, dict) and server.get('nics') is None:
                server['nics'] = []
    shape_errors = _shape_errors(spec)
    errors.extend(shape_errors)
    # IDs and instructors are server-owned. The placeholder ID satisfies the
    # existing Unit serializer until the catalog ID is assigned at save time.
    spec['id'] = 'validation'
    spec['instructor_id'] = previous.get('instructor_id', [requester.email]) if previous else [requester.email]
    manager.load(spec)
    try:
        CatalogModel.model_validate({**spec, 'discriminator': 'validation'})
        if not shape_errors:
            valid, message = manager.is_valid()
            if not valid:
                errors.append(issue('', message))
            if spec.get('routes') and not spec.get('servers'):
                RoutesValidator(spec).load()
            errors.extend(_assessment_errors(spec))
    except ValidationError as error:
        errors.extend(
            issue('.'.join(map(str, item['loc'])), item['msg'])
            for item in error.errors(include_input=False, include_context=False, include_url=False)
        )
    except AgogeValidationError as error:
        errors.append(issue('', str(error)))
    except AddrFormatError:
        errors.append(issue('networks', 'Check the subnet CIDR values in this specification.'))
    except (KeyError, IndexError, TypeError, ValueError):
        errors.append(issue('', 'The file contains an incomplete network, server, or assessment configuration.'))
    except (GoogleAPIError, GoogleAuthError, OSError):
        errors.append(issue('', 'Agoge could not verify the lab dependencies. Check project permissions and retry.'))
    report = {
        'valid': not errors and (not missing or remove_missing),
        'errors': errors,
        'missing_resources': missing if not remove_missing else [],
        'removed_resources': removed,
        'normalized_spec': portable,
    }
    if previous is not None:
        report['replace_revision'] = revision(previous)
    return report, manager if report['valid'] else None
