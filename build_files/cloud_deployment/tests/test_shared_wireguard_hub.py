from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import Conflict, Forbidden, NotFound
from google.cloud import compute_v1 as compute

from cloud_deployment.operations.app_install_updates import shared_wireguard_hub as hub

PARAMS = dict(project='shared-project', zone='us-central1-a', dns_zone='public')
ADDRESS = '203.0.113.23'


class ResourceStore:
    def __init__(self, kind):
        self.kind = kind
        self.resources = {}
        self.scope = []
        self.inserts = []

    def get(self, **args):
        try:
            return self.resources[args[self.kind]]
        except KeyError:
            raise NotFound('missing')

    def insert(self, **args):
        value = args.pop(self.kind + '_resource')
        self.scope.append(args)
        if self.kind == 'address':
            value.address = ADDRESS
            value.labels.clear()
        self.resources[value.name] = value
        self.inserts.append(value)
        return MagicMock()


@pytest.fixture
def store(monkeypatch):
    stores = {}
    for kind, factory in [('address', 'AddressesClient'), ('firewall', 'FirewallsClient'),
                          ('disk', 'DisksClient'), ('instance', 'InstancesClient')]:
        stores[kind] = ResourceStore(kind)
        monkeypatch.setattr(hub.compute, factory, lambda k=kind: stores[k])
    dns = MagicMock()
    monkeypatch.setattr(hub.discovery, 'build', lambda *a, **kw: dns)
    records = MagicMock()
    records.list_record_sets.return_value = []
    records.add_dns_record.return_value = True
    monkeypatch.setattr(hub, 'DnsManager', lambda env_dict: records)
    zone = dns.managedZones.return_value.get.return_value.execute
    zone.return_value = {'visibility': 'public', 'dnsName': 'agoge-labs.com.'}
    return SimpleNamespace(**stores, dns=records, zone=zone)


def test_hub_uses_static_ip_scoped_access_and_idempotent_setup(store):
    params = dict(**PARAMS, network='management', subnet='service-subnet',
                  first_start_script='echo initialized')
    result = hub.provision_shared_wireguard_hub(**params)
    assert result == dict(instance=hub.HUB_NAME, zone='us-central1-a', address=ADDRESS,
                          hostname='wg.agoge-labs.com', port=51820)
    vm = store.instance.resources[hub.HUB_NAME]
    assert vm.labels == hub.LABELS
    assert vm.network_interfaces[0].network == 'projects/shared-project/global/networks/management'
    assert vm.network_interfaces[0].subnetwork == 'projects/shared-project/regions/us-central1/subnetworks/service-subnet'
    assert vm.network_interfaces[0].access_configs[0].nat_i_p == ADDRESS
    assert not vm.service_accounts and vm.deletion_protection
    boot, = vm.disks
    assert boot.boot and not boot.auto_delete and boot.initialize_params.labels == hub.LABELS
    metadata = {i.key: i.value for i in vm.metadata.items}
    assert metadata['enable-oslogin'] == 'TRUE'
    assert metadata['startup-script'] == hub.render_hub_startup(first_start_script=params['first_start_script'])
    assert store.address.scope == [{'project': 'shared-project', 'region': 'us-central1'}]
    assert 'ip_version' not in store.address.inserts[0]
    for rule in store.firewall.inserts:
        assert list(rule.target_tags) == [hub.HUB_NAME]
    ssh = store.firewall.resources[hub.HUB_NAME + '-allow-iap']
    deny = store.firewall.resources[hub.HUB_NAME + '-deny-ingress']
    vpn = store.firewall.resources[hub.HUB_NAME + '-allow-vpn']
    assert ssh.priority < deny.priority < 65534
    assert ssh.source_ranges == ['35.235.240.0/20'] and ssh.allowed[0].ports == ['22']
    assert vpn.priority < deny.priority and vpn.allowed[0].I_p_protocol == 'udp'
    assert vpn.allowed[0].ports == ['51820']
    assert deny.denied[0].I_p_protocol == 'all'

    # Operator-managed metadata and running state survive a repeat setup.
    store.dns.list_record_sets.return_value = [{'type': 'A', 'rrdatas': [ADDRESS]}]
    vm.metadata.items.append(compute.Items(key='maintenance-note', value='keep'))
    assert hub.provision_shared_wireguard_hub(**params) == result
    assert len(store.instance.inserts) == len(store.address.inserts) == 1
    assert len(store.firewall.inserts) == 3
    assert vm.metadata.items[-1].key == 'maintenance-note'
    store.dns.add_dns_record.assert_called_with('wg.agoge-labs.com', ip_address=ADDRESS, replace_existing=False)


def test_foreign_vm_is_never_modified(store):
    store.instance.resources[hub.HUB_NAME] = compute.Instance(name=hub.HUB_NAME)
    with pytest.raises(ValueError, match='not owned'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert not store.address.inserts and not store.firewall.inserts


def test_refuse_broadened_firewall_and_changed_install_zone(store):
    hub.provision_shared_wireguard_hub(**PARAMS)
    with pytest.raises(ValueError, match='firewall'):
        hub.provision_shared_wireguard_hub(**{**PARAMS, 'zone': 'us-east1-b'})
    rule = store.firewall.resources[hub.HUB_NAME + '-allow-iap']
    rule.source_ranges.append('0.0.0.0/0')
    with pytest.raises(ValueError, match='firewall'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert len(store.instance.inserts) == 1


def test_refuse_different_first_start_script(store):
    hub.provision_shared_wireguard_hub(**PARAMS)
    with pytest.raises(ValueError, match='first-start script'):
        hub.provision_shared_wireguard_hub(**PARAMS, first_start_script='echo changed')
    assert len(store.instance.inserts) == 1


def test_foreign_dns_record_never_overwritten(store):
    store.dns.list_record_sets.return_value = [{'type': 'A', 'rrdatas': ['192.0.2.45']}]
    with pytest.raises(ValueError, match='different address'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    store.dns.add_dns_record.assert_not_called()
    assert not store.instance.inserts and not store.address.inserts and not store.firewall.inserts


def test_public_dns_zone_required_before_creating_resources(store):
    store.zone.return_value['visibility'] = 'private'
    with pytest.raises(ValueError, match='public zone'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert not store.address.inserts and not store.firewall.inserts


def test_existing_disk_has_to_belong_to_hub_and_be_unattached(store):
    disk = compute.Disk(name=hub.HUB_NAME, self_link='projects/shared-project/zones/us-central1-a/disks/agoge-wireguard-hub')
    store.disk.resources[hub.HUB_NAME] = disk
    with pytest.raises(ValueError, match='ownership'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    disk.labels.update(hub.LABELS)
    hub.provision_shared_wireguard_hub(**PARAMS)
    boot, = store.instance.resources[hub.HUB_NAME].disks
    assert boot.source == disk.self_link and not boot.auto_delete


def test_retry_after_ip_allocation_conflict_checks_existing_owner(store, monkeypatch):
    original = store.address.insert

    def race(**args):
        original(**args)
        store.address.resources[hub.HUB_NAME].description = 'Foreign reservation'
        raise Conflict('another allocation won')

    monkeypatch.setattr(store.address, 'insert', race)
    with pytest.raises(ValueError, match='reservation'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert not store.instance.inserts


def test_lookup_failure_never_interpreted_as_absent(store, monkeypatch):
    monkeypatch.setattr(store.instance, 'get', MagicMock(side_effect=Forbidden('denied')))
    with pytest.raises(Forbidden):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert not store.address.inserts and not store.firewall.inserts

@pytest.mark.parametrize('rrtype', ['CNAME', 'AAAA', 'ALIAS'])
def test_aliases_and_ipv6_conflict_before_any_writes(store, rrtype):
    store.dns.list_record_sets.return_value = [{'type': rrtype}]
    with pytest.raises(ValueError, match=rrtype):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert not store.instance.inserts and not store.address.inserts and not store.firewall.inserts
    store.dns.add_dns_record.assert_not_called()


def test_parallel_ipv6_writer_cannot_produce_a_false_success(store):
    store.dns.list_record_sets.side_effect = [[], [{'type': 'AAAA'}]]
    with pytest.raises(ValueError, match='AAAA'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert store.dns.add_dns_record.call_count == 1


def test_setup_refuses_missing_deletion_protection(store):
    hub.provision_shared_wireguard_hub(**PARAMS)
    store.instance.resources[hub.HUB_NAME].deletion_protection = False
    with pytest.raises(ValueError, match='deletion protection'):
        hub.provision_shared_wireguard_hub(**PARAMS)
    assert len(store.instance.inserts) == 1


def test_managed_links_upgrade_preserves_hook_identity_and_controller_metadata(store):
    hook = 'echo preexisting\n'
    hub.provision_shared_wireguard_hub(**PARAMS, first_start_script=hook)
    vm = store.instance.resources[hub.HUB_NAME]
    vm.metadata.fingerprint = 'existing'
    old = {entry.key: entry.value for entry in vm.metadata.items}
    old['startup-script'] += '\n# previous version\n'
    old.pop('enable-guest-attributes')
    old['agoge-hub-links'] = '{"revision":"current","links":[]}'
    old['operator-note'] = 'keep'
    vm.metadata.items = [compute.Items(key=k, value=v) for k, v in old.items()]
    store.instance.set_metadata = MagicMock()
    hub.provision_shared_wireguard_hub(**PARAMS, managed_links=True)
    update = store.instance.set_metadata.call_args.kwargs
    assert update['project'] == PARAMS['project'] and update['instance'] == hub.HUB_NAME
    updated = update['metadata_resource']
    assert updated.fingerprint == 'existing'
    assert {i.key: i.value for i in updated.items} == {
        **old, 'enable-guest-attributes': 'TRUE', 'startup-script': hub.render_hub_startup(first_start_script=hook),
    }
    assert len(store.instance.inserts) == len(store.address.inserts) == 1
    rule = store.firewall.resources[hub.HUB_NAME + '-allow-links']
    assert rule.allowed[0].ports == ['52000-52999'] and rule.allowed[0].I_p_protocol == 'udp'
    assert rule.target_tags == [hub.HUB_NAME]
    vm.metadata = updated
    hub.provision_shared_wireguard_hub(**PARAMS, managed_links=True)
    store.instance.set_metadata.assert_called_once()


def test_managed_links_refuse_to_lose_unrecognized_first_start_hook(store):
    hub.provision_shared_wireguard_hub(**PARAMS, first_start_script='echo original')
    vm = store.instance.resources[hub.HUB_NAME]
    next(i for i in vm.metadata.items if i.key == 'startup-script').value = hub.render_hub_startup()
    store.instance.set_metadata = MagicMock()
    with pytest.raises(ValueError, match='digest'):
        hub.provision_shared_wireguard_hub(**PARAMS, managed_links=True)
    store.instance.set_metadata.assert_not_called()
