"""Bound anonymous five-digit code lookups across all API replicas for a site."""

from hashlib import sha256

from common.constants.database import DbCollections
from common.exceptions import RateLimitExceeded


JOIN_WINDOW_SECONDS = 60
JOIN_BUCKETS = 8
MISSES_PER_BUCKET = 5


def lookup_connection(db, numbers, connection_id, now):
    # Bounded documents, independent of client IP, proxy headers or changing device IDs.
    # Partition by code so one mistyped code doesn't use every lab's retry budget.
    bucket = sha256(connection_id.encode('ascii')).digest()[0] % JOIN_BUCKETS
    counter = db.db.collection(DbCollections.DIGITAL_TWIN_JOIN_LIMIT.value).document(str(bucket))
    window = int(now) // JOIN_WINDOW_SECONDS

    def lookup(transaction):
        snapshot = counter.get(transaction=transaction)
        state = snapshot.to_dict() if snapshot.exists else {}
        active_window = max(window, state.get('window', window))
        misses = state.get('misses', 0) if state.get('window') == active_window else 0
        if misses >= MISSES_PER_BUCKET:
            return False, None
        alias = numbers.twin_claim(connection_id).get(transaction=transaction)
        if alias.exists:
            return True, alias.to_dict()
        transaction.set(counter, {'window': active_window, 'misses': misses + 1})
        return True, None

    allowed, alias = db.transaction(lookup)
    if not allowed:
        raise RateLimitExceeded('Too many incorrect lab codes. Wait one minute before trying again.')
    return alias
