from unittest.mock import MagicMock

import pytest

from common.constants.database import DbCollections, DbOperators
from common.constants.states import ServerStates
from common.models.agoge import WorkoutModel
from common.models.model_validators.model_validator import ModelValidator
from common.models.response import WorkoutFullResponse
from core.workout import Workout


WORKOUT_ID = 'abcdefghij'
UNIT_ID = 'klmnopqrst'
OTHER_WORKOUT_ID = 'uvwxyzabcd'


def server(name, parent_id=WORKOUT_ID, **fields):
    return {
        'name': name,
        'parent_id': parent_id,
        'image': 'project-image',
        'nics': [{'network': 'lab', 'internal_ip': '10.10.10.16'}],
        'state': ServerStates.RUNNING.value,
        **fields,
    }


def get_topology(*, workout=None, runtime=(), unit=None, shared=(), lease=None):
    service = object.__new__(Workout)
    service.collection = DbCollections.WORKOUT
    service.workout_validator = ModelValidator(model=WorkoutModel)
    service.db = MagicMock()
    storage = {
        DbCollections.WORKOUT: {
            'id': WORKOUT_ID,
            'build_type': 'workout',
            'parent_build_type': 'unit',
            'parent_id': UNIT_ID,
            **(workout or {}),
        },
        DbCollections.UNIT: unit,
        DbCollections.WIREGUARD_LEASE: lease,
    }
    shared_records = {f'{row["parent_id"]}-{row["name"]}': row for row in shared}
    service.db.get.side_effect = lambda collection_name, doc_id: (
        shared_records.get(doc_id) if collection_name == DbCollections.SERVER else storage[collection_name]
    )
    service.db.query.return_value = list(runtime)
    result = WorkoutFullResponse(**service.get_all_data(WORKOUT_ID))
    return result, service.db


def test_workout_map_projects_owned_visible_servers_networks_and_safe_display_actions():
    student = server(
        'workstation',
        human_interaction=[{'display': True, 'protocol': 'ssh', 'password': 'guest-secret'}],
        metadata='machine-secret',
    )
    result, db = get_topology(
        workout={
            'networks': [{
                'name': 'lab', 'subnets': [{'name': 'default', 'ip_subnet': '10.10.10.0/24'}],
                'reservations': ['other-students-addresses'],
            }],
            'servers': [student, server('retired-sensitive', hidden=True)],
            'proxy_connections': [{
                'idx': 7, 'server': 'workstation', 'internal_ip_address': '10.10.10.16',
                'username': 'proxy-user', 'password': 'proxy-secret', 'url': 'https://ignored.invalid',
            }],
        },
        runtime=[
            student,
            server('service'),
            server('remote-peer', parent_id=OTHER_WORKOUT_ID),
            server('display-guacamole-server'),
            server('hidden-infrastructure', hidden=True),
            server('retired-sensitive', hidden=True),
        ],
    )
    topology = result.topology
    nodes = {node.id: node for node in topology.nodes}

    assert set(nodes) == {'workout:service', 'workout:workstation', 'subnet:lab:default'}
    assert nodes['workout:service'].server_name is None
    workstation = nodes['workout:workstation']
    assert workstation.server_name == 'workstation'
    assert workstation.state == 'running'
    assert workstation.addresses == ['10.10.10.16']
    assert workstation.connections[0].model_dump() == {'protocol': 'ssh', 'index': 7, 'label': None}
    assert nodes['subnet:lab:default'].cidr == '10.10.10.0/24'
    assert [(edge.source, edge.target, edge.kind) for edge in topology.edges] == [
        ('workout:service', 'subnet:lab:default', 'network'),
        ('workout:workstation', 'subnet:lab:default', 'network'),
    ]
    for forbidden in ('guest-secret', 'machine-secret', 'proxy-user', 'proxy-secret',
                      'other-students-addresses', 'ignored.invalid'):
        assert forbidden not in topology.model_dump_json()
    db.query.assert_called_once_with(
        collection_name=DbCollections.SERVER, filters=[('parent_id', DbOperators.EQUAL, WORKOUT_ID)],
    )


@pytest.mark.parametrize('lease_owner,lease_status,has_remote', [
    (UNIT_ID, 'reserved', True),
    (UNIT_ID, 'released', False),
    ('other-unit', 'reserved', False),
])
def test_community_map_shows_approved_shared_devices_and_verified_remote_network(
    lease_owner, lease_status, has_remote,
):
    shared = server('shared-database', parent_id=UNIT_ID, community_server=True)
    result, db = get_topology(
        runtime=[server('workstation')],
        unit={
            'id': UNIT_ID,
            'unit_type': 'community',
            'servers': [
                shared,
                server('display-guacamole-server', parent_id=UNIT_ID, community_server=True, community_proxy=True),
                server('wireguard', parent_id=UNIT_ID, community_server=True, wireguard_gateway=True, hidden=True),
                server('hidden-share', parent_id=UNIT_ID, community_server=True, hidden=True),
                server('other-student-template', parent_id=UNIT_ID),
            ],
            'networks': [{'name': 'lab', 'subnets': [{'name': 'default', 'ip_subnet': '10.10.10.0/24'}]}],
            'wireguard_lease': {'unit_id': UNIT_ID, 'secret_version_name': 'never-public'},
        },
        shared=[
            shared,
            server('undeclared', parent_id=UNIT_ID, community_server=True),
            server('hidden-share', parent_id=UNIT_ID, community_server=True),
        ],
        lease={'unit_id': lease_owner, 'status': lease_status, 'equipment_subnet': '192.168.42.0/24'},
    )
    topology = result.topology
    nodes = {node.id: node for node in topology.nodes}
    expected = {'workout:workstation', 'shared:shared-database', 'subnet:lab:default'}
    if has_remote:
        expected.add('subnet:remote')
        assert nodes['subnet:remote'].group == 'physical'
        assert nodes['subnet:remote'].cidr == '192.168.42.0/24'
    assert set(nodes) == expected
    assert bool([edge for edge in topology.edges if edge.kind == 'wireguard']) is has_remote
    assert nodes['shared:shared-database'].server_name is None
    assert nodes['subnet:lab:default'].scope == 'shared'
    assert 'never-public' not in topology.model_dump_json()
    assert [
        call.kwargs['doc_id'] for call in db.get.call_args_list
        if call.kwargs['collection_name'] == DbCollections.SERVER
    ] == [f'{UNIT_ID}-shared-database']


def test_stored_hidden_flags_override_legacy_runtime_rows_and_connection_descriptors():
    connection = [{'display': True, 'protocol': 'ssh', 'password': 'old-credential'}]
    result, _ = get_topology(
        workout={
            'servers': [
                server('explicitly-hidden', hidden=True, human_interaction=connection),
                server('newly-hidden', human_interaction=connection),
            ],
            'proxy_connections': [{
                'idx': 0, 'server': 'newly-hidden', 'internal_ip_address': '10.10.10.16',
                'username': 'proxy', 'password': 'hidden-proxy-credential',
            }],
        },
        runtime=[
            server(f'{WORKOUT_ID}-explicitly-hidden', human_interaction=connection),
            server('newly-hidden', human_interaction=connection),
        ],
        unit={
            'id': UNIT_ID, 'unit_type': 'solo',
            'servers': [server('newly-hidden', parent_id=UNIT_ID, hidden=True)],
        },
    )

    assert result.topology.nodes == []
    assert result.servers == []
    assert result.workout.servers == []
    assert result.workout.proxy_connections == []


def test_legacy_workout_keeps_configured_device_without_inventing_launch_or_network_cidr():
    result, _ = get_topology(workout={'servers': [server('pending-device')]})
    device, subnet = result.topology.nodes

    assert device.label == 'pending-device'
    assert device.addresses == []
    assert device.server_name is None
    assert device.connections == []
    assert subnet.cidr is None
