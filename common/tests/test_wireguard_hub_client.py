from types import SimpleNamespace
from unittest.mock import Mock
import base64

import pytest

from common.exceptions import NotReady
from common.services import wireguard_hub as client

URL = 'https://agoge-hub-controller-12345.us-central1.run.app'


@pytest.fixture
def tenant(monkeypatch):
    settings, token, post = Mock(), Mock(return_value='signed'), Mock()
    settings.return_value.get.return_value.to_dict.return_value = {'controller_url': URL}
    monkeypatch.setattr(client, 'settings_ref', settings)
    monkeypatch.setattr(client.id_token, 'fetch_id_token', token)
    monkeypatch.setattr(client.requests, 'post', post)
    monkeypatch.setattr(client.time, 'sleep', Mock())
    return client.HubClient({'project': 'tenant-a'}), settings, token, post


@pytest.mark.parametrize('url', [None, 'http' + URL[5:], URL + '.invalid', URL + '/path',
                                 URL + '@untrusted.example', URL.replace('controller', 'other')])
def test_invalid_audience_rejected_before_creating_id_token(tenant, url):
    hub, settings, token, post = tenant
    settings.return_value.get.return_value.to_dict.return_value = {'controller_url': url}
    with pytest.raises(NotReady, match='wireguard-hub-client'):
        hub.acquire({})
    token.assert_not_called()
    post.assert_not_called()


def test_acquire_uses_only_public_fields_and_retries_serialized_transition(tenant):
    hub, settings, token, post = tenant
    post.side_effect = [Mock(status_code=423), Mock(status_code=200, json=lambda: {'ok': True})]
    hub.acquire(SimpleNamespace(unit_id='abcdefghij', kit_id='water', hub_port=52002, peer_public_key='router',
                                gateway_public_key='cloud', hub_public_key='central', hub_session='lease-session',
                                boot_id='wrong-session', private_key='private', project='other-tenant',
                                student_subnets=['10.10.0.0/24'], equipment_subnet='192.168.0.0/24', expires=1234))
    settings.assert_called_once_with('tenant-a')
    assert token.call_args.args[1] == URL
    assert post.call_count == 2 and post.call_args_list[0] == post.call_args_list[1]
    assert post.call_args.args == (URL + '/acquire',)
    kwargs = post.call_args.kwargs
    assert not kwargs['allow_redirects']
    assert kwargs['headers'] == {'Authorization': 'Bearer signed', 'X-Agoge-Identity': 'signed'}
    assert kwargs['json'] == {'project': 'tenant-a', 'unit_id': 'abcdefghij', 'kit_id': 'water', 'port': 52002,
                              'session': 'lease-session', 'cloud_key': 'cloud', 'physical_key': 'router',
                              'hub_public_key': 'central', 'student_subnets': ['10.10.0.0/24'],
                              'equipment_subnet': '192.168.0.0/24', 'expires': 1234}


def test_release_sends_only_identity_and_generation(tenant):
    hub, _, _, post = tenant
    post.return_value = Mock(status_code=200, json=lambda: {'ok': True})
    hub.release({'unit_id': 'unit', 'kit_id': 'kit', 'hub_session': 'stable', 'boot_id': None, 'expires': 0})
    assert post.call_args.args == (URL + '/release',)
    assert post.call_args.kwargs['json'] == {'project': 'tenant-a', 'unit_id': 'unit', 'kit_id': 'kit', 'session': 'stable'}


def test_route_status_only_accepts_typed_diagnostic_evidence(tenant):
    hub, _, _, post = tenant
    lease = SimpleNamespace(unit_id='abcdefghij', kit_id='water', hub_session='generation', private_key='private')
    post.return_value = Mock(status_code=200, json=lambda: {'ok': True, 'route': {
        'status': 'observed', 'reported_at': 101, 'cloud_handshake': 100, 'physical_handshake': 0,
    }})
    assert hub.route_status(lease).cloud_handshake == 100
    assert post.call_args.args == (URL + '/route-status',)
    assert post.call_args.kwargs['json'] == {
        'project': 'tenant-a', 'unit_id': 'abcdefghij', 'kit_id': 'water', 'session': 'generation',
    }
    post.return_value = Mock(status_code=200, json=lambda: {'ok': True, 'route': {
        'status': 'observed', 'cloud_handshake': -1, 'secret': 'private',
    }})
    assert hub.route_status(lease).status == 'unavailable'


def test_catalog_authenticates_and_accepts_only_verified_registration_data(tenant):
    hub, _, token, post = tenant
    record = dict(
        kit_id='assembly-line', name='Assembly line', port=52001, equipment_subnet='192.168.1.0/24',
        physical_key=base64.b64encode(b'a' * 32).decode(),
        hub_public_key=base64.b64encode(b'b' * 32).decode(), available=True,
    )
    post.return_value = Mock(status_code=200, json=lambda: {'ok': True, 'labs': [record]})
    assert hub.list_labs(URL)[0].kit_id == 'assembly-line'
    assert token.call_args.args[1] == URL
    assert post.call_args.args == (URL + '/labs',)
    assert post.call_args.kwargs['json'] == {'project': 'tenant-a'}
    assert not post.call_args.kwargs['allow_redirects']

    post.return_value = Mock(status_code=200, json=lambda: {'ok': True, 'labs': [record, record]})
    with pytest.raises(NotReady, match='catalog is unavailable'):
        hub.list_labs(URL)
    post.return_value = Mock(status_code=404)
    assert hub.list_labs(URL) == []


def test_digital_twin_catalog_uses_configured_hub_and_validates_topic_ids(tenant):
    hub, settings, token, post = tenant
    record = {'id': 'assembly-line', 'name': 'Assembly line', 'mqtt_topic_id': '90001'}
    post.return_value = Mock(status_code=200, json=lambda: {'ok': True, 'labs': [record]})
    assert hub.list_digital_twin_labs()[0].model_dump() == record
    settings.assert_called_once_with('tenant-a')
    token.assert_called_once()
    assert token.call_args.args[1] == URL
    assert post.call_args.args == (URL + '/digital-twin-labs',)
    assert post.call_args.kwargs['json'] == {'project': 'tenant-a'}
    assert not post.call_args.kwargs['allow_redirects']

    post.return_value = Mock(status_code=200, json=lambda: {'ok': True, 'labs': [
        record, dict(record, id='another-lab'),
    ]})
    with pytest.raises(NotReady, match='Digital Twin catalog is unavailable'):
        hub.list_digital_twin_labs()
    post.return_value = Mock(status_code=200, json=lambda: {'ok': True, 'labs': [
        dict(record, mqtt_topic_id='80001'),
    ]})
    with pytest.raises(NotReady, match='Digital Twin catalog is unavailable'):
        hub.list_digital_twin_labs()

    post.return_value = Mock(status_code=404)
    assert hub.list_digital_twin_labs() == []
    post.reset_mock()
    settings.return_value.get.return_value.to_dict.return_value = {}
    assert hub.list_digital_twin_labs() == []
    post.assert_not_called()


@pytest.mark.parametrize('status', [200, 302, 403, 409, 500])
def test_failed_refresh_does_not_follow_redirects_or_echo_response(tenant, status):
    hub, _, _, post = tenant
    post.return_value = Mock(status_code=status, json=lambda: ['secret-response'])
    with pytest.raises(NotReady) as error:
        hub.refresh({})
    assert 'secret-response' not in str(error.value)
    assert post.call_count == 1
