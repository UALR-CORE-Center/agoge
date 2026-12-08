from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Lock
from unittest.mock import Mock, patch

import httplib2
import pytest
from google.cloud import firestore
from googleapiclient.errors import HttpError

from shared_manager.lifecycle import CheckoutStore, LifecycleConflict, SharedServers, Target


class MemoryStore:
    def __init__(self):
        self.records = {}
        self.lock = Lock()

    def read(self, key):
        return self.records.get(key, {}).copy()

    def change(self, key, update):
        with self.lock:
            patch = update(self.read(key))
            if patch is not None:
                now = datetime.now(timezone.utc)
                self.records.setdefault(key, {}).update(
                    (k, now if v is firestore.SERVER_TIMESTAMP else v) for k, v in patch.items())


def target(key='wireguard', name=None):
    return Target(key, 'shared', 'us-central1-a', name or key)


def service(*, targets=None):
    client = Mock()
    client.instances.return_value.get.return_value.execute.return_value = {
        'id': '318', 'status': 'RUNNING', 'labels': {'agoge-role': 'wireguard-hub'},
    }
    return SharedServers(targets or [target('mqtt'), target()], MemoryStore(), lambda: client), client


def list_item(manager, subject='subject-a', key='wireguard'):
    return next(row for row in manager.list_servers(subject) if row['key'] == key)


def test_checkout_status_and_release_preserve_the_instance():
    manager, client = service()
    assert list_item(manager)['revision'] == 0
    manager.checkout('wireguard', 'subject-a', 'admin@example.edu', 0)
    manager.checkout('wireguard', 'subject-a', 'admin@example.edu', 0)
    assert list_item(manager)['mine'] is True
    assert list_item(manager)['owner'] == 'admin@example.edu'
    assert list_item(manager, subject='subject-b')['mine'] is False
    assert list_item(manager)['revision'] == 1
    with pytest.raises(LifecycleConflict):
        manager.checkin('wireguard', 'subject-b', 'admin@example.edu', 1)
    # A changed IAP email is fine. The immutable subject owns the checkout.
    manager.checkin('wireguard', 'subject-a', 'renamed@example.edu', 1)
    manager.checkin('wireguard', 'subject-a', 'renamed@example.edu', 1)
    row = list_item(manager)
    assert (row['revision'], row['mine'], row['last_action']) == (2, False, 'checkin')
    assert row['last_checkin_by'] == 'renamed@example.edu'
    assert row['last_checkin_at'] is not None
    assert list_item(manager, key='mqtt')['revision'] == 0
    # Checkout/check-in and reads never start, stop or modify any Compute VM.
    assert all(call[0] in {'instances', 'instances().get', 'instances().get().execute'}
               for call in client.mock_calls)


def test_concurrent_checkout_has_one_owner_and_stale_action_cannot_release_a_new_lock():
    manager, _ = service()

    def try_checkout(subject):
        try:
            manager.checkout('mqtt', subject, f'{subject}@example.edu', 0)
            return True
        except LifecycleConflict:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(try_checkout, ['one', 'two'])) == [False, True]
    assert manager.store.read('mqtt')['revision'] == 1
    previous = manager.store.read('mqtt')['owner_email']
    manager.release('mqtt', 'recovery', 'recover@example.edu', 1)
    manager.release('mqtt', 'recovery', 'recover@example.edu', 1)
    released = list_item(manager, key='mqtt')
    assert (released['previous_owner'], released['last_checkin_by'], released['last_action']) == (
        previous, 'recover@example.edu', 'release')
    manager.checkout('mqtt', 'new-owner', 'new@example.edu', 2)
    with pytest.raises(LifecycleConflict):
        manager.release('mqtt', 'recovery', 'recover@example.edu', 1)
    assert list_item(manager, key='mqtt')['owner'] == 'new@example.edu'


@pytest.mark.parametrize('status', ['TERMINATED', 'STOPPING', 'PROVISIONING'])
def test_checkout_requires_running_but_owner_can_release_while_stopped(status):
    manager, client = service()
    manager.checkout('wireguard', 'a', 'a@example.edu', 0)
    client.instances.return_value.get.return_value.execute.return_value['status'] = status
    manager.checkin('wireguard', 'a', 'a@example.edu', 1)
    with pytest.raises(LifecycleConflict):
        manager.checkout('wireguard', 'a', 'a@example.edu', 2)


def test_detect_vm_replacement_during_checkout_or_wrong_wireguard_role():
    manager, client = service()
    manager.checkout('wireguard', 'a', 'a@example.edu', 0)
    compute_vm = client.instances.return_value.get.return_value.execute.return_value
    compute_vm['id'] = '319'
    assert list_item(manager)['vm_status'] == 'REPLACED'
    manager.checkin('wireguard', 'a', 'a@example.edu', 1)
    compute_vm['labels'] = {}
    assert list_item(manager)['vm_status'] == 'UNVERIFIED'
    with pytest.raises(LifecycleConflict):
        manager.checkout('wireguard', 'b', 'b@example.edu', 2)
    # Explicitly registered broker VMs can predate Agoge labels.
    manager.checkout('mqtt', 'b', 'b@example.edu', 0)


@pytest.mark.parametrize(('status', 'display'), [(404, 'MISSING'), (403, 'UNAVAILABLE'), (503, 'UNAVAILABLE')])
def test_individual_vm_read_error_is_visible_and_lock_is_recoverable(status, display):
    manager, client = service()
    manager.checkout('wireguard', 'a', 'a@example.edu', 0)
    client.instances.return_value.get.return_value.execute.side_effect = HttpError(
        httplib2.Response({'status': status}), b'{}')
    assert list_item(manager)['vm_status'] == display
    manager.release('wireguard', 'b', 'b@example.edu', 1)
    assert list_item(manager)['owner'] == ''


def test_absent_broker_registration_and_target_alias_are_handled():
    manager, client = service(targets=[Target('mqtt', 'shared', '', ''), target()])
    assert list_item(manager, key='mqtt')['vm_status'] == 'NOT_CONFIGURED'
    assert client.instances.return_value.get.call_count == 1
    with pytest.raises(LifecycleConflict):
        manager.checkout('mqtt', 'a', 'a@example.edu', 0)
    with pytest.raises(ValueError):
        service(targets=[target('mqtt', 'same'), target('wireguard', 'same')])


def test_firestore_update_compares_and_commits_in_same_transaction():
    with patch('shared_manager.lifecycle.firestore.Client') as factory:
        store = CheckoutStore('central-project')
    factory.assert_called_once_with(project='central-project', database='agoge-shared-management')
    client = factory.return_value
    ref = client.collection.return_value.document.return_value
    ref.get.return_value.to_dict.return_value = {'revision': 2}
    txn = client.transaction.return_value
    with patch('shared_manager.lifecycle.firestore.transactional', side_effect=lambda f: f):
        store.change('wireguard', lambda data: {'revision': data['revision'] + 1})
        ref.get.assert_called_once_with(transaction=txn)
        txn.set.assert_called_once_with(ref, {'revision': 3}, merge=True)
        txn.set.reset_mock()
        store.change('wireguard', lambda data: None)
        txn.set.assert_not_called()
