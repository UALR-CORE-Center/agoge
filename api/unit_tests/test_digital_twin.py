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
from core.digital_twin import DigitalTwinCreate, DigitalTwins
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


def test_api_credentials_are_instructor_or_verified_viewer_only(cluster, monkeypatch):
    app = FastAPI()
    app.include_router(digital_twin.digital_twin_router)
    app.dependency_overrides[get_cloud_env] = lambda: PROJECT
    client = TestClient(app)
    monkeypatch.setattr(digital_twin, 'DigitalTwins', lambda env: cluster.service)

    assert client.get('/digital-twins/').status_code in (401, 403)
    assert client.get('/digital-twins/config/').status_code in (401, 403)

    app.dependency_overrides[teacher_required] = lambda: TEACHER
    probe = Mock(side_effect=NotReady('The broker is disabled'))
    monkeypatch.setattr(digital_twin.DigitalTwinBroker, 'from_environment', probe)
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
    app.dependency_overrides[teacher_required] = lambda: OTHER_TEACHER
    assert client.post(f"/digital-twins/{session['id']}/publisher/").status_code == 403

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
    claims['email'] = OTHER_TEACHER.email
    assert client.post('/digital-twins/join/', headers=credentials, json=join_data).status_code == 404

    monkeypatch.setenv('AGOGE_MQTT_CLEANUP_TOKEN', 'test-cleanup-token')
    assert client.post('/digital-twins/cleanup/').status_code == 401
    cleanup_header = {'Authorization': 'Bearer test-cleanup-token'}
    assert client.post('/digital-twins/cleanup/', headers=cleanup_header).status_code == 200

    cluster.now[0] += 10_000
    cluster.broker.revoke.side_effect = NotReady('Broker unavailable')
    failure = client.post('/digital-twins/cleanup/', headers=cleanup_header)
    assert failure.status_code == 503
    assert failure.json()['data'] == {'revoked': 0, 'pending': 1, 'failed': 1}
