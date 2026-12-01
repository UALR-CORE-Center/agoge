"""Verify live Solo orchestration boundaries without ADC or GCP access."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, call

from google.api_core.exceptions import NotFound
import pytest

from common.constants.database import DbCollections
from common.constants.pub_sub import PubSub
from common.constants.states import ServerStates, UnitStates, WorkoutStates
from tools.functional_tests.live_solo_lifecycle import run_solo, _catalog_snapshot, SoloLifecycleError

UNIT, WORKOUT = 'abcdefghij', 'klmnopqrst'
INSTRUCTOR = 'teacher@example.test'
NAMES = [f'{WORKOUT}-display-guacamole-server', f'{WORKOUT}-student']


@pytest.fixture
def boundary():
    profile = SimpleNamespace(template='simple-test', instructor=INSTRUCTOR, student_email='test@example.test',
                              expires_hours=2, duration_hours=1)
    catalog = {'unit_type': 'solo', 'networks': [{'name': 'external'}], 'servers': [
        {'name': 'student', 'image': 'approved-test-image', 'nics': [{'network': 'external'}]},
    ]}
    records = {(DbCollections.CATALOG, profile.template): catalog}
    instances = {}
    backend = Mock()
    backend.env_dict = {'project': 'test-dev-787001'}
    backend._requester.return_value = SimpleNamespace(email=INSTRUCTOR)
    backend.db.get.side_effect = lambda collection_name, doc_id: deepcopy(records.get((collection_name, doc_id)))
    backend.db.query.side_effect = lambda collection_name, filters: [deepcopy(v) for (c, _), v in records.items()
                                                                   if c == collection_name and v.get('parent_id') == WORKOUT]
    manager = backend.unit_class.return_value

    def create_unit(*, requester, data, catalog_override):
        assert data['test'] is True and data['build_count'] == 1 and data['lms_integration'] is False
        assert catalog_override is not catalog and catalog_override['servers'][0]['no_service_account'] is True
        records[DbCollections.UNIT, UNIT] = {'id': UNIT, 'test': True, 'unit_type': 'solo',
                                           'instructor_id': [requester.email], 'state': UnitStates.START.value,
                                           'join_code': 'test-join'}
        return UNIT

    manager.build.side_effect = create_unit

    def states(running):
        records[DbCollections.WORKOUT, WORKOUT] = {'id': WORKOUT, 'parent_id': UNIT,
                                                 'state': (WorkoutStates.RUNNING if running else WorkoutStates.READY).value}
        for name in NAMES:
            records[DbCollections.SERVER, name] = {'parent_id': WORKOUT, 'name': name[len(WORKOUT) + 1:],
                                                  'state': (ServerStates.RUNNING if running else ServerStates.STOPPED).value}
            instances[name] = 'RUNNING' if running else 'TERMINATED'

    def create_workout(*, env_dict, debug_dispatch):
        def build(data):
            assert data['debug'] and data['join_code'] == 'test-join'
            debug_dispatch({
                PubSub.EventAttributes.HANDLER: PubSub.Handlers.BUILD.value,
                PubSub.EventAttributes.BUILD_ID: UNIT,
                PubSub.EventAttributes.COURSE_OBJECT: str(PubSub.CourseObjects.UNIT.value),
                PubSub.EventAttributes.ACTION: str(PubSub.Actions.BUILD.value),
                PubSub.EventAttributes.CHILD_ID: WORKOUT,
            })
            return WORKOUT, False
        return SimpleNamespace(build=build)

    def dispatch(_attributes):
        states(True)

    def action(scope, identifier, operation, duration):
        assert scope == 'workout' and identifier == WORKOUT
        states(operation == 'start')

    def cloud_status(name):
        if name not in instances:
            raise NotFound('test instance absent')
        return instances[name]

    def delete(instructor, ids, execute):
        assert instructor == INSTRUCTOR and ids == [UNIT] and execute
        records[DbCollections.UNIT, UNIT]['state'] = UnitStates.DELETED.value
        workout = records.get((DbCollections.WORKOUT, WORKOUT))
        if workout:
            workout['state'] = WorkoutStates.DELETED.value
        instances.clear()
        return {'items': [{'unit_id': UNIT, 'deleted': True}]}

    backend.workout_class.side_effect = create_workout
    backend.dispatch.side_effect = dispatch
    backend.action.side_effect = action
    backend._gateway_cloud_status.side_effect = cloud_status
    backend.delete_labs.side_effect = delete
    return backend, profile, catalog, records, instances


def test_solo_lifecycle_exercises_only_new_test_workout_and_cleans_unit(boundary):
    backend, profile, catalog, records, instances = boundary
    assert run_solo(backend, profile) == 0
    backend.action.assert_has_calls([
        call('workout', WORKOUT, 'stop', profile.duration_hours),
        call('workout', WORKOUT, 'start', profile.duration_hours),
    ])
    backend.delete_labs.assert_called_once_with(INSTRUCTOR, [UNIT], execute=True)
    assert not instances and records[DbCollections.UNIT, UNIT]['state'] == UnitStates.DELETED.value
    # Never modify catalog in place.
    assert 'no_service_account' not in catalog['servers'][0]


@pytest.mark.parametrize('key,value', [('community_server', True), ('wireguard_gateway', True),
                                      ('startup_script', 'non-benign script'), ('service_accounts', [{'email': 'default'}])])
def test_unsafe_catalog_refused_before_unit_creation(boundary, key, value):
    backend, profile, catalog, _, _ = boundary
    catalog['servers'][0][key] = value
    assert run_solo(backend, profile) == 1
    backend.unit_class.assert_not_called()
    backend.delete_labs.assert_not_called()


def test_partial_build_failure_still_deletes_exact_unit(boundary):
    backend, profile, _, _, _ = boundary
    backend.dispatch.side_effect = RuntimeError('simulated build failure')
    assert run_solo(backend, profile) == 1
    backend.action.assert_not_called()
    backend.delete_labs.assert_called_once_with(INSTRUCTOR, [UNIT], execute=True)


def test_failed_cleanup_is_failure_not_success(boundary):
    backend, profile, _, _, _ = boundary
    backend.delete_labs.side_effect = RuntimeError('simulated cleanup failure')
    assert run_solo(backend, profile) == 1
    backend.delete_labs.assert_called_once_with(INSTRUCTOR, [UNIT], execute=True)


def standard_rules(catalog):
    """The generated ordinary Solo rules from FirewallRulesValidator."""
    catalog['networks'][0]['subnets'] = [{'name': 'default', 'ip_subnet': '10.1.1.0/24'}]
    local = {'name': 'allow-all-local', 'network': 'external', 'target_tags': [], 'source_tags': [],
             'protocol': None, 'ports': ['tcp/any', 'udp/any', 'icmp/any'], 'ip_ranges': ['10.1.1.0/24'],
             'priority': 999, 'direction': 'INGRESS', 'action': None}
    catalog['firewall_rules'] = [local,
        {**local, 'name': 'allow-internal-egress', 'direction': 'EGRESS'},
        {'name': 'allow-student-entry', 'network': 'external', 'target_tags': ['student-entry'],
         'protocol': None, 'ports': ['tcp/80,443,8443,4822'], 'ip_ranges': ['0.0.0.0/0'],
         'priority': 1000, 'direction': None, 'action': None, 'source_tags': []},
    ]
    return catalog


def test_standard_generated_firewall_rules_are_accepted_and_proxy_ports_narrowed(boundary, capsys):
    backend, profile, catalog, _, _ = boundary
    standard_rules(catalog)
    catalog['servers'][0]['tags'] = ['student-entry', 'ordinary']
    original = deepcopy(catalog)
    snapshot = _catalog_snapshot(backend, profile.template, catalog)
    # Pass the single wrapper-provided snapshot rather than loading it again.
    backend.db.get.assert_not_called()
    assert snapshot['firewall_rules'][:2] == original['firewall_rules'][:2]
    assert snapshot['firewall_rules'][2] == {**original['firewall_rules'][2], 'ports': ['tcp/443']}
    assert snapshot['servers'][0]['tags'] == ['ordinary']
    assert catalog == original
    assert 'catalog template is unchanged' in capsys.readouterr().out


def test_profile_supplied_snapshot_is_used_for_whole_lifecycle(boundary):
    backend, profile, catalog, _, _ = boundary
    profile.catalog_override = standard_rules(deepcopy(catalog))
    profile.catalog_override['firewall_rules'][2]['ip_ranges'] = ['203.0.113.10/32']
    assert run_solo(backend, profile) == 0
    used = backend.unit_class.return_value.build.call_args.kwargs['catalog_override']
    assert used['firewall_rules'][2]['ip_ranges'] == ['203.0.113.10/32']
    assert used['firewall_rules'][2]['ports'] == ['tcp/443']
    assert profile.catalog_override['firewall_rules'][2]['ports'] == ['tcp/80,443,8443,4822']
    assert all(call.kwargs.get('collection_name') != DbCollections.CATALOG for call in backend.db.get.call_args_list)


@pytest.mark.parametrize('rule_index,change', [
    (0, {'ip_ranges': ['0.0.0.0/0']}),
    (0, {'ip_ranges': ['10.0.0.0/8']}),
    (0, {'direction': 'EGRESS'}),
    (0, {'action': 'deny'}),
    (0, {'network': 'foreign-network'}),
    (2, {'target_tags': []}),
    (2, {'target_tags': ['student-entry', 'ordinary']}),
    (2, {'ports': ['tcp/22,443']}),
    (2, {'ports': ['tcp/any']}),
    (2, {'ports': ['udp/443']}),
    (2, {'name': 'custom-public-service'}),
    (2, {'ip_ranges': []}),
    (2, {'source_tags': ['some-other-source']}),
])
def test_custom_or_unbounded_firewall_is_refused_before_build(boundary, rule_index, change):
    backend, profile, catalog, _, _ = boundary
    standard_rules(catalog)['firewall_rules'][rule_index].update(change)
    assert run_solo(backend, profile) == 1
    backend.unit_class.assert_not_called()
    backend.delete_labs.assert_not_called()


def test_non_private_network_is_refused(boundary):
    backend, profile, catalog, _, _ = boundary
    standard_rules(catalog)
    catalog['networks'][0]['subnets'][0]['ip_subnet'] = '8.8.8.0/24'
    for rule in catalog['firewall_rules'][:2]:
        rule['ip_ranges'] = ['8.8.8.0/24']
    with pytest.raises(SoloLifecycleError, match='private IPv4 subnet'):
        _catalog_snapshot(backend, profile.template, catalog)


def test_actual_catalog_firewall_validator_defaults_are_accepted(boundary):
    from api.utilities.infrastructure_as_code.object_validators.firewall_rules import FirewallRulesValidator
    from common.models.agoge import FirewallRuleModel

    backend, profile, catalog, _, _ = boundary
    catalog['networks'] = [
        {'name': 'external', 'subnets': [{'name': 'default', 'ip_subnet': '10.1.1.0/24'}]},
        {'name': 'private', 'subnets': [{'name': 'default', 'ip_subnet': '10.1.2.0/24'}]},
    ]
    generated = FirewallRulesValidator(catalog).load()
    generated['firewall_rules'] = [FirewallRuleModel.model_validate(rule).model_dump()
                                   for rule in generated['firewall_rules']]
    original = deepcopy(generated)
    accepted = _catalog_snapshot(backend, profile.template, generated)
    assert generated == original
    assert len(accepted['firewall_rules']) == 5
    assert len({rule['name'] for rule in accepted['firewall_rules']}) == 5
    assert next(rule for rule in accepted['firewall_rules'] if rule['name'] == 'allow-student-entry')['ports'] == ['tcp/443']
    assert [rule['ip_ranges'] for rule in accepted['firewall_rules'][:4]] == [
        ['10.1.1.0/24'], ['10.1.1.0/24'], ['10.1.2.0/24'], ['10.1.2.0/24'],
    ]


@pytest.mark.parametrize('settings', [
    {'external_nat': True},
    {'external_nat': True, 'direct_connect': True},
    {'external_nat': True, 'external_ip_name': 'existing-reserved-address'},
    {'external_nat': True, 'direct_connect': True, 'external_ip_name': 'existing-reserved-address'},
])
def test_ordinary_catalog_nic_is_private_in_disposable_test_copy(boundary, settings, capsys):
    from common.models.agoge import NicModel

    backend, profile, catalog, _, _ = boundary
    nic = NicModel(network='external', internal_ip='10.1.1.20', subnet_name='default', **settings)
    catalog['servers'][0]['nics'] = [nic.model_dump()]
    original = deepcopy(catalog)
    profile.catalog_override = catalog

    assert run_solo(backend, profile) == 0
    used = backend.unit_class.return_value.build.call_args.kwargs['catalog_override']
    selected = used['servers'][0]['nics'][0]
    assert selected == {**original['servers'][0]['nics'][0], 'external_nat': False,
                        'direct_connect': False, 'external_ip_name': None}
    assert catalog == original
    assert 'private student NIC' in capsys.readouterr().out


@pytest.mark.parametrize('nics', [
    [],
    [{'network': 'external'}, {'network': 'internal'}],
    [{'network': 'external', 'ip_aliases': ['10.1.1.21']}],
    ['invalid'],
])
def test_multiple_or_aliased_nics_still_refused_before_creation(boundary, nics):
    backend, profile, catalog, _, _ = boundary
    catalog['servers'][0]['nics'] = nics
    assert run_solo(backend, profile) != 0
    backend.unit_class.assert_not_called()
    backend.delete_labs.assert_not_called()
