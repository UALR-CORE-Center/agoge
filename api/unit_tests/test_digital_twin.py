from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common.constants.database import DbCollections
from common.constants.states import UnitStates
from common.exceptions import Conflict, NotFound, NotReady, Unauthorized
from common.services.wireguard_endpoint import WireGuardEndpointRegistry
from common.tests.test_wireguard_endpoint_registry import _FakeDatabase
from core import digital_twin as twin_core
from core.digital_twin import DigitalTwinCreate, DigitalTwinHeadsetReport, DigitalTwins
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
    service = DigitalTwins(PROJECT, db=db, broker=broker, clock=lambda: now[0])
    wireguard = WireGuardEndpointRegistry(PROJECT, db=db, timestamp_factory=lambda: now[0])
    return SimpleNamespace(db=db, now=now, broker=broker, service=service, wireguard=wireguard)


def test_standalone_reuses_wireguard_pool_without_allocating_unit_or_gateway(cluster):
    endpoint = cluster.wireguard.allocate(UNIT_ID, f'{UNIT_ID}-wireguard')
    session = cluster.service.create(DigitalTwinCreate(
        name='Factory display', viewer_emails=['viewer@example.org'],
    ), TEACHER)
    second_gateway = cluster.wireguard.allocate('zyxwvutsrq', 'zyxwvutsrq-wireguard')

    assert [endpoint.id, session.connection_id, second_gateway.id] == ['10000', '10001', '10002']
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
        cluster.service.join(session.connection_id, 'unknown@example.org')

    publisher = cluster.service.publisher(session.id, TEACHER)
    subscriber = cluster.service.join(session.connection_id, 'VIEWER@example.org')
    assert publisher.topic_root == subscriber.topic_root == session.topic_root
    assert publisher.username != subscriber.username
    assert publisher.broker_url.startswith('mqtts:')
    assert subscriber.broker_url.startswith('wss:')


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
        cluster.service.join(session.connection_id, TEACHER.email)
    with pytest.raises(Conflict):
        cluster.service.retry(session.id, TEACHER)

    cluster.broker.revoke.side_effect = None
    assert cluster.service.cleanup() == {'revoked': 1, 'pending': 0, 'failed': 0}
    assert cluster.service.list(TEACHER) == []
    with pytest.raises(Conflict):
        cluster.service.create(data, TEACHER)


def test_idempotent_session_uses_a_distinct_broker_identity_per_site(cluster):
    data = DigitalTwinCreate(name='Factory display', request_id='d' * 32)
    first = cluster.service.create(data, TEACHER)
    other_site = DigitalTwins(
        {**PROJECT, 'project': 'agoge-class-b'}, db=_FakeDatabase(), broker=cluster.broker,
    )
    second = other_site.create(data, TEACHER)
    assert first.connection_id == second.connection_id
    assert first.id != second.id
    assert first.topic_root != second.topic_root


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
        cluster.service.join(session.connection_id, TEACHER.email)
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
    credentials = cluster.service.join(session.connection_id, 'ONE@example.org', device_id)
    other = cluster.service.join(session.connection_id, 'two@example.org', device_id)
    assert other.client_id != credentials.client_id
    assert credentials.session_id == session.id

    def report(state):
        cluster.service.report_headset(
            session.id, 'one@example.org', DigitalTwinHeadsetReport(state=state, device_id=device_id),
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


def test_headset_admission_limits_each_viewer_and_preserves_session_last_receipt(cluster, monkeypatch):
    monkeypatch.setattr(twin_core, 'MAX_HEADSETS_PER_VIEWER', 1)
    session = cluster.service.create(DigitalTwinCreate(
        name='Twin', viewer_emails=['one@example.org', 'two@example.org'],
    ), TEACHER)
    cluster.broker.connection_counts.return_value = (0, 0)
    cluster.broker.sample_telemetry.return_value = False
    first = DigitalTwinHeadsetReport(device_id='a' * 32)
    replacement = DigitalTwinHeadsetReport(device_id='b' * 32, state='connected')
    cluster.service.report_headset(session.id, 'one@example.org', first)
    cluster.service.report_headset(session.id, 'two@example.org', replacement)
    with pytest.raises(Conflict):
        cluster.service.report_headset(session.id, 'one@example.org', replacement)
    with pytest.raises(NotFound):
        cluster.service.report_headset('f' * 32, 'one@example.org', replacement)

    monitor = cluster.service.monitor(session.id, TEACHER)
    assert len(monitor.headsets) == 2
    assert monitor.last_received_at.timestamp() == cluster.now[0]
    cluster.now[0] += 46
    cluster.service.report_headset(session.id, 'one@example.org', replacement)
    updated = cluster.service.monitor(session.id, TEACHER)
    assert len(updated.headsets) == 2
    assert all(headset.last_received_at is None for headset in updated.headsets)
    assert updated.last_received_at == monitor.last_received_at


def test_api_credentials_are_instructor_or_verified_viewer_only(cluster, monkeypatch):
    app = FastAPI()
    app.include_router(digital_twin.digital_twin_router)
    app.dependency_overrides[get_cloud_env] = lambda: PROJECT
    client = TestClient(app)
    probe = Mock(return_value=cluster.service)
    monkeypatch.setattr(digital_twin, 'DigitalTwins', probe)

    assert client.get('/digital-twins/').status_code in (401, 403)
    assert client.get('/digital-twins/config/').status_code in (401, 403)

    app.dependency_overrides[teacher_required] = lambda: TEACHER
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
    assert session['connection_id'] == '10000'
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

    claims = {'email': 'viewer@example.org', 'email_verified': False}
    monkeypatch.setattr(digital_twin.auth, 'verify_id_token', lambda _token: claims)
    credentials = {'Authorization': 'Bearer firebase-id-token'}
    join_data = {'connection_id': session['connection_id']}
    assert client.post('/digital-twins/join/', headers=credentials, json=join_data).status_code == 403
    claims['email_verified'] = True
    joined = client.post('/digital-twins/join/', headers=credentials, json=join_data)
    assert joined.status_code == 200
    assert joined.headers['cache-control'] == 'no-store'
    assert joined.json()['data']['username'].endswith('-subscriber')
    assert 'client_id' not in joined.json()['data']
    device_id = 'e' * 32
    headset_credentials = client.post(
        '/digital-twins/join/', headers=credentials, json={**join_data, 'device_id': device_id},
    ).json()['data']
    assert headset_credentials['session_id'] == session['id']
    assert headset_credentials['client_id'].startswith('agoge-vr-')
    receipt_url = f"/digital-twins/{session['id']}/receipt/"
    receipt = client.post(receipt_url, headers=credentials, json={'device_id': device_id})
    assert receipt.status_code == 200
    assert receipt.json()['data'] == {'reported': True}
    claims['email'] = OTHER_TEACHER.email
    assert client.post('/digital-twins/join/', headers=credentials, json=join_data).status_code == 404
    assert client.post(receipt_url, headers=credentials, json={'device_id': device_id}).status_code == 404

    monkeypatch.setenv('AGOGE_MQTT_CLEANUP_TOKEN', 'test-cleanup-token')
    assert client.post('/digital-twins/cleanup/').status_code == 401
    cleanup_header = {'Authorization': 'Bearer test-cleanup-token'}
    assert client.post('/digital-twins/cleanup/', headers=cleanup_header).status_code == 200

    cluster.now[0] += 10_000
    cluster.broker.revoke.side_effect = NotReady('Broker unavailable')
    failure = client.post('/digital-twins/cleanup/', headers=cleanup_header)
    assert failure.status_code == 503
    assert failure.json()['data'] == {'revoked': 0, 'pending': 1, 'failed': 1}
