"""Tenant lifecycle tests using the real shared gateway claims and fake GCE and hub clients."""
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from cloud_fn_utilities.course_objects.compute import lab_server_manager as lab
from cloud_fn_utilities.server_specific import wireguard_hub as hub
from common.constants.database import DbCollections
from common.constants.states import ServerStates
from common.exceptions import BadRequest, NotReady
from common.tests.test_wireguard_endpoint_registry import _FakeDatabase


@pytest.fixture
def gateway(monkeypatch):
    manager = object.__new__(lab.LabServerManager)
    manager.db = db = _FakeDatabase()
    manager.s = ServerStates
    manager.env_dict = {'project': 'tenant-a'}
    manager.env = SimpleNamespace(**manager.env_dict)
    manager.server_name = 'abcdefghij-wireguard'
    manager.parent_build_id = 'abcdefghij'
    manager.class_name = 'LabServerManager'
    manager.logger = Mock()
    manager.server_spec = SimpleNamespace(wireguard_managed=True, wireguard_endpoint_id='12345')
    lease = dict(unit_id=manager.parent_build_id, device_id='pi', kit_id='physical-lab',
                 endpoint_id='12345', hub_port=52000, hub_public_key='hub', boot_id='a' * 32,
                 gateway_public_key='cloud', peer_public_key='physical', secret_version_name='secret',
                 student_subnets=['10.0.0.0/24'], equipment_subnet='192.168.1.0/24',
                 status='reserved', expires=time.time() + 3600)
    server = dict(state=ServerStates.STARTING.value, parent_id=manager.parent_build_id,
                  community_start_claim={'token': 'start', 'expires': time.time() + 300})
    db.collections[DbCollections.WIREGUARD_LEASE.value] = {manager.parent_build_id: lease}
    db.collections[DbCollections.SERVER.value] = {manager.server_name: server}
    manager.state_manager = Mock()
    manager.state_manager.get_state.side_effect = lambda: server['state']
    manager.state_manager.state_transition.side_effect = lambda state: server.update(state=state.value)
    manager._require_wireguard_provisionable = Mock()
    manager._prepare_wireguard_bootstrap = Mock()
    manager._start_server = Mock(return_value=True)
    manager._refresh_wireguard_external_ip = Mock()
    manager._stage_wireguard_endpoint = Mock()
    manager._ensure_dns_record = Mock()
    manager._activate_wireguard_endpoint = Mock(side_effect=lambda: SimpleNamespace(**lease))
    manager._mark_wireguard_endpoint_error = Mock()
    manager.wireguard_registry = Mock()
    manager.wireguard_registry.get.return_value = SimpleNamespace(id='12345', public_ip=None)
    service = Mock()
    manager._wireguard_provisioning = Mock(return_value=service)
    service.get_lease.side_effect = lambda *_: SimpleNamespace(**lease)
    service.prepare_boot.side_effect = lambda *_, **kwargs: lease.update(boot_id='b' * 32)
    manager._stop_server = Mock(side_effect=lambda: server.update(state=ServerStates.STOPPED.value))
    manager._get_instance_status = Mock(return_value='TERMINATED')
    client = Mock()
    monkeypatch.setattr(hub, 'HubClient', Mock(return_value=client))
    return manager, lease, server, client


def test_first_in_acquires_before_publishing_and_last_out_waits_for_gce(gateway):
    manager, lease, server, client = gateway

    def acquire(link):
        assert 'secret_version_name' not in link and 'boot_id' not in link
        assert link['hub_session'] == lease['boot_id'] == lease['hub_session']
        assert server['state'] == ServerStates.STARTING.value
        # A simultaneous delivery cannot acquire while this start owns the VM.
        manager.start(community_start_claim='start')

    client.acquire.side_effect = acquire
    manager.start(community_start_claim='start')
    manager.start(community_start_claim='start')
    client.acquire.assert_called_once()
    assert server['state'] == ServerStates.RUNNING.value
    assert lease['hub_server_name'] == manager.server_name
    server.update(state=ServerStates.STOPPING.value, community_stop_claim={'token': 'stop'})
    manager._get_instance_status.side_effect = ['STOPPING', 'TERMINATED']

    def release(link):
        assert manager._get_instance_status.call_count == 2
        assert link['hub_session'] == 'a' * 32 != lease['boot_id']
        assert not server['community_stop_claim'].get('completed')

    client.release.side_effect = release
    with patch.object(lab.time, 'sleep'):
        manager.stop(community_stop_claim='stop')
        manager.stop(community_stop_claim='stop')
    client.release.assert_called_once_with(client.acquire.call_args.args[0])
    assert lease['hub_session'] is None
    assert server['community_stop_claim']['completed']


def test_direct_gateway_never_uses_hub(gateway):
    manager, lease, server, client = gateway
    lease.update(hub_port=None, hub_public_key=None)
    manager.start(community_start_claim='start')
    manager.stop()
    assert not client.mock_calls
    assert 'hub_session' not in lease


def test_acquisition_with_lost_response_rolls_back_the_cloud_gateway(gateway):
    manager, lease, server, client = gateway
    client.acquire.side_effect = NotReady('lost response')
    with pytest.raises(NotReady):
        manager.start(community_start_claim='start')
    client.release.assert_called_once_with(client.acquire.call_args.args[0])
    assert server['state'] == ServerStates.STOPPED.value
    assert lease['hub_session'] is None


@pytest.mark.parametrize('failed_start', [True, False])
def test_hourly_retries_failed_release_after_rollback_or_last_out(gateway, failed_start):
    manager, lease, server, client = gateway
    client.release.side_effect = [NotReady('offline'), None]
    if failed_start:
        client.acquire.side_effect = NotReady('offline')
        with pytest.raises(NotReady):
            manager.start(community_start_claim='start')
    else:
        manager.start(community_start_claim='start')
        server.update(state=ServerStates.STOPPING.value, community_stop_claim={'token': 'stop'})
        with pytest.raises(NotReady):
            manager.stop(community_stop_claim='stop')
        assert not server['community_stop_claim'].get('completed')
    assert lease['hub_session'] == 'a' * 32 != lease['boot_id']
    manager.db.query = Mock(return_value=[dict(lease)])
    manager.load = Mock()
    hub.refresh_links(manager.db, manager.env_dict, manager.logger, Mock(return_value=manager))
    assert lease['hub_session'] is None and client.release.call_count == 2
    if not failed_start:
        assert server['community_stop_claim']['completed']
    client.refresh.assert_not_called()


def test_delayed_hub_response_cannot_clear_a_newer_session(gateway):
    manager, lease, server, client = gateway
    link = hub.reserve_link(manager.db, SimpleNamespace(**lease), manager.server_name)
    client.acquire.side_effect = lambda _: lease.update(boot_id='b' * 32, hub_session='b' * 32)
    with pytest.raises(BadRequest):
        hub.acquire_link(manager.db, manager.env_dict, link)
    client.release.assert_called_once_with(link)
    assert lease['hub_session'] == 'b' * 32


def test_hourly_refresh_only_for_current_running_unexpired_session(gateway):
    manager, lease, server, client = gateway
    manager.start(community_start_claim='start')
    manager.db.query = Mock(return_value=[dict(lease, expires=1), dict(lease, boot_id='old'), dict(lease)])
    hub.refresh_links(manager.db, manager.env_dict, manager.logger, Mock())
    client.refresh.assert_called_once_with(client.acquire.call_args.args[0])
    client.acquire.assert_called_once()


def test_unit_delete_waits_for_vm_then_releases_hub_before_destroying_lease(gateway):
    manager, lease, server, client = gateway
    manager.start(community_start_claim='start')
    lease['expires'] = 1
    manager._mark_wireguard_endpoint_releasing = Mock()
    manager._delete_routes = Mock()
    manager._dns_record = Mock(return_value=None)
    manager.compute_instance = Mock()
    manager.compute_instance.delete.side_effect = [False, True, True]
    manager._release_reserved_external_addresses = Mock()
    manager._release_wireguard_endpoint = Mock()
    service = manager._wireguard_provisioning()
    client.release.side_effect = [NotReady('offline'), None]
    with patch.object(lab, 'server_owner', return_value=(None, None)), patch.object(lab, 'WireGuardGatewayIdentity'):
        assert not manager.delete()
        client.release.assert_not_called()
        with pytest.raises(NotReady):
            manager.delete()
        service.release.assert_not_called()
        assert lease['hub_session'] and server['state'] == ServerStates.DELETING.value
        assert manager.delete()
    assert lease['hub_session'] is None and server['state'] == ServerStates.DELETED.value
    service.release.assert_called_once_with(manager.parent_build_id)


def test_failed_gce_confirmation_does_not_disconnect_the_lab(gateway):
    manager, lease, server, client = gateway
    manager.start(community_start_claim='start')
    server.update(state=ServerStates.STOPPING.value, community_stop_claim={'token': 'stop'})
    manager._get_instance_status.return_value = 'STOPPING'
    with patch.object(lab.time, 'monotonic', side_effect=[0, 301]), pytest.raises(TimeoutError):
        manager.stop(community_stop_claim='stop')
    client.release.assert_not_called()
    assert lease['hub_session'] and not server['community_stop_claim'].get('completed')


def test_in_flight_acquire_defers_release_to_a_stop_that_has_not_yet_confirmed_gce(gateway):
    manager, lease, server, client = gateway
    link = hub.reserve_link(manager.db, SimpleNamespace(**lease), manager.server_name)
    client.acquire.side_effect = lambda _: lease.update(boot_id='b' * 32)
    with pytest.raises(BadRequest):
        hub.acquire_link(manager.db, manager.env_dict, link)
    client.release.assert_not_called()
    assert lease['hub_session'] == link['hub_session']


@pytest.mark.parametrize('change', [dict(boot_id='different'), dict(expires=1), dict(status='released')])
def test_stale_lease_cannot_reserve_a_hub_connection(gateway, change):
    manager, lease, server, client = gateway
    original = SimpleNamespace(**lease)
    lease.update(change)
    with pytest.raises(BadRequest):
        hub.reserve_link(manager.db, original, manager.server_name)
    assert not lease.get('hub_session')
    client.acquire.assert_not_called()
