"""Verify live Solo orchestration boundaries without ADC or GCP access."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, call

from google.api_core.exceptions import NotFound
import pytest

from common.constants.database import DbCollections
from common.constants.pub_sub import PubSub
from common.constants.states import ServerStates, UnitStates, WorkoutStates
from tools.functional_tests.live_solo_lifecycle import run_solo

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
