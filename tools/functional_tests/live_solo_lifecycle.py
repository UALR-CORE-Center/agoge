"""Project-scoped live Solo infrastructure lifecycle (no guest exercises)."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from ipaddress import ip_network
import re
import sys
from time import monotonic

from google.api_core.exceptions import NotFound as GoogleNotFound

from common.constants.build_constants import BuildConstants
from common.constants.database import DbCollections, DbOperators
from common.constants.pub_sub import PubSub
from common.constants.states import ServerStates, UnitStates, WorkoutStates
from common.exceptions import NotFound


class SoloLifecycleError(RuntimeError):
    """Sanitized lifecycle assertion failure."""


def _require(condition, message):
    if not condition:
        raise SoloLifecycleError(message)


_PRIVATE_NETWORKS = tuple(ip_network(cidr) for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
_RULE_FIELDS = {'name', 'network', 'target_tags', 'source_tags', 'protocol', 'ports', 'ip_ranges',
                'direction', 'action', 'priority'}


def _ordinary_firewall_rules(spec, server):
    """Keep standard isolated-VPC rules and narrow proxy entry to HTTPS.

    FirewallRulesValidator normally puts these three rules in every catalog lab.
    Match their effective settings, not simply their names. Never allow custom
    public services or reinterpret a deny rule as an allow rule.
    """
    rules = spec.get('firewall_rules') or []
    if not rules:
        return
    _require(isinstance(rules, list), 'Invalid catalog firewall rules.')
    network_map = {}
    try:
        for network in spec['networks']:
            name = network['name']
            subnets = network['subnets']
            _require(name not in network_map and bool(subnets), 'Invalid or duplicate firewall network.')
            cidr = ip_network(subnets[0]['ip_subnet'], strict=True)
            _require(cidr.version == 4 and any(cidr.subnet_of(private) for private in _PRIVATE_NETWORKS),
                     'Standard lab firewall rules require a private IPv4 subnet.')
            network_map[name] = cidr
    except (ValueError, KeyError, TypeError, IndexError) as error:
        raise SoloLifecycleError('Use valid private lab network/subnet configuration.') from error

    normalized = []
    seen = set()
    resource_names = set()
    narrowed_proxy = False
    for rule in rules:
        _require(isinstance(rule, dict) and not (set(rule) - _RULE_FIELDS), 'Unexpected catalog firewall fields.')
        name = rule.get('name')
        network = rule.get('network')
        direction = rule.get('direction') or 'INGRESS'
        _require((name, network) not in seen and network in network_map and rule.get('action') in (None, 'allow')
                 and not rule.get('source_tags') and rule.get('priority') in (None, 999, 1000),
                 'Only ordinary isolated lab firewall rules are accepted.')
        tags = rule.get('target_tags') or []
        ports = rule.get('ports') or []
        ranges = rule.get('ip_ranges') or []
        _require(isinstance(tags, list) and isinstance(ports, list) and isinstance(ranges, list),
                 'Invalid catalog firewall rule settings.')
        try:
            cidrs = [ip_network(cidr, strict=True) for cidr in ranges]
        except (ValueError, TypeError) as error:
            raise SoloLifecycleError('Invalid firewall source or destination range.') from error
        if name in ('allow-all-local', 'allow-internal-egress'):
            expected_direction = 'EGRESS' if name == 'allow-internal-egress' else 'INGRESS'
            _require(direction == expected_direction and not tags and rule.get('protocol') is None
                     and set(ports) == {'tcp/any', 'udp/any', 'icmp/any'}
                     and cidrs == [network_map[network]],
                     'The standard internal firewall rules must match their private lab subnet.')
        elif name == 'allow-student-entry':
            _require(network == BuildConstants.Networks.WORKOUT_EXTERNAL_NAME and direction == 'INGRESS'
                     and tags == ['student-entry'] and rule.get('protocol') in (None, 'tcp')
                     and bool(cidrs) and all(cidr.version == 4 for cidr in cidrs),
                     'The student-entry rule must apply only to the Guacamole proxy.')
            parsed_ports = set()
            for value in ports:
                _require(isinstance(value, str) and re.fullmatch(r'tcp/[0-9]+(?:,[0-9]+)*', value),
                         'Only standard Guacamole entry ports are accepted.')
                parsed_ports.update(value.removeprefix('tcp/').split(','))
            _require('443' in parsed_ports and parsed_ports <= {'80', '443', '8443', '4822'},
                     'Unexpected student-entry service port.')
            # The local lifecycle waits for HTTPS when restarting a proxy.
            # Neither HTTP nor ancillary daemon ports are needed by this test.
            narrowed_proxy = ports != ['tcp/443']
            rule['ports'] = ['tcp/443']
        else:
            raise SoloLifecycleError('Custom firewall rules are not supported by the Solo lifecycle test.')
        # Standard generators reuse names across networks, while the actual
        # Compute firewall names use a Workout prefix only. Give duplicate
        # rules unique names in this copy so they cannot overwrite each other.
        if name in resource_names:
            rule['name'] = f'{name}-{len(normalized) + 1}'
        resource_names.add(rule['name'])
        normalized.append(rule)
        seen.add((name, network))
    spec['firewall_rules'] = normalized
    # Only the app-generated display proxy may carry its entry tag. Never
    # target the ordinary student VM with the public HTTPS rule.
    server['tags'] = [tag for tag in server.get('tags') or [] if tag != 'student-entry']
    if narrowed_proxy:
        print('Using standard internal firewall rules; proxy ingress is narrowed to HTTPS in the disposable test copy. '
              'The catalog template is unchanged.', flush=True)


def _catalog_snapshot(backend, template, catalog_override=None):
    catalog = catalog_override if catalog_override is not None else backend.db.get(
        collection_name=DbCollections.CATALOG, doc_id=template,
    )
    _require(isinstance(catalog, dict) and catalog.get('unit_type') == BuildConstants.UnitType.SOLO.value,
             'Select a reviewed Solo catalog template in the development project.')
    spec = deepcopy(catalog)
    _require(not any(spec.get(key) for key in (
        'wireguard_endpoint', 'wireguard_lease', 'ctf', 'ctf_event_id', 'lms_integration', 'lms_quiz',
        'web_applications', 'firewalls', 'routes', 'escape_room', 'assessment', 'rubric_support',
    )), 'The functional template must be a simple infrastructure-only lab.')
    servers = spec.get('servers') or []
    networks = spec.get('networks') or []
    _require(len(servers) == 1 and bool(networks), 'Select a Solo template with exactly one VM and a network.')
    server = servers[0]
    _require(isinstance(server, dict) and re.fullmatch(r'[a-z][a-z0-9-]{0,40}', str(server.get('name', '')))
             and server['name'] != 'display-guacamole-server' and bool(server.get('image')),
             'The VM must have a conventional name and an approved source image.')
    _require(not any(server.get(key) for key in (
        'community_server', 'community_proxy', 'wireguard_gateway', 'wireguard_managed', 'wireguard_endpoint_id',
        'guacamole_secret_version_name', 'service_accounts', 'can_ip_forward', 'routes', 'startup_script',
        'startup_scripts', 'guacamole_startup_script', 'metadata', 'sshkey', 'hostname', 'firewall_rules',
    )), 'The test VM must be ordinary; shared resources, injected scripts and custom identities are not accepted.')
    nics = server.get('nics') or []
    _require(isinstance(nics, list) and len(nics) == 1 and isinstance(nics[0], dict),
             'The live Solo test requires one ordinary student network interface.')
    nic = nics[0]
    _require(not nic.get('ip_aliases'),
             'The live Solo test does not support NIC aliases or nested guest targets.')
    # Ordinary catalog VMs may request an external IP, including direct
    # connection access. The disposable lifecycle test needs only the separate
    # Guacamole proxy. Never assign or release the template's reserved external
    # address, and do not open direct student-VM access for the test.
    if any(nic.get(key) for key in ('external_nat', 'direct_connect', 'external_ip_name')):
        print('Using a private student NIC in the disposable test copy; external NAT, direct access, '
              'and any reserved public IP are disabled. The catalog template is unchanged.', flush=True)
    nic.update(external_nat=False, direct_connect=False, external_ip_name=None)
    _require(not any(subnet.get('promiscuous_mode') for network in networks for subnet in network.get('subnets') or []),
             'Packet mirroring is not part of this lifecycle test.')
    _require(not any(connection.get('nested_guest') or connection.get('alias_index') is not None
                     for connection in server.get('human_interaction') or []),
             'Nested targets are not part of this lifecycle test.')
    # A student VM running a reviewed image does not need access to a cloud identity.
    # Apply this only to our immutable catalog copy, never to the stored template.
    server['no_service_account'] = True
    _ordinary_firewall_rules(spec, server)
    return spec


def _record(backend, collection, identifier):
    return backend.db.get(collection_name=collection, doc_id=identifier) or {}


def _owned_unit(backend, unit_id, email):
    unit = _record(backend, DbCollections.UNIT, unit_id)
    owners = unit.get('instructor_id') or []
    if isinstance(owners, str):
        owners = [owners]
    _require(unit.get('id') == unit_id and unit.get('test') is True
             and unit.get('unit_type') == BuildConstants.UnitType.SOLO.value
             and email.lower() in {owner.lower() for owner in owners if isinstance(owner, str)},
             'The created Unit is not an owned, test-marked Solo unit.')
    return unit


def _verify_stage(backend, unit_id, workout_id, server_name, stage):
    workout = _record(backend, DbCollections.WORKOUT, workout_id)
    _require(workout.get('id') == workout_id and workout.get('parent_id') == unit_id,
             'The Workout does not belong to this test Unit.')
    running = stage != 'stop'
    wanted_workout = WorkoutStates.RUNNING.value if running else WorkoutStates.READY.value
    wanted_server = ServerStates.RUNNING.value if running else ServerStates.STOPPED.value
    wanted_cloud = 'RUNNING' if running else 'TERMINATED'
    _require(workout.get('state') == wanted_workout, f'Workout did not reach its expected {stage} state.')
    # Use actual records to confirm there is exactly one VM and one private proxy,
    # and that no shared/foreign resources become part of this test lifecycle.
    records = backend.db.query(collection_name=DbCollections.SERVER,
                               filters=[('parent_id', DbOperators.EQUAL, workout_id)]) or []
    names = {f'{workout_id}-{server_name}', f'{workout_id}-display-guacamole-server'}
    def full_name(record):
        name = str(record.get('name', ''))
        return name if name.startswith(workout_id + '-') else f'{workout_id}-{name}'
    _require(len(records) == len(names) and {full_name(record) for record in records} == names
             and all(record.get('parent_id') == workout_id for record in records),
             'Expected one student VM and exactly one Workout-owned Guacamole proxy.')
    for name in sorted(names):
        record = _record(backend, DbCollections.SERVER, name)
        _require(record.get('parent_id') == workout_id and not record.get('community_proxy')
                 and not record.get('community_server') and record.get('state') == wanted_server,
                 f'{name} did not reach its expected private {stage} state.')
        _require(backend._gateway_cloud_status(name) == wanted_cloud,
                 f'GCP did not report {name} as {wanted_cloud}.')
    return names


def run_solo(backend, profile):
    """Build/stop/restart one owned test Workout, and delete its exact Unit."""
    unit_id = workout_id = None
    names = set()
    status = 1
    elapsed = monotonic()
    phase = 'checking test template'
    requester = None
    try:
        spec = _catalog_snapshot(backend, profile.template, getattr(profile, 'catalog_override', None))
        server_name = spec['servers'][0]['name']
        requester = backend._requester(profile.instructor)
        print('Live Solo: one test VM and one private Guacamole proxy; no guest connectivity or application deployment.',
              flush=True)
        phase = 'creating test Unit'
        manager = backend.unit_class(env_dict=backend.env_dict, debug=True)
        unit_id = manager.build(requester=requester, data={
            'build_file': profile.template, 'build_count': 1, 'test': True,
            'registration_required': False, 'lms_integration': False,
            'expires': (datetime.now(UTC) + timedelta(hours=profile.expires_hours)).isoformat(),
        }, catalog_override=spec)
        print(f'Created test Unit {unit_id}.', flush=True)
        unit = _owned_unit(backend, unit_id, requester.email)
        _require(bool(unit.get('join_code')), 'The test Unit has no join code.')

        def dispatch(attributes):
            nonlocal workout_id
            keys = PubSub.EventAttributes
            _require(attributes.get(keys.BUILD_ID) == unit_id
                     and attributes.get(keys.COURSE_OBJECT) == str(PubSub.CourseObjects.UNIT.value)
                     and attributes.get(keys.HANDLER) == PubSub.Handlers.BUILD.value
                     and attributes.get(keys.ACTION) == str(PubSub.Actions.BUILD.value),
                     'Refusing a dispatch outside the test Unit build.')
            child = attributes.get(keys.CHILD_ID)
            _require(workout_id is None and isinstance(child, str) and re.fullmatch(r'[a-z]{10}', child)
                     and not _record(backend, DbCollections.WORKOUT, child), 'Refusing an existing or invalid Workout ID.')
            workout_id = child
            names.update({f'{child}-{server_name}', f'{child}-display-guacamole-server'})
            print(f'Claimed test Workout {workout_id}; building locally.', flush=True)
            backend.dispatch(attributes)

        phase = 'building test Workout'
        workout_manager = backend.workout_class(env_dict=backend.env_dict, debug_dispatch=dispatch)
        claimed_id, exists = workout_manager.build({'join_code': unit['join_code'], 'input_email': profile.student_email,
                                                     'accessibility_features': False, 'debug': True})
        _require(not exists and claimed_id == workout_id, 'Expected exactly one newly claimed test Workout.')
        names = _verify_stage(backend, unit_id, workout_id, server_name, 'build')
        print(f'PASS: build ({monotonic() - elapsed:.1f}s).', flush=True)
        for operation in ('stop', 'start'):
            stage_started = monotonic()
            phase = f'{operation} test Workout'
            backend.action('workout', workout_id, operation, profile.duration_hours)
            _verify_stage(backend, unit_id, workout_id, server_name, operation)
            print(f'PASS: {operation} ({monotonic() - stage_started:.1f}s).', flush=True)
        status = 0
    except SoloLifecycleError as error:
        print(f'Live Solo test failed: {error}', file=sys.stderr)
    except Exception as error:
        print(f'Live Solo test failed while {phase} ({type(error).__name__}).', file=sys.stderr)
    finally:
        if unit_id is not None:
            try:
                _owned_unit(backend, unit_id, requester.email)
                print(f'Deleting only test Unit {unit_id}.', flush=True)
                result = backend.delete_labs(profile.instructor, [unit_id], execute=True)
                items = result.get('items') or []
                _require(len(items) == 1 and items[0].get('unit_id') == unit_id and items[0].get('deleted') is True,
                         'The Unit deletion did not complete.')
                _require(_record(backend, DbCollections.UNIT, unit_id).get('state') == UnitStates.DELETED.value,
                         'The Unit did not reach DELETED.')
                if workout_id:
                    workout = _record(backend, DbCollections.WORKOUT, workout_id)
                    _require(not workout or (workout.get('parent_id') == unit_id
                                             and workout.get('state') == WorkoutStates.DELETED.value),
                             'The Workout deletion did not complete.')
                for name in sorted(names):
                    try:
                        remaining = backend._gateway_cloud_status(name)
                    except (NotFound, GoogleNotFound):
                        continue
                    _require(remaining is None, f'GCP still reports test VM {name}.')
                print(f'PASS: deleted test Unit {unit_id}; elapsed {monotonic() - elapsed:.1f}s.', flush=True)
            except Exception as error:
                print(f'Cleanup incomplete for test Unit {unit_id}, Workout {workout_id} ({type(error).__name__}). '
                      'Inspect these exact IDs before retrying cleanup.', file=sys.stderr)
                status = 1
    return status
