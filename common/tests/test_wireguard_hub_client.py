from types import SimpleNamespace
from unittest.mock import Mock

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


@pytest.mark.parametrize('status', [200, 302, 403, 409, 500])
def test_failed_refresh_does_not_follow_redirects_or_echo_response(tenant, status):
    hub, _, _, post = tenant
    post.return_value = Mock(status_code=status, json=lambda: ['secret-response'])
    with pytest.raises(NotReady) as error:
        hub.refresh({})
    assert 'secret-response' not in str(error.value)
    assert post.call_count == 1
