from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools.functional_tests import digital_twin_headset as headset


def test_headset_joins_by_code_and_uses_issued_proof_only_for_receipts(monkeypatch):
    site = 'https://api.example.org/campus'
    settings = {
        'broker_url': 'wss://broker.example.org/mqtt', 'topic_root': 'agoge/twin/campus/session',
        'username': 'viewer', 'password': 'subscriber-password', 'client_id': 'client',
        'session_id': 'session', 'receipt_token': 'session-receipt-token',
    }
    response = Mock(ok=True, is_redirect=False)
    response.json.return_value = {'data': settings}
    post = Mock(return_value=response)
    monkeypatch.setattr(headset.requests, 'post', post)
    client = Mock()
    monkeypatch.setattr(headset.mqtt, 'Client', Mock(return_value=client))

    def online(timeout):
        accepted = SimpleNamespace(is_failure=False)
        client.on_connect(client, None, None, accepted, None)
        client.on_subscribe(client, None, None, [accepted], None)
        client.loop.side_effect = KeyboardInterrupt
        return headset.mqtt.MQTT_ERR_SUCCESS

    client.loop.side_effect = online
    with pytest.raises(KeyboardInterrupt):
        headset.run_viewer(site, '12345')

    join, connected, disconnected = post.call_args_list
    assert join.args == (f'{site}/digital-twins/join/',)
    assert join.kwargs['headers'] == {}
    device_id = join.kwargs['json']['device_id']
    assert join.kwargs['json'] == {'connection_id': '12345', 'device_id': device_id}
    for request, state in [(connected, 'connected'), (disconnected, 'disconnected')]:
        assert request.args == (f'{site}/digital-twins/session/receipt/',)
        assert request.kwargs['headers'] == {'Authorization': 'Bearer session-receipt-token'}
        assert request.kwargs['json'] == {'device_id': device_id, 'state': state}
    client.username_pw_set.assert_called_once_with('viewer', 'subscriber-password')
    client.subscribe.assert_called_once_with('agoge/twin/campus/session/#', qos=1)
