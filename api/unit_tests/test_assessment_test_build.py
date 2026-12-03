from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from common.constants.database import DbCollections, DbOperationTypes
from common.constants.states import WorkoutStates
from common.exceptions import BadRequest
from common.utilities.gcp.cloud_logger import LoggerNames
from core.unit import Unit


CATALOG_ID = 'linux-health-check'
OWNER = SimpleNamespace(uid='instructor', email='Instructor@example.edu')
SPEC = {
    'id': CATALOG_ID,
    'version': '1.0.0',
    'build_type': 'unit',
    'instructor_id': [],
    'summary': {'name': 'Linux health check', 'description': 'Check the sample service.'},
    'servers': [{'name': 'web', 'image': 'debian-12'}],
}


def _handler(spec):
    handler = Unit.__new__(Unit)
    handler.collection = DbCollections.UNIT
    handler.log_name = LoggerNames.API
    handler.logger = MagicMock()
    handler.db = MagicMock()
    handler.db.get.return_value = spec
    handler.commit = MagicMock()
    return handler


def test_assessment_test_build_writes_one_instructor_workout_with_no_public_join(monkeypatch):
    monkeypatch.setattr('core.unit.Timestamps.get_current_timestamp_utc', lambda **_: 10_000)
    handler = _handler({**SPEC, 'workout_duration_days': 10, 'lms_integration': {'legacy': True}})
    unit_id = handler.build(OWNER, {
        'build_file': CATALOG_ID, 'assessment_test': True, 'build_count': 20,
        'expires': '2099-01-01T00:00:00Z', 'lms_integration': True,
    })
    handler.commit.assert_not_called()
    handler.db.batch_write.assert_called_once()
    unit_write, workout_write = handler.db.operation.call_args_list
    unit = unit_write.kwargs['data']
    workout = workout_write.kwargs['data']
    assert unit_write.args == (DbCollections.UNIT, unit_id, DbOperationTypes.SET)
    assert workout_write.args == (DbCollections.WORKOUT, workout['id'], DbOperationTypes.SET)
    assert unit['assessment_test_catalog_id'] == CATALOG_ID
    assert unit['join_code'] is None and unit['lms_integration'] is None and unit['test'] is True
    assert unit['workspace_settings']['count'] == 1
    assert workout['parent_id'] == unit_id
    assert workout['state'] == WorkoutStates.NOT_BUILT.value
    assert workout['expires'] == 17_200
    assert workout['student_email'] == OWNER.email.lower()


@pytest.mark.parametrize('overrides', [
    {'unit_type': 'community'},
    {'lab_type': 'connected_cloud'},
    {'servers': [{'name': 'gateway', 'image': 'debian-12', 'wireguard_gateway': True}]},
])
def test_assessment_test_build_rejects_shared_labs(overrides):
    handler = _handler({**SPEC, **overrides})
    with pytest.raises(BadRequest, match='Assessment tests require a Solo lab'):
        handler.build(OWNER, {'build_file': CATALOG_ID, 'assessment_test': True})
    handler.db.batch_write.assert_not_called()
