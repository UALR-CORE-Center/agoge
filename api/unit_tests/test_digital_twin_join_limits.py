from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from common.exceptions import RateLimitExceeded
from common.services.lab_connection_number import LabConnectionNumberPool
from common.tests.test_wireguard_endpoint_registry import _FakeDatabase
from core.digital_twin_join import JOIN_WINDOW_SECONDS, MISSES_PER_BUCKET, lookup_connection


def test_classroom_joins_across_replicas_share_a_miss_budget_and_reset():
    db = _FakeDatabase()
    replica_a, replica_b = LabConnectionNumberPool(db.db), LabConnectionNumberPool(db.db)
    claim = {'session_id': 'active'}
    # 10000 and 10003 hash to the same bucket. 10001 belongs to another.
    replica_a.twin_claim('10003').create(claim)
    replica_a.twin_claim('10001').create(claim)
    for _ in range(50):
        assert lookup_connection(db, replica_a, '10003', 0) == claim
    for _ in range(MISSES_PER_BUCKET):
        assert lookup_connection(db, replica_a, '10000', 0) is None

    observed = Mock(wraps=replica_b)
    with pytest.raises(RateLimitExceeded):
        lookup_connection(db, observed, '10003', JOIN_WINDOW_SECONDS - 1)
    # A throttled request must not check whether the submitted code exists.
    observed.twin_claim.assert_not_called()
    assert lookup_connection(db, replica_b, '10001', JOIN_WINDOW_SECONDS - 1) == claim
    assert lookup_connection(db, replica_b, '10003', JOIN_WINDOW_SECONDS) == claim


def test_concurrent_incorrect_guesses_cannot_exceed_budget():
    db = _FakeDatabase()

    def admitted(_):
        try:
            lookup_connection(db, LabConnectionNumberPool(db.db), '10000', 100)
        except RateLimitExceeded:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(admitted, range(20))) == MISSES_PER_BUCKET
