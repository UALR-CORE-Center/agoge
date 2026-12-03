"""Student-facing topology projected from one Workout and its shared Unit."""
from ipaddress import ip_address, ip_interface, ip_network

from common.constants.build_constants import BuildConstants
from common.constants.states import ServerStates
from common.models.agoge import WorkoutModel
from common.models.response import (
    WorkoutTopologyConnection,
    WorkoutTopologyEdge,
    WorkoutTopologyNode,
    WorkoutTopologyResponse,
)
from common.models.wireguard_provisioning import WireGuardKitCreate
from common.services.community_proxy_spec import COMMUNITY_PROXY_NAME


def _visible_server(record: dict) -> bool:
    name = record.get('name')
    return (
        isinstance(name, str) and bool(name)
        and not record.get('hidden')
        and not record.get('dns_hostname')
        and not record.get('community_proxy')
        and name != COMMUNITY_PROXY_NAME
        and not name.endswith(f'-{COMMUNITY_PROXY_NAME}')
    )


def visible_shared_servers(unit: dict) -> dict[str, dict]:
    if unit.get('unit_type') != BuildConstants.UnitType.COMMUNITY:
        return {}
    return {
        server['name']: server for server in unit.get('servers') or []
        if server.get('community_server') is True and _visible_server(server)
    }


def _short_name(name: str, owner_id: str) -> str:
    return name.removeprefix(f'{owner_id}-')


def hidden_server_names(servers: list[dict], owner_id: str) -> set[str]:
    return {
        _short_name(server['name'], owner_id) for server in servers
        if server.get('hidden') and isinstance(server.get('name'), str)
    }


def _subnet_key(nic: dict) -> tuple[str, str] | None:
    network = nic.get('network')
    subnet = nic.get('subnet_name') or 'default'
    if isinstance(network, str) and network and isinstance(subnet, str):
        return network, subnet
    return None


def _network_cidrs(networks: list[dict]) -> dict[tuple[str, str], str]:
    cidrs = {}
    for network in networks:
        for subnet in network.get('subnets') or []:
            if not network.get('name') or not subnet.get('name') or not subnet.get('ip_subnet'):
                continue
            try:
                cidrs[network['name'], subnet['name']] = str(ip_network(subnet['ip_subnet']))
            except (ValueError, TypeError):
                # Older labs may have an attached NIC without usable CIDR metadata.
                continue
    return cidrs


def _addresses(nics: list[dict]) -> list[str]:
    addresses = {}
    for nic in nics:
        value = nic.get('internal_ip')
        if isinstance(value, str):
            try:
                addresses[str(ip_address(value))] = None
            except ValueError:
                continue
    return list(addresses)


def _display_connections(workout: WorkoutModel, server: dict) -> list[WorkoutTopologyConnection]:
    descriptors = [
        entry for entry in workout.proxy_connections or []
        if entry.server == server['name'] and entry.idx is not None and entry.idx >= 0
    ]
    interactions = [
        interaction for interaction in server.get('human_interaction') or []
        if interaction.get('display') is True
    ]
    nics = server.get('nics') or []
    if not descriptors or not interactions or not nics:
        return []

    # Shared Guacamole registers only the first displayed interaction per host.
    if len(descriptors) == 1 and descriptors[0].auth_type == 'json':
        interactions = interactions[:1]
        address = next((nic.get('internal_ip') for nic in nics if nic.get('internal_ip')), None)
    else:
        address = nics[0].get('internal_ip')
    if len(descriptors) != len(interactions) or len({entry.idx for entry in descriptors}) != len(descriptors):
        return []

    aliases = nics[0].get('ip_aliases') or []
    connections = []
    for descriptor, interaction in zip(sorted(descriptors, key=lambda entry: entry.idx), interactions):
        protocol = interaction.get('protocol') or 'rdp'
        alias = interaction.get('alias_index') if descriptor.auth_type != 'json' else None
        target = address
        if alias is not None:
            if not isinstance(alias, int) or not 0 <= alias < len(aliases):
                return []
            try:
                target = str(ip_interface(aliases[alias]).ip)
            except (ValueError, TypeError):
                return []
        # Use a persisted Workout index only when it still points to this
        # configured address. The normal launcher remains responsible for access.
        if descriptor.internal_ip_address != target or protocol not in ('ssh', 'rdp', 'vnc'):
            return []
        connections.append(WorkoutTopologyConnection(
            protocol=protocol, index=descriptor.idx, label=interaction.get('nested_guest'),
        ))
    return connections


def build_workout_topology(
    workout: WorkoutModel,
    runtime_servers: list[dict],
    unit: dict,
    shared_runtime_servers: list[dict],
    remote_lease: dict,
    excluded_workout_servers: set[str],
) -> WorkoutTopologyResponse:
    topology = WorkoutTopologyResponse()
    community = unit.get('unit_type') == BuildConstants.UnitType.COMMUNITY
    networks = [network.model_dump() for network in workout.networks or []]
    cidrs = _network_cidrs((unit.get('networks') or networks) if community else networks)
    segments = {}

    def add_server(record: dict, name: str, scope: str, has_runtime_record: bool) -> None:
        if not _visible_server(record):
            return
        nics = record.get('nics') or []
        state = ServerStates._value2member_map_.get(record.get('state'))
        has_connection = has_runtime_record and scope == 'workout' and bool(record.get('human_interaction'))
        node = WorkoutTopologyNode(
            id=f'{scope}:{name}', label=name, scope=scope,
            kind='gateway' if record.get('wireguard_gateway') is True else 'server',
            addresses=_addresses(nics) if has_runtime_record else [],
            server_name=record['name'] if has_connection else None,
            state=state.name.lower() if state is not None and has_runtime_record else None,
            connections=_display_connections(workout, record) if has_connection else [],
        )
        topology.nodes.append(node)
        for key in dict.fromkeys(filter(None, map(_subnet_key, nics))):
            if key not in segments:
                network, subnet = key
                segment = WorkoutTopologyNode(
                    id=f'subnet:{network}:{subnet}', kind='subnet',
                    label=network if subnet == 'default' else f'{network} / {subnet}',
                    scope='shared' if community else 'workout',
                    cidr=cidrs.get(key),
                )
                topology.nodes.append(segment)
                segments[key] = segment.id
            topology.edges.append(WorkoutTopologyEdge(source=node.id, target=segments[key], kind='network'))

    configured = {
        _short_name(server.name, workout.id): server.model_dump()
        for server in workout.servers or []
        if server.parent_id in (None, workout.id) and not server.community_server
    }
    provisioned = {
        _short_name(server['name'], workout.id): server for server in runtime_servers
        if server.get('parent_id') == workout.id and not server.get('community_server')
        and isinstance(server.get('name'), str)
    }
    for name, record in sorted((configured | provisioned).items()):
        if name not in excluded_workout_servers:
            add_server(record, name, 'workout', name in provisioned)

    shared = visible_shared_servers(unit)
    unit_id = workout.parent_id
    provisioned_shared = {
        _short_name(server['name'], unit_id): server for server in shared_runtime_servers
        if server.get('parent_id') == unit_id and server.get('community_server') is True
        and isinstance(server.get('name'), str)
    }
    for name, template in sorted(shared.items()):
        add_server(provisioned_shared.get(name, template), name, 'shared', name in provisioned_shared)

    if community and remote_lease.get('unit_id') == unit_id and remote_lease.get('status') == 'reserved':
        _add_remote_network(topology, unit, remote_lease, segments)
    return topology


def _add_remote_network(
    topology: WorkoutTopologyResponse, unit: dict, lease: dict, segments: dict[tuple[str, str], str],
) -> None:
    try:
        cidr = WireGuardKitCreate.subnet(lease.get('equipment_subnet'))
    except (TypeError, ValueError):
        return
    attachments = {
        segments[key]
        for gateway in unit.get('servers') or []
        if gateway.get('wireguard_gateway') is True and gateway.get('community_server') is True
        for nic in gateway.get('nics') or []
        if (key := _subnet_key(nic)) in segments
    }
    if not attachments:
        return
    remote_id = 'subnet:remote'
    topology.nodes.append(WorkoutTopologyNode(
        id=remote_id, label='Remote lab network', kind='subnet',
        scope='shared', group='physical', cidr=cidr,
    ))
    topology.edges.extend(
        WorkoutTopologyEdge(source=segment_id, target=remote_id, kind='wireguard')
        for segment_id in sorted(attachments)
    )
