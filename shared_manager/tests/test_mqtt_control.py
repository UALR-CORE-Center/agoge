from copy import deepcopy
from datetime import datetime, timezone
import json
from unittest.mock import Mock

import pytest

from shared_manager import controller
from shared_manager.hub_control import Busy, Conflict, Unavailable
from shared_manager.lifecycle import Target
from shared_manager.mqtt_control import BrokerController, BrokerMachine, IDLE_SECONDS


PROJECT = 'test-dev-787001'
CALLER = f'agoge-service@{PROJECT}.iam.gserviceaccount.com'
SESSION = '1' * 32
BOOT = '9ad030e7-296d-46b9-b131-df804b59f408'
BROKER = '01972fb3-9cb1-4f6e-97d2-f3c4dad6e12e'


class Registry:
    def __init__(self):
        self.state = {}

    def change(self, callback):
        patch = callback(deepcopy(self.state))
        if patch:
            self.state.update(deepcopy(patch))
        return patch


class Compute:
    def __init__(self, clock):
        self.clock = clock
        self.vm = {'id': '12345', 'status': 'TERMINATED'}
        self.delivery_count = 0
        self.pings = 0
        self.broker_epoch = BROKER
        self.report_ready = True
        self.report_age = 0
        self.enabled = True
        self.power = []

    def instances(self):
        return self

    def get(self, **kwargs):
        return Mock(execute=lambda: deepcopy(self.vm))

    def getGuestAttributes(self, **kwargs):
        assert kwargs['queryPath'] == 'agoge-mqtt/status'
        if not self.enabled:
            return Mock(execute=lambda: {})
        value = {'boot_id': BOOT, 'broker_epoch': self.broker_epoch,
                 'broker_ready': self.report_ready, 'delivered_messages': self.delivery_count,
                 'refreshed_at': int(self.clock()) - self.report_age, 'test_pings': self.pings}
        report = {'namespace': 'agoge-mqtt', 'key': 'status', 'value': json.dumps(value)}
        return Mock(execute=lambda: {'queryValue': {'items': [report]}})

    def start(self, **kwargs):
        self.power.append('start')
        self.vm.update(status='RUNNING', lastStartTimestamp=self.timestamp())
        return Mock()

    def stop(self, **kwargs):
        self.power.append('stop')
        self.vm.update(status='TERMINATED')
        return Mock()

    def timestamp(self):
        return datetime.fromtimestamp(self.clock(), tz=timezone.utc).isoformat()


@pytest.fixture
def service():
    now = [1000]
    clock = lambda: now[0]

    def sleep(seconds):
        now[0] += seconds

    api = Compute(clock)
    target = Target('mqtt', 'agoge-shared-resources', 'us-central1-a', 'cci-broker-test')
    machine = BrokerMachine(target, '12345', api, clock, sleep)
    registry = Registry()
    broker = BrokerController({PROJECT: CALLER}, registry, machine, clock)
    return broker, api, registry.state, now


def test_mqtt_start_then_shutdown_requires_idle_delivery_not_idle_connections(service):
    broker, api, state, now = service
    data = {'project': PROJECT, 'session_id': SESSION, 'expires_at': 10000}
    assert broker.status(CALLER, data) == {'vm_status': 'TERMINATED', 'broker_ready': False}
    assert broker.acquire(CALLER, data) == {'vm_status': 'RUNNING', 'broker_ready': True}
    assert api.power == ['start']

    now[0] += IDLE_SECONDS - 1
    api.delivery_count += 1
    broker.reconcile()
    assert state['mqtt_idle']['last_activity_at'] == now[0]
    now[0] += IDLE_SECONDS - 1
    api.pings += 10
    broker.reconcile()
    assert api.power == ['start']
    now[0] += 1
    api.pings += 10
    broker.reconcile()
    assert api.power == ['start', 'stop']

    broker.reconcile()
    assert broker.status(CALLER, data) == {'vm_status': 'TERMINATED', 'broker_ready': False}
    assert api.power == ['start', 'stop']
    broker.acquire(CALLER, data)
    assert api.power == ['start', 'stop', 'start']


@pytest.mark.parametrize('change', [
    {'enabled': False}, {'report_age': 61}, {'report_ready': False}, {'delivery_count': -1},
    {'broker_epoch': 'invalid'},
])
def test_missing_stale_or_malformed_telemetry_leaves_mqtt_running(service, change):
    broker, api, state, now = service
    api.vm['status'] = 'RUNNING'
    broker.reconcile()
    previous = deepcopy(state['mqtt_idle'])
    now[0] += IDLE_SECONDS + 180
    for name, value in change.items():
        setattr(api, name, value)
    broker.reconcile()
    assert state['mqtt_idle'] == previous
    assert not api.power


def test_broker_restart_on_same_vm_resets_idle_window(service):
    broker, api, state, now = service
    api.vm['status'] = 'RUNNING'
    broker.reconcile()
    now[0] += IDLE_SECONDS
    api.broker_epoch = '68ea6255-616d-4f4f-a6ed-b0be729bd16d'
    broker.reconcile()
    assert state['mqtt_idle']['last_activity_at'] == now[0]
    assert not api.power
    now[0] += IDLE_SECONDS
    broker.reconcile()
    assert api.power == ['stop']


def test_new_delivery_just_before_stop_cancels_shutdown(service, monkeypatch):
    broker, api, state, now = service
    api.vm['status'] = 'RUNNING'
    broker.reconcile()
    now[0] += IDLE_SECONDS
    report = api.getGuestAttributes
    samples = []

    def delivery(**kwargs):
        if samples:
            api.delivery_count += 1
        samples.append(now[0])
        return report(**kwargs)

    monkeypatch.setattr(api, 'getGuestAttributes', delivery)
    broker.reconcile()
    assert len(samples) == 2
    assert not api.power


def test_mqtt_maintenance_transition_and_replacement_prevent_power_changes(service):
    broker, api, state, now = service
    data = {'project': PROJECT, 'session_id': SESSION, 'expires_at': 10000}
    state['owner_sub'] = 'maintainer'
    with pytest.raises(Conflict, match='maintenance'):
        broker.acquire(CALLER, data)
    broker.reconcile()
    assert not api.power

    del state['owner_sub']
    state['mqtt_busy_until'] = now[0] + 1
    with pytest.raises(Busy):
        broker.acquire(CALLER, data)
    now[0] += 2
    api.vm['id'] = 'replaced'
    with pytest.raises(Unavailable, match='replaced'):
        broker.acquire(CALLER, data)
    assert not api.power and state['mqtt_busy_until'] == 0


def test_mqtt_signed_service_identity_is_tied_to_enrolled_tenant(service, monkeypatch):
    broker, api, _, _ = service
    monkeypatch.setenv('AGOGE_HUB_AUDIENCE', 'https://controller')
    monkeypatch.setattr(controller, 'mqtt_controller', lambda: broker)
    token = {'email': CALLER, 'email_verified': True}
    verifier = Mock(return_value=token)
    monkeypatch.setattr(controller.id_token, 'verify_oauth2_token', verifier)
    web = controller.app.test_client()
    data = {'project': PROJECT, 'session_id': SESSION, 'expires_at': 10000}
    assert web.post('/mqtt/acquire', json=data).status_code == 403
    headers = {'X-Agoge-Identity': 'signed'}
    assert web.post('/mqtt/acquire', headers=headers, json=dict(data, project='another-project')).status_code == 403
    assert web.post('/mqtt/acquire', headers=headers, json=dict(data, session_id='../secret')).status_code == 400
    assert web.post('/mqtt/status', headers=headers, json={'project': PROJECT}).status_code == 200
    assert not api.power
    assert web.post('/mqtt/acquire', headers=headers, json=data).get_json() == {
        'ok': True, 'status': {'vm_status': 'RUNNING', 'broker_ready': True},
    }
    assert verifier.call_args.kwargs['audience'] == 'https://controller'
    assert api.power == ['start']


def test_scheduler_reconciles_both_brokers_despite_one_outage(monkeypatch):
    monkeypatch.setenv('AGOGE_HUB_SCHEDULER', 'scheduler@example.com')
    wireguard = Mock()
    wireguard.run.side_effect = Unavailable()
    mqtt = Mock()
    monkeypatch.setattr(controller, 'identity', lambda: 'scheduler@example.com')
    monkeypatch.setattr(controller, 'controller', lambda: wireguard)
    monkeypatch.setattr(controller, 'mqtt_controller', lambda: mqtt)
    web = controller.app.test_client()
    assert web.post('/reconcile').status_code == 503
    wireguard.run.assert_called_once_with('reconcile', 'scheduler@example.com', {})
    mqtt.reconcile.assert_called_once_with()
