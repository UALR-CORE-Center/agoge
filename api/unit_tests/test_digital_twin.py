from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common.constants.database import DbCollections
from common.constants.states import UnitStates
from common.exceptions import BadRequest, Conflict, NotFound, NotReady, RateLimitExceeded, Unauthorized
from common.services.wireguard_endpoint import WireGuardEndpointRegistry
from common.services.wireguard_hub import DigitalTwinPhysicalLab
from common.tests.test_wireguard_endpoint_registry import _FakeDatabase
from core import digital_twin as twin_core, mqtt_hub
from core.digital_twin import DigitalTwinCreate, DigitalTwinHeadsetReport, DigitalTwins
from core.digital_twin_broker import DigitalTwinBroker
from core.mqtt_hub import MqttPowerStatus
from dependencies import get_cloud_env, teacher_required
from routers import digital_twin


PROJECT = {
    'project': 'agoge-class-a',
    'wireguard_dns_prefix': 'wg',
    'wireguard_dns_suffix': 'vpn.agoge.example.edu',
    'parent_dns_suffix': 'agoge.example.edu',
}
TEACHER = SimpleNamespace(uid='teacher-a', email='teacher-a@example.org', is_admin=False)
OTHER_TEACHER = SimpleNamespace(uid='teacher-b', email='teacher-b@example.org', is_admin=False)
UNIT_ID = 'abcdefghij'
PHYSICAL_LAB = DigitalTwinPhysicalLab(id='factory', name='Factory lab', mqtt_topic_id='90042')


@pytest.fixture
def cluster():
    db = _FakeDatabase()
    db.collections[DbCollections.DIGITAL_TWIN_SESSION.value] = {}
    db.collections[DbCollections.UNIT.value] = {}
    now = [1_000_000.0]
    broker = Mock(
        broker_url='mqtts://broker.example.org:8883',
        subscriber_url='wss://broker.example.org/mqtt',
    )
    broker.credentials.side_effect = lambda session_id, role: SimpleNamespace(
        username=f'{session_id}-{role}', password=f'test-{role}',
    )
    broker.receipt_token.side_effect = DigitalTwinBroker(
        broker.broker_url, 'admin', 'test-password', 'k' * 32,
    ).receipt_token
    service = DigitalTwins(PROJECT, db=db, broker=broker, clock=lambda: now[0])
    wireguard = WireGuardEndpointRegistry(PROJECT, db=db, timestamp_factory=lambda: now[0])
    return SimpleNamespace(db=db, now=now, broker=broker, service=service, wireguard=wireguard)


def test_standalone_reuses_wireguard_pool_without_allocating_unit_or_gateway(cluster, monkeypatch):
    # Start on an occupied WireGuard number; both allocators must skip each other's claims.
    monkeypatch.setattr(cluster.service.numbers, 'random_start', lambda: 10000)
    endpoint = cluster.wireguard.allocate(UNIT_ID, f'{UNIT_ID}-wireguard')
    session = cluster.service.create(DigitalTwinCreate(
        name='Factory display', viewer_emails=['viewer@example.org'],
    ), TEACHER)
    second_gateway = cluster.wireguard.allocate('zyxwvutsrq', 'zyxwvutsrq-wireguard')

    assert [endpoint.id, session.connection_id, second_gateway.id] == ['10000', '10001', '10002']
    # Older instructor forms can still send their saved viewer list.
    assert session.viewer_emails == []
    assert session.unit_id is None
    assert session.topic_root == f"agoge/twin/{PROJECT['project']}/{session.id}"
    assert session.status == 'active'
    assert cluster.db.collections[DbCollections.UNIT.value] == {}
    assert set(cluster.db.records) == {'10000', '10002'}
    cluster.broker.provision.assert_called_once_with(session.id, session.topic_root)

    assert cluster.service.list(OTHER_TEACHER) == []
    assert 'password' not in cluster.service.list(TEACHER)[0].model_dump()
    with pytest.raises(Unauthorized):
        cluster.service.publisher(session.id, OTHER_TEACHER)
    with pytest.raises(NotFound):
        cluster.service.join(endpoint.id)

    publisher = cluster.service.publisher(session.id, TEACHER)
    subscriber = cluster.service.join(session.connection_id)
    assert publisher.topic_root == subscriber.topic_root == session.topic_root
    assert publisher.username != subscriber.username
    assert publisher.broker_url.startswith('mqtts:')
    assert subscriber.broker_url.startswith('wss:')


def test_standalone_code_wraps_and_continues_after_a_full_transaction_window(cluster, monkeypatch):
    monkeypatch.setattr(cluster.service.numbers, 'random_start', lambda: 89999)
    monkeypatch.setattr(twin_core, 'NUMBER_SCAN_SIZE', 2)
    cluster.service.numbers.twin_claim('89999').create({'session_id': 'already-active'})
    cluster.wireguard.allocate(UNIT_ID, f'{UNIT_ID}-wireguard')
    session = cluster.service.create(DigitalTwinCreate(name='Twin'), TEACHER)
    assert session.connection_id == '10001'


def test_wireguard_rejects_explicit_candidate_already_held_by_twin(cluster):
    twin = cluster.service.create(DigitalTwinCreate(name='Twin'), TEACHER)
    candidates = iter([twin.connection_id, '30000'])
    registry = WireGuardEndpointRegistry(
        PROJECT, db=cluster.db, peer_id_factory=lambda: next(candidates),
    )
    assert registry.allocate(UNIT_ID, f'{UNIT_ID}-wireguard').id == '30000'


def test_hybrid_checks_unit_ownership_and_reuses_existing_id(cluster):
    endpoint = cluster.wireguard.allocate(UNIT_ID, f'{UNIT_ID}-wireguard')
    cluster.db.collections[DbCollections.UNIT.value][UNIT_ID] = {
        'id': UNIT_ID, 'state': UnitStates.READY.value, 'instructor_id': [TEACHER.email],
        'wireguard_endpoint': {'id': endpoint.id},
        'workspace_settings': {'expires': cluster.now[0] + 1200},
    }
    data = DigitalTwinCreate(name='Hybrid', unit_id=UNIT_ID, duration_hours=12)
    with pytest.raises(Unauthorized):
        cluster.service.create(data, OTHER_TEACHER)

    session = cluster.service.create(data, TEACHER)
    with pytest.raises(Conflict):
        cluster.service.create(data, TEACHER)

    assert session.connection_id == endpoint.id
    assert session.expires_at.timestamp() == cluster.now[0] + 1200
    cluster.service.end(session.id, TEACHER)
    replacement = cluster.service.create(data, TEACHER)
    assert replacement.connection_id == endpoint.id
    assert replacement.topic_root != session.topic_root
    assert cluster.wireguard.get(endpoint.id).status == 'reserved'


def test_physical_lab_reuses_headset_code_and_keeps_viewers_session_scoped(cluster, monkeypatch):
    monkeypatch.setattr(cluster.service.hub, 'list_digital_twin_labs', lambda: [PHYSICAL_LAB])
    request = DigitalTwinCreate(name='Factory demo', physical_lab_id=PHYSICAL_LAB.id, request_id='d' * 32)
    with pytest.raises(NotFound):
        cluster.service.create(request.model_copy(update={'physical_lab_id': 'other'}), TEACHER)
    with pytest.raises(NotFound):
        cluster.service.join(PHYSICAL_LAB.mqtt_topic_id)

    session = cluster.service.create(request, TEACHER)
    assert session.physical_lab_name == PHYSICAL_LAB.name
    assert session.physical_lab_id == PHYSICAL_LAB.id
    assert session.connection_id == PHYSICAL_LAB.mqtt_topic_id
    assert session.topic_root == 'agoge/twin/physical/90042'
    assert cluster.service.create(request, TEACHER) == session
    with pytest.raises(Conflict, match='already in use'):
        cluster.service.create(request, OTHER_TEACHER)
    with pytest.raises(BadRequest, match='permanent publisher'):
        cluster.service.publisher(session.id, TEACHER)

    viewer = cluster.service.join(session.connection_id, 'a' * 32)
    assert viewer.topic_root == session.topic_root
    assert viewer.username.endswith('-subscriber')
    assert viewer.client_id != cluster.service.join(session.connection_id, 'b' * 32).client_id
    cluster.broker.connection_counts.return_value = (1, 2)
    cluster.broker.sample_telemetry.return_value = True
    assert cluster.service.monitor(session.id, TEACHER).publisher_connected
    cluster.broker.connection_counts.assert_called_once_with(session.id, physical_topic_id='90042')

    cluster.service.end(session.id, TEACHER)
    cluster.broker.revoke.assert_called_once_with(session.id, viewers_only=True)
    with pytest.raises(NotFound):
        cluster.service.join(session.connection_id)
    replacement = cluster.service.create(request.model_copy(update={'request_id': 'e' * 32}), TEACHER)
    assert replacement.connection_id == session.connection_id
    assert replacement.topic_root == session.topic_root
    assert cluster.service.join(replacement.connection_id).username != viewer.username


def test_hybrid_physical_twin_uses_separate_wireguard_endpoint_and_cleans_up(cluster, monkeypatch):
    monkeypatch.setattr(cluster.service.hub, 'list_digital_twin_labs', lambda: [PHYSICAL_LAB])
    endpoint = cluster.wireguard.allocate(UNIT_ID, f'{UNIT_ID}-wireguard')
    unit = {
        'id': UNIT_ID, 'state': UnitStates.READY.value, 'instructor_id': [TEACHER.email],
        'wireguard_endpoint': {'id': endpoint.id},
        'workspace_settings': {'expires': cluster.now[0] + 1200},
    }
    cluster.db.collections[DbCollections.UNIT.value][UNIT_ID] = unit
    request = DigitalTwinCreate(name='Hybrid', unit_id=UNIT_ID, physical_lab_id=PHYSICAL_LAB.id)
    with pytest.raises(Unauthorized):
        cluster.service.create(request, OTHER_TEACHER)

    session = cluster.service.create(request, TEACHER)
    assert session.connection_id != endpoint.id
    assert session.expires_at.timestamp() == cluster.now[0] + 1200
    assert cluster.service.join(session.connection_id).topic_root == session.topic_root
    with pytest.raises(NotFound):
        cluster.service.join(endpoint.id)
    with pytest.raises(Conflict, match='already has a digital twin'):
        cluster.service.create(request.model_copy(update={'physical_lab_id': None}), TEACHER)

    unit['state'] = UnitStates.DELETED.value
    with pytest.raises(NotFound):
        cluster.service.join(session.connection_id)
    assert cluster.service.cleanup() == {'revoked': 1, 'pending': 0, 'failed': 0}
    unit['state'] = UnitStates.READY.value
    legacy = cluster.service.create(request.model_copy(update={'physical_lab_id': None}), TEACHER)
    assert legacy.connection_id == endpoint.id


def test_managed_physical_lab_waits_for_broker_and_keeps_public_joins_read_only(cluster, monkeypatch):
    monkeypatch.setattr(cluster.service.hub, 'list_digital_twin_labs', lambda: [PHYSICAL_LAB])
    mqtt = cluster.service.mqtt_hub = Mock()
    ready = MqttPowerStatus(vm_status='RUNNING', broker_ready=True)
    mqtt.acquire.return_value = ready
    calls = Mock()
    calls.attach_mock(mqtt.acquire, 'acquire')
    calls.attach_mock(cluster.broker.provision, 'provision')

    session = cluster.service.create(DigitalTwinCreate(name='Factory', physical_lab_id=PHYSICAL_LAB.id), TEACHER)
    assert [call[0] for call in calls.mock_calls] == ['acquire', 'provision']
    mqtt.acquire.assert_called_once_with(session.id, session.expires_at.timestamp())
    cluster.broker.provision.assert_called_once_with(session.id, 'agoge/twin/physical/90042')

    with pytest.raises(NotFound):
        cluster.service.join('99999')
    mqtt.status.assert_not_called()
    mqtt.status.return_value = MqttPowerStatus(vm_status='TERMINATED')
    with pytest.raises(NotReady, match='Ask your instructor'):
        cluster.service.join(session.connection_id)
    cluster.broker.credentials.assert_not_called()
    mqtt.status.return_value = ready
    assert cluster.service.join(session.connection_id).topic_root == session.topic_root
    assert mqtt.acquire.call_count == 1


def test_managed_cleanup_only_wakes_for_possible_persisted_credentials(cluster):
    mqtt = cluster.service.mqtt_hub = Mock()
    request = DigitalTwinCreate(name='Never reached MQTT', duration_hours=1)
    mqtt.acquire.side_effect = NotReady('Waiting for MQTT')
    with pytest.raises(NotReady, match='Waiting for MQTT'):
        cluster.service.create(request, TEACHER)
    cluster.broker.provision.assert_not_called()
    mqtt.acquire.reset_mock(side_effect=True)
    cluster.now[0] += 3601
    assert cluster.service.cleanup() == {'revoked': 1, 'pending': 0, 'failed': 0}
    mqtt.acquire.assert_not_called()
    cluster.broker.revoke.assert_not_called()

    # Even an interrupted DynSec request may have created accounts to revoke.
    cluster.broker.provision.side_effect = NotReady('MQTT interrupted')
    with pytest.raises(NotReady, match='MQTT interrupted'):
        cluster.service.create(request, TEACHER)
    cluster.broker.provision.side_effect = None
    existing = cluster.service.create(request, TEACHER)
    del cluster.db.collections[DbCollections.DIGITAL_TWIN_SESSION.value][existing.id]['broker_provisioning_attempted']
    cluster.now[0] += 3601
    mqtt.acquire.reset_mock()
    assert cluster.service.cleanup() == {'revoked': 2, 'pending': 0, 'failed': 0}
    mqtt.acquire.assert_called_once()
    assert cluster.broker.revoke.call_count == 2


def test_retry_does_not_provision_after_session_expires_during_broker_start(cluster):
    mqtt = cluster.service.mqtt_hub = Mock()
    cluster.broker.provision.side_effect = NotReady('MQTT interrupted')
    with pytest.raises(NotReady, match='MQTT interrupted'):
        cluster.service.create(DigitalTwinCreate(name='Retry', duration_hours=1), TEACHER)
    session, = cluster.service.list(TEACHER)
    cluster.broker.provision.reset_mock(side_effect=True)

    def wait_past_expiry(*_):
        cluster.now[0] += 3601
        return MqttPowerStatus(vm_status='RUNNING', broker_ready=True)

    mqtt.acquire.side_effect = wait_past_expiry
    with pytest.raises(Conflict, match='expired while connecting'):
        cluster.service.retry(session.id, TEACHER)
    cluster.broker.provision.assert_not_called()


def test_broker_power_routes_require_instructor_and_work_without_active_sessions(cluster, monkeypatch):
    app = FastAPI()
    app.include_router(digital_twin.digital_twin_router)
    app.dependency_overrides[get_cloud_env] = lambda: PROJECT
    monkeypatch.setattr(digital_twin, 'DigitalTwins', lambda _, **kwargs: cluster.service)
    client = TestClient(app)
    status_path = '/digital-twins/broker/'
    start_path = status_path + 'start/'

    assert client.get(status_path).status_code in (401, 403)
    assert client.post(start_path).status_code in (401, 403)
    app.dependency_overrides[teacher_required] = lambda: TEACHER
    assert client.get(status_path).json()['data'] == {'power': None}
    assert client.post(start_path).status_code == 503

    mqtt = cluster.service.mqtt_hub = Mock()
    mqtt.status.return_value = MqttPowerStatus(vm_status='TERMINATED')
    status = client.get(status_path)
    assert status.headers['cache-control'] == 'no-store'
    assert status.json()['data']['power'] == {'vm_status': 'TERMINATED', 'broker_ready': False}
    mqtt.acquire.assert_not_called()
    mqtt.acquire.return_value = MqttPowerStatus(vm_status='RUNNING', broker_ready=True)
    assert client.post(start_path).json()['data'] == {'vm_status': 'RUNNING', 'broker_ready': True}
    assert mqtt.acquire.call_args.args[1] == cluster.now[0] + 3600
    mqtt.status.return_value = mqtt.acquire.return_value
    assert client.post(start_path).json()['data']['broker_ready'] is True
    mqtt.acquire.assert_called_once()
    assert cluster.service.list(TEACHER) == []


def test_managed_broker_only_sends_credentials_to_the_private_controller(cluster, monkeypatch):
    token = Mock(return_value='signed-service-id-token')
    post = Mock()
    monkeypatch.setattr(mqtt_hub.id_token, 'fetch_id_token', token)
    monkeypatch.setattr(mqtt_hub.requests, 'post', post)
    settings = cluster.db.db.collection(DbCollections.ADMIN_INFO.value)
    config = {mqtt_hub.MQTT_HUB_DOCUMENT: {'controller_url': 'https://unapproved.example.org'}}
    settings.records.update(config)
    with pytest.raises(NotReady, match='configuration'):
        cluster.service.mqtt_hub.acquire('a' * 32, cluster.now[0] + 60)
    token.assert_not_called()
    post.assert_not_called()

    url = 'https://agoge-hub-controller-123456.us-central1.run.app'
    config[mqtt_hub.MQTT_HUB_DOCUMENT]['controller_url'] = url
    post.return_value = Mock(status_code=200, json=lambda: {
        'ok': True, 'status': {'vm_status': 'RUNNING', 'broker_ready': True},
    })
    hub = cluster.service.mqtt_hub
    assert hub.status().broker_ready
    token.assert_called_once()
    assert token.call_args.args[1] == url
    post.assert_called_once_with(
        f'{url}/mqtt/status', json={'project': PROJECT['project']},
        headers={'Authorization': 'Bearer signed-service-id-token', 'X-Agoge-Identity': 'signed-service-id-token'},
        allow_redirects=False, timeout=(3, 7),
    )
    post.return_value.status_code = 302
    with pytest.raises(NotReady):
        hub.acquire('a' * 32, cluster.now[0] + 60)


def test_physical_lab_id_cannot_shadow_legacy_wireguard_endpoint(cluster, monkeypatch):
    monkeypatch.setattr(cluster.service.hub, 'list_digital_twin_labs', lambda: [PHYSICAL_LAB])
    legacy_registry = WireGuardEndpointRegistry(PROJECT, db=cluster.db, peer_id_factory=lambda: '90042')
    legacy_registry.allocate(UNIT_ID, f'{UNIT_ID}-wireguard')
    with pytest.raises(Conflict, match='existing WireGuard endpoint'):
        cluster.service.create(DigitalTwinCreate(name='Factory demo', physical_lab_id=PHYSICAL_LAB.id), TEACHER)
    assert legacy_registry.get('90042').id == '90042'


def test_request_retry_and_failed_revocation_are_recoverable(cluster):
    data = DigitalTwinCreate(name='Factory display', request_id='d' * 32)
    cluster.broker.provision.side_effect = NotReady('Broker unavailable')
    with pytest.raises(NotReady):
        cluster.service.create(data, TEACHER)
    session, = cluster.service.list(TEACHER)
    assert session.status == 'provisioning'

    cluster.broker.provision.side_effect = None
    retry = cluster.service.create(data, TEACHER)
    assert retry.id == session.id and retry.status == 'active'
    assert cluster.service.create(data, TEACHER) == retry
    assert cluster.broker.provision.call_count == 2
    cluster.broker.revoke.side_effect = NotReady('Broker unavailable')
    with pytest.raises(NotReady):
        cluster.service.end(session.id, TEACHER)

    assert cluster.service.list(TEACHER)[0].status == 'ending'
    with pytest.raises(NotFound):
        cluster.service.join(session.connection_id)
    with pytest.raises(Conflict):
        cluster.service.retry(session.id, TEACHER)

    cluster.broker.revoke.side_effect = None
    assert cluster.service.cleanup() == {'revoked': 1, 'pending': 0, 'failed': 0}
    assert cluster.service.list(TEACHER) == []
    with pytest.raises(Conflict):
        cluster.service.create(data, TEACHER)


def test_idempotent_session_uses_a_distinct_broker_identity_per_site(cluster, monkeypatch):
    # Different sites may legitimately draw the same code.
    monkeypatch.setattr('common.services.lab_connection_number.secrets.randbelow', lambda size: 43210)
    data = DigitalTwinCreate(name='Factory display', request_id='d' * 32)
    first = cluster.service.create(data, TEACHER)
    other_site = DigitalTwins(
        {**PROJECT, 'project': 'agoge-class-b'}, db=_FakeDatabase(), broker=cluster.broker,
    )
    second = other_site.create(data, TEACHER)
    assert first.connection_id == second.connection_id == '53210'
    assert first.id != second.id
    assert first.topic_root != second.topic_root


def test_preexisting_session_joins_by_code_and_instructor_can_retry_without_its_old_roster(cluster):
    request = DigitalTwinCreate(name='Already running', request_id='d' * 32)
    session = cluster.service.create(request, TEACHER)
    stored = cluster.db.collections[DbCollections.DIGITAL_TWIN_SESSION.value][session.id]
    stored['viewer_emails'] = ['former-viewer@example.org']

    assert cluster.service.join(session.connection_id).topic_root == session.topic_root
    assert cluster.service.create(request, TEACHER).id == session.id


def test_new_session_rejects_a_broker_configuration_changed_during_start(cluster):
    cluster.service.settings = Mock()
    cluster.service.settings.read.return_value = {'revision': 'new-settings'}
    cluster.broker.settings_revision = 'old-settings'

    with pytest.raises(Conflict, match='Digital twin settings changed'):
        cluster.service.create(DigitalTwinCreate(name='Twin'), TEACHER)

    assert cluster.service.list(TEACHER) == []
    cluster.broker.provision.assert_not_called()


def test_broker_url_change_leaves_session_pending_revocation(cluster):
    session = cluster.service.create(DigitalTwinCreate(name='Twin'), TEACHER)
    original_url = cluster.broker.broker_url
    cluster.broker.broker_url = 'mqtts://different.example.org:8883'
    with pytest.raises(NotReady):
        cluster.service.publisher(session.id, TEACHER)
    with pytest.raises(NotReady):
        cluster.service.end(session.id, TEACHER)
    cluster.broker.revoke.assert_not_called()
    assert cluster.service.list(TEACHER)[0].status == 'ending'

    cluster.broker.broker_url = original_url
    assert cluster.service.cleanup() == {'revoked': 1, 'pending': 0, 'failed': 0}


def test_expired_session_rejects_credentials_and_is_revoked_by_cleanup(cluster):
    session = cluster.service.create(DigitalTwinCreate(name='Expired', duration_hours=1), TEACHER)
    cluster.now[0] = session.expires_at.timestamp()

    with pytest.raises(NotFound):
        cluster.service.publisher(session.id, TEACHER)
    with pytest.raises(NotFound):
        cluster.service.join(session.connection_id)
    assert cluster.service.cleanup() == {'revoked': 1, 'pending': 0, 'failed': 0}
    cluster.broker.revoke.assert_called_once_with(session.id)


def test_monitor_reports_connection_counts_and_only_persists_observed_telemetry_time(cluster):
    session = cluster.service.create(DigitalTwinCreate(name='Twin'), TEACHER)
    cluster.broker.connection_counts.return_value = (1, 2)
    cluster.broker.sample_telemetry.return_value = True
    with pytest.raises(Unauthorized):
        cluster.service.monitor(session.id, OTHER_TEACHER)
    cluster.broker.connection_counts.assert_not_called()
    cluster.broker.sample_telemetry.assert_not_called()

    active = cluster.service.monitor(session.id, TEACHER)
    assert active.broker_status == 'reachable'
    assert active.telemetry_status == 'available'
    assert active.publisher_connected is True
    assert active.headset_count == 2
    assert active.last_published_at.timestamp() == cluster.now[0]
    assert active.last_received_at is None
    assert active.headsets == []
    assert 'password' not in active.model_dump()

    cluster.now[0] += 15
    cluster.broker.connection_counts.side_effect = NotReady('Broker unavailable')
    offline = cluster.service.monitor(session.id, TEACHER)
    assert offline.broker_status == 'unavailable'
    assert offline.telemetry_status == 'unavailable'
    assert offline.publisher_connected is None
    assert offline.headset_count is None
    assert offline.last_published_at == active.last_published_at
    cluster.broker.sample_telemetry.assert_called_once_with(session.id, session.topic_root)


def test_monitor_upgrades_older_session_under_broker_operation_lease(cluster):
    session = cluster.service.create(DigitalTwinCreate(name='Twin'), TEACHER)
    record = cluster.db.collections[DbCollections.DIGITAL_TWIN_SESSION.value][session.id]
    del record['observer_ready']
    cluster.broker.connection_counts.return_value = (None, None)
    cluster.broker.provision_observer.side_effect = NotReady('Broker unavailable')

    failed = cluster.service.monitor(session.id, TEACHER)
    assert failed.broker_status == 'reachable'
    assert failed.telemetry_status == 'unavailable'
    assert failed.headset_count is None
    assert not record.get('observer_ready')
    assert record['operation_token'] is None

    cluster.broker.provision_observer.side_effect = None
    cluster.broker.sample_telemetry.return_value = False
    ready = cluster.service.monitor(session.id, TEACHER)
    assert ready.telemetry_status == 'available'
    assert ready.last_published_at is None
    assert record['observer_ready'] is True
    cluster.service.monitor(session.id, TEACHER)
    assert cluster.broker.provision_observer.call_count == 2


def test_headset_heartbeat_is_independent_of_actual_telemetry_receipt(cluster):
    session = cluster.service.create(DigitalTwinCreate(
        name='Twin', viewer_emails=['one@example.org', 'two@example.org'],
    ), TEACHER)
    cluster.broker.connection_counts.return_value = (1, 2)
    cluster.broker.sample_telemetry.return_value = False
    now = cluster.now[0]
    device_id = 'e' * 32
    credentials = cluster.service.join(session.connection_id, device_id)
    other = cluster.service.join(session.connection_id, 'f' * 32)
    assert cluster.service.join(session.connection_id, device_id).client_id == credentials.client_id
    assert other.receipt_token != credentials.receipt_token
    assert other.client_id != credentials.client_id
    assert credentials.session_id == session.id

    def report(state):
        cluster.service.report_headset(
            session.id, credentials.receipt_token, DigitalTwinHeadsetReport(state=state, device_id=device_id),
        )
        monitor = cluster.service.monitor(session.id, TEACHER)
        headset, = monitor.headsets
        assert headset.client_id == credentials.client_id
        assert monitor.last_received_at == headset.last_received_at
        return headset

    headset = report('connected')
    assert headset.status == 'connected'
    assert headset.last_received_at is None
    assert report('received').last_received_at.timestamp() == now
    cluster.now[0] += 1
    assert report('received').last_received_at.timestamp() == now
    cluster.now[0] += 15
    headset = report('connected')
    assert headset.status == 'receiving'
    assert headset.last_received_at.timestamp() == now
    assert headset.last_reported_at.timestamp() == now + 16
    cluster.now[0] += 30
    assert report('connected').status == 'connected'
    cluster.now[0] += 46
    assert cluster.service.monitor(session.id, TEACHER).headsets[0].status == 'quiet'
    assert report('disconnected').status == 'disconnected'


def test_headset_admission_bounds_session_and_preserves_last_receipt(cluster, monkeypatch):
    monkeypatch.setattr(twin_core, 'MAX_MONITORED_HEADSETS', 1)
    session = cluster.service.create(DigitalTwinCreate(name='Twin'), TEACHER)
    cluster.broker.connection_counts.return_value = (0, 0)
    cluster.broker.sample_telemetry.return_value = False
    first = DigitalTwinHeadsetReport(device_id='a' * 32)
    replacement = DigitalTwinHeadsetReport(device_id='b' * 32, state='connected')
    first_token = cluster.service.join(session.connection_id, first.device_id).receipt_token
    other_token = cluster.service.join(session.connection_id, replacement.device_id).receipt_token
    cluster.service.report_headset(session.id, first_token, first)
    with pytest.raises(Conflict):
        cluster.service.report_headset(session.id, other_token, replacement)

    monitor = cluster.service.monitor(session.id, TEACHER)
    assert len(monitor.headsets) == 1
    assert monitor.last_received_at.timestamp() == cluster.now[0]
    cluster.now[0] += 46
    cluster.service.report_headset(session.id, other_token, replacement)
    updated = cluster.service.monitor(session.id, TEACHER)
    assert len(updated.headsets) == 1
    assert updated.headsets[0].last_received_at is None
    assert updated.last_received_at == monitor.last_received_at


def test_receipt_token_is_bound_to_site_session_and_device_until_session_ends(cluster):
    session = cluster.service.create(DigitalTwinCreate(name='Factory'), TEACHER)
    other = cluster.service.create(DigitalTwinCreate(name='Simulator'), TEACHER)
    device = 'c' * 32
    report = DigitalTwinHeadsetReport(device_id=device)
    token = cluster.service.join(session.connection_id, device).receipt_token
    wrong_tokens = [
        cluster.service.join(other.connection_id, device).receipt_token,
        cluster.service.join(session.connection_id, 'd' * 32).receipt_token,
        cluster.broker.receipt_token('other-site', session.id, device),
        cluster.service.join(session.connection_id).password,
    ]
    for wrong_token in wrong_tokens:
        with pytest.raises(Unauthorized):
            cluster.service.report_headset(session.id, wrong_token, report)
    record = cluster.db.collections[DbCollections.DIGITAL_TWIN_SESSION.value][session.id]
    assert 'headset_reports' not in record
    cluster.service.report_headset(session.id, token, report)
    assert token not in str(record)
    cluster.service.end(session.id, TEACHER)
    with pytest.raises(NotFound):
        cluster.service.report_headset(session.id, token, report)


def test_invalid_public_lookup_does_not_load_mqtt_secrets(cluster, monkeypatch):
    service = DigitalTwins(PROJECT, db=cluster.db, clock=lambda: cluster.now[0], defer_broker=True)
    load = Mock()
    monkeypatch.setattr(DigitalTwinBroker, 'from_project', load)
    with pytest.raises(NotFound):
        service.join('10042')
    with pytest.raises(NotFound):
        service.report_headset('d' * 32, 'a' * 64, DigitalTwinHeadsetReport(device_id='e' * 32))
    load.assert_not_called()


def test_rate_limited_code_join_returns_retry_after_without_credentials(cluster, monkeypatch):
    app = FastAPI()
    app.include_router(digital_twin.digital_twin_router)
    app.dependency_overrides[get_cloud_env] = lambda: PROJECT
    monkeypatch.setattr(digital_twin, 'DigitalTwins', lambda _, **kwargs: cluster.service)
    monkeypatch.setattr(twin_core, 'lookup_connection', Mock(side_effect=RateLimitExceeded('Try again later')))

    response = TestClient(app).post('/digital-twins/join/', json={'connection_id': '10042'})
    assert response.status_code == 429
    assert response.headers['retry-after'] == '60'
    assert response.headers['cache-control'] == 'no-store'
    assert 'data' not in response.json()


def test_api_code_only_join_returns_only_subscriber_access(cluster, monkeypatch):
    app = FastAPI()
    app.include_router(digital_twin.digital_twin_router)
    app.dependency_overrides[get_cloud_env] = lambda: PROJECT
    client = TestClient(app)
    probe = Mock(return_value=cluster.service)
    monkeypatch.setattr(digital_twin, 'DigitalTwins', probe)

    assert client.get('/digital-twins/').status_code in (401, 403)
    assert client.get('/digital-twins/config/').status_code in (401, 403)
    assert client.get('/digital-twins/physical-labs/').status_code in (401, 403)

    app.dependency_overrides[teacher_required] = lambda: TEACHER
    monkeypatch.setattr(cluster.service.hub, 'list_digital_twin_labs', lambda: [PHYSICAL_LAB])
    catalog = client.get('/digital-twins/physical-labs/')
    assert catalog.json()['data'] == [PHYSICAL_LAB.model_dump()]
    assert catalog.headers['cache-control'] == 'no-store'
    probe.side_effect = NotReady('The broker is disabled')
    assert client.get('/digital-twins/config/').json()['data'] == {'enabled': False}
    probe.side_effect = None
    assert client.get('/digital-twins/config/').json()['data'] == {'enabled': True}
    response = client.post('/digital-twins/', json={
        'name': 'Factory', 'viewer_emails': ['viewer@example.org'],
    })
    assert response.status_code == 201, response.text
    assert response.headers['cache-control'] == 'no-store'
    session = response.json()['data']
    assert 10000 <= int(session['connection_id']) <= 99999
    assert 'password' not in response.text
    assert client.get('/digital-twins/').json()['data'] == {
        'enabled': True, 'sessions': [session],
    }

    assert client.post(f"/digital-twins/{session['id']}/publisher/").status_code == 200
    cluster.broker.connection_counts.return_value = (0, 0)
    cluster.broker.sample_telemetry.return_value = False
    monitor_url = f"/digital-twins/{session['id']}/monitor/"
    own_monitor = client.get(monitor_url)
    assert own_monitor.status_code == 200
    assert own_monitor.headers['cache-control'] == 'no-store'
    assert own_monitor.json()['data']['headset_count'] == 0
    app.dependency_overrides[teacher_required] = lambda: OTHER_TEACHER
    assert client.post(f"/digital-twins/{session['id']}/publisher/").status_code == 403
    assert client.get(monitor_url).status_code == 403

    del app.dependency_overrides[teacher_required]
    assert client.post(f"/digital-twins/{session['id']}/publisher/").status_code in (401, 403)
    assert client.get(monitor_url).status_code in (401, 403)
    assert client.delete(f"/digital-twins/{session['id']}/").status_code in (401, 403)

    join_data = {'connection_id': session['connection_id']}
    joined = client.post('/digital-twins/join/', json=join_data)
    assert joined.status_code == 200
    assert joined.headers['cache-control'] == 'no-store'
    assert joined.json()['data']['username'].endswith('-subscriber')
    assert set(joined.json()['data']) == {'broker_url', 'topic_root', 'username', 'password', 'expires_at'}
    assert client.post('/digital-twins/join/', json={'connection_id': 'abcde'}).status_code == 422
    unknown_code = '99999' if session['connection_id'] != '99999' else '99998'
    unavailable = client.post('/digital-twins/join/', json={'connection_id': unknown_code})
    assert unavailable.status_code == 404
    assert unavailable.headers['cache-control'] == 'no-store'

    device_id = 'e' * 32
    headset_credentials = client.post(
        '/digital-twins/join/', json={**join_data, 'device_id': device_id},
    ).json()['data']
    assert headset_credentials['session_id'] == session['id']
    assert headset_credentials['client_id'].startswith('agoge-vr-')
    receipt_url = f"/digital-twins/{session['id']}/receipt/"
    probe.reset_mock()
    assert client.post(receipt_url, json={'device_id': device_id}).status_code == 401
    assert client.post(receipt_url, headers={'Authorization': 'Bearer invalid'}, json={'device_id': device_id}).status_code == 403
    probe.assert_not_called()
    headers = {'Authorization': 'Bearer ' + headset_credentials['receipt_token']}
    receipt = client.post(receipt_url, headers=headers, json={'device_id': device_id})
    assert receipt.status_code == 200
    assert receipt.json()['data'] == {'reported': True}
    assert client.post(receipt_url, headers=headers, json={'device_id': 'b' * 32}).status_code == 403

    monkeypatch.setenv('AGOGE_MQTT_CLEANUP_TOKEN', 'test-cleanup-token')
    assert client.post('/digital-twins/cleanup/').status_code == 401
    cleanup_header = {'Authorization': 'Bearer test-cleanup-token'}
    assert client.post('/digital-twins/cleanup/', headers=cleanup_header).status_code == 200

    cluster.now[0] += 10_000
    expired = client.post('/digital-twins/join/', json=join_data)
    assert expired.status_code == unavailable.status_code
    assert expired.json() == unavailable.json()
    cluster.broker.revoke.side_effect = NotReady('Broker unavailable')
    failure = client.post('/digital-twins/cleanup/', headers=cleanup_header)
    assert failure.status_code == 503
    assert failure.json()['data'] == {'revoked': 0, 'pending': 1, 'failed': 1}
