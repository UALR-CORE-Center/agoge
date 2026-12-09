"""Contracts between the tenant registry, cloud guest and physical lab."""
import base64
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from build_files.server_config.wireguard_pi import agoge_wireguard_pi as pi
from common.exceptions import BadRequest, Conflict, NotReady
from common.models.wireguard_provisioning import WireGuardKitCreate, WireGuardRemotePeerUpdate
from common.tests.test_wireguard_provisioning import context, kit_data, ready, unit
from common.tests.test_wireguard_remote_settings import stopped
from common.tests.test_wireguard_startup import guest_module, payload


HUB_KEY = base64.b64encode(b'H' * 32).decode()
HUB = {'hub_public_key': HUB_KEY, 'hub_port': 52004}


def enroll_hub(context):
    return context.service.update_remote_peer('kit-one', HUB, context.admin)


@pytest.mark.parametrize('bad', [
    {'hub_public_key': HUB_KEY}, {'hub_port': 52004}, {**HUB, 'hub_port': 51999},
    {**HUB, 'hub_port': 53000}, {**HUB, 'hub_port': '52004'}, {**HUB, 'hub_port': True},
    {**HUB, 'hub_public_key': 'bad'}, {**HUB, 'hub_public_key': kit_data()['peer_public_key']},
    {**HUB, 'hub_public_key': base64.b64encode(bytes(32)).decode()},
])
def test_invalid_or_ambiguous_binding_rejected(bad):
    with pytest.raises(ValidationError):
        WireGuardKitCreate(**kit_data(), **bad)


def test_update_cannot_accidentally_downgrade_a_hub_peer(context):
    enroll_hub(context)
    with pytest.raises(ValidationError):
        WireGuardRemotePeerUpdate(hub_port=None)
    peer = context.service.update_remote_peer('kit-one', {'name': 'Plant'}, context.admin)
    assert peer.hub_port == HUB['hub_port']
    assert peer.hub_public_key == HUB_KEY
    clear = {'hub_port': None, 'hub_public_key': None}
    direct = context.service.update_remote_peer('kit-one', clear, context.admin)
    assert direct.hub_port is None and direct.hub_public_key is None
    enroll_hub(context)
    context.service.reserve(unit(context), 'kit-one', context.instructor)
    with pytest.raises(Conflict, match='assigned'):
        context.service.update_remote_peer('kit-one', clear, context.admin)


def test_pre_hub_direct_registration_lease_and_secret_survive_redeployment(context):
    target = unit(context)
    original = context.service.reserve(target, 'kit-one', context.instructor)
    secret = context.secrets.payloads[target.id]
    for record in (context.db.collections['wireguard-kit']['kit-one'],
                   context.db.collections['wireguard-lease'][target.id], secret):
        record.pop('hub_port', None)
        record.pop('hub_public_key', None)
    ready(context, target)
    guest = guest_module()
    rendered = guest.configuration(guest.validate(secret))
    assert 'Endpoint =' not in rendered and 'PersistentKeepalive' not in rendered
    assert f'PublicKey = {original.peer_public_key}\n' in rendered
    config = context.service.pi_configuration('kit-one', context.enrollment['enrollment_token'])
    assert config['gateway_public_key'] == original.gateway_public_key
    assert config['hostname'] == 'wg10000.example.edu.' and config['port'] == 51820


def test_both_peers_initiate_to_the_same_hub_without_direct_peer_fallback(context):
    peer = enroll_hub(context)
    target, boot, _ = ready(context)
    record = context.db.collections['wireguard-lease'][target.id]
    for inactive in (None, 'previous-boot'):
        record['hub_session'] = inactive
        with pytest.raises(NotReady):
            context.service.pi_configuration('kit-one', context.enrollment['enrollment_token'])
    record['hub_session'] = boot
    lease = context.service.get_lease(target.id)
    assert lease.peer_public_key == peer.peer_public_key
    assert lease.hub_port == peer.hub_port and lease.hub_public_key == HUB_KEY
    assert lease.gateway_public_key != HUB_KEY
    assert lease.hub_session == boot and boot not in str(lease.model_dump())

    guest = guest_module()
    secret = context.secrets.payloads[target.id]
    rendered = guest.configuration(guest.validate(secret))
    assert 'Endpoint = wg.agoge-labs.com:52004\n' in rendered
    assert 'PersistentKeepalive = 25\n' in rendered
    assert 'AllowedIPs = 10.254.254.2/32, 172.30.0.0/24\n' in rendered
    assert f'PublicKey = {HUB_KEY}\n' in rendered
    assert peer.peer_public_key not in rendered and rendered.count('[Peer]') == 1

    public = context.service.pi_configuration('kit-one', context.enrollment['enrollment_token'])
    assert public['hostname'] == 'wg.agoge-labs.com' and public['port'] == 52004
    assert public['gateway_public_key'] == HUB_KEY
    assert secret['private_key'] not in str(public) and boot not in str(public)
    config = pi.validate_configuration(public, 'kit-one', peer.peer_public_key)
    text = pi.render_configuration(config, base64.b64encode(b'P' * 32).decode(), '8.8.8.8')
    assert 'Endpoint = 8.8.8.8:52004\n' in text and f'PublicKey = {HUB_KEY}\n' in text
    assert 'PersistentKeepalive = 25\n' in text
    assert 'AllowedIPs = 10.20.0.0/24, 10.254.254.1/32\n' in text
    assert lease.gateway_public_key not in text

    context.db.collections['wireguard-kit']['kit-one']['hub_port'] += 1
    with pytest.raises(NotReady):
        context.service.pi_configuration('kit-one', context.enrollment['enrollment_token'])


@pytest.mark.parametrize('bad', [{'hub_public_key': None}, {'hub_port': None},
                                  {'hub_port': '52000\nPostUp=evil'}, {'hub_port': 53000},
                                  {'peer_public_key': kit_data()['peer_public_key']}])
def test_cloud_guest_rejects_invalid_hub_configuration(bad):
    secret = {**payload(), **HUB, 'peer_public_key': HUB_KEY, **bad}
    with pytest.raises(ValueError):
        guest_module().validate(secret)


def test_hub_peers_allow_only_the_registered_equipment_subnet(context):
    enroll_hub(context)
    with pytest.raises(BadRequest, match='registered physical lab'):
        context.service.reserve(unit(context), 'kit-one', context.instructor, '192.168.0.0/24')
    assert not context.secrets.payloads


def test_stopped_lab_can_switch_to_and_from_a_hub_without_reusing_old_peer_secret(stopped):
    other = {**kit_data('kit-two', key_number=2), **HUB}
    stopped.service.enroll(other, stopped.admin)
    settings = {'remote_peer_id': 'kit-two', 'remote_network_cidr': other['equipment_subnet']}
    with pytest.raises(BadRequest, match='registered physical lab'):
        stopped.service.update_lab_settings(stopped.target.id, {**settings, 'remote_network_cidr': '10.8.0.0/24'},
                                            stopped.instructor)
    assert not stopped.secrets.versions
    stopped.service.update_lab_settings(stopped.target.id, settings, stopped.instructor)
    via_hub = stopped.service.get_lease(stopped.target.id)
    assert via_hub.hub_port == 52004 and via_hub.peer_public_key == other['peer_public_key']
    assert stopped.secrets.versions[via_hub.secret_version_name]['peer_public_key'] == HUB_KEY
    assert stopped.db.collections['unit'][stopped.target.id]['wireguard_lease']['hub_public_key'] == HUB_KEY
    record = stopped.db.collections['wireguard-lease'][stopped.target.id]
    record['hub_session'] = 'outstanding'
    with pytest.raises(Conflict, match='release'):
        stopped.service.update_lab_settings(stopped.target.id, {**settings, 'remote_peer_id': 'kit-one'},
                                            stopped.instructor)
    record['hub_session'] = None
    stopped.service.update_lab_settings(stopped.target.id, {**settings, 'remote_peer_id': 'kit-one'},
                                        stopped.instructor)
    direct = stopped.service.get_lease(stopped.target.id)
    assert direct.hub_port is None and direct.hub_public_key is None
    guest = guest_module()
    text = guest.configuration(guest.validate(stopped.secrets.versions[direct.secret_version_name]))
    assert kit_data()['peer_public_key'] in text and 'Endpoint' not in text and HUB_KEY not in text


def test_admin_can_migrate_a_released_registration_and_reassign_it_without_reenrollment(stopped):
    unit_id = stopped.target.id
    old = stopped.service.get_lease(unit_id)
    token_digest = stopped.db.collections['wireguard-kit']['kit-one']['token_digest']
    with pytest.raises(Conflict, match='assigned'):
        enroll_hub(stopped)
    stopped.service.enroll(kit_data('kit-two', key_number=2), stopped.admin)
    settings = {'remote_peer_id': 'kit-two', 'remote_network_cidr': old.equipment_subnet}
    stopped.service.update_lab_settings(unit_id, settings, stopped.instructor)
    enroll_hub(stopped)
    stopped.service.update_lab_settings(unit_id, {**settings, 'remote_peer_id': 'kit-one'}, stopped.admin)
    lease = stopped.service.get_lease(unit_id)
    assert lease.kit_id == old.kit_id and lease.hub_public_key == HUB_KEY
    assert lease.gateway_public_key == old.gateway_public_key
    assert lease.previous_secret_version_name == old.secret_version_name
    assert stopped.db.collections['wireguard-kit']['kit-one']['token_digest'] == token_digest
    assert stopped.db.collections['wireguard-kit']['kit-two']['assigned_unit_id'] is None
    secret = stopped.secrets.versions[lease.secret_version_name]
    assert secret['hub_port'] == HUB['hub_port'] and secret['peer_public_key'] == HUB_KEY


def test_hub_cannot_use_the_cloud_gateway_identity(stopped):
    colliding = {**kit_data('kit-two', key_number=2), **HUB,
                 'hub_public_key': stopped.target.wireguard_lease.gateway_public_key}
    stopped.service.enroll(colliding, stopped.admin)
    settings = {'remote_peer_id': 'kit-two', 'remote_network_cidr': colliding['equipment_subnet']}
    with pytest.raises(BadRequest, match='different public keys'):
        stopped.service.update_lab_settings(stopped.target.id, settings, stopped.instructor)
    assert not stopped.secrets.versions


def test_concurrent_change_to_hub_binding_aborts_lease_creation(context):
    enroll_hub(context)
    original = context.db.transaction

    def raced(callback):
        context.db.collections['wireguard-kit']['kit-one']['hub_port'] += 1
        return original(callback)

    context.db.transaction = raced
    with pytest.raises(Conflict, match='registration changed'):
        context.service.reserve(unit(context), 'kit-one', context.instructor)
    assert not context.db.collections['wireguard-lease']


def test_lease_extension_refreshes_hub_after_commit_and_survives_a_transient_error(context, monkeypatch, caplog):
    client = Mock()
    monkeypatch.setitem(sys.modules, 'common.services.wireguard_hub', SimpleNamespace(HubClient=client))
    enroll_hub(context)
    target = unit(context)
    context.service.reserve(target, 'kit-one', context.instructor)
    assert context.service.extend_lease(target.id, 4000)
    client.assert_not_called()
    context.db.collections['wireguard-lease'][target.id]['hub_session'] = 'session'
    observed = []

    def refresh(lease):
        observed.append((context.db.lock.locked(), lease.hub_session, lease.expires,
                         context.service.get_lease(lease.unit_id).expires))
        raise TimeoutError('sensitive failure text')

    client.return_value.refresh.side_effect = refresh
    assert context.service.extend_lease(target.id, 5000)
    client.return_value.refresh.assert_called_once()
    assert observed == [(False, 'session', 5000, 5000)]
    assert 'pending hub reconciliation' in caplog.text and 'sensitive failure text' not in caplog.text
