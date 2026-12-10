"""Install the shared, fixed-address WireGuard hub in the selected management project."""

import base64
import hashlib
import ipaddress
import re

from google.api_core.exceptions import Conflict, NotFound
from google.cloud import compute_v1 as compute
from googleapiclient import discovery

from build_files.server_config.shared_wireguard.bootstrap import render_hub_startup
from cloud_fn_utilities.gcp.dns_manager import DnsManager
from cloud_deployment.utilities import console as ui

HUB_NAME = 'agoge-wireguard-hub'
PORT = 51820
LABELS = {'agoge-role': 'wireguard-hub'}
INSTANCE_TYPE = 'e2-small'
IMAGE = 'projects/ubuntu-os-cloud/global/images/family/ubuntu-2404-lts-amd64'


def _lookup(get, **params):
    try:
        return get(**params)
    except NotFound:
        return None


def _ensure(client, kind, scope, resource):
    """Wait for creation and inspect the actual resource, including concurrent creates."""
    params = {**scope, kind: resource.name}
    existing = _lookup(client.get, **params)
    if existing is not None:
        return existing
    try:
        client.insert(**scope, **{f'{kind}_resource': resource}).result(timeout=600)
    except Conflict:
        # The caller still verifies the owner and configuration of the winner.
        pass
    return client.get(**params)


def _reference_matches(actual, relative):
    return actual == relative or actual.endswith('/' + relative)


def _owns_address(address, marker):
    role = address.labels.get('agoge-role')
    if role is not None:
        return role == LABELS['agoge-role']
    return address.description == marker


def _ensure_ingress(project, zone, network_ref, *, managed_links=False):
    # The project-global rules also identify the chosen zone on a later setup run.
    marker = f'Agoge shared WireGuard hub ({project}/{zone})'
    rules = [
        ('deny-ingress', 901, '0.0.0.0/0', 'all', [], True),
        ('allow-iap', 900, '35.235.240.0/20', 'tcp', ['22'], False),
        ('allow-vpn', 900, '0.0.0.0/0', 'udp', [str(PORT)], False),
    ]
    if managed_links:
        rules.append(('allow-links', 900, '0.0.0.0/0', 'udp', ['52000-52999'], False))
    firewalls = compute.FirewallsClient()
    for suffix, priority, source, protocol, ports, deny in rules:
        field = 'denied' if deny else 'allowed'
        expected = compute.Firewall(
            name=f'{HUB_NAME}-{suffix}', description=marker, network=network_ref,
            priority=priority, direction='INGRESS', target_tags=[HUB_NAME], source_ranges=[source],
            **{field: [{'I_p_protocol': protocol, 'ports': ports}]},
        )
        found = _ensure(firewalls, 'firewall', {'project': project}, expected)
        # Compare packet selectors too: an extra source tag broadens a sourceRanges rule.
        if (
            found.description != marker or found.disabled or not _reference_matches(found.network, network_ref)
            or found.priority != priority or found.direction != 'INGRESS'
            or list(found.target_tags) != [HUB_NAME] or list(found.source_ranges) != [source]
            or found.source_tags or found.source_service_accounts or found.target_service_accounts
            or found.allowed != expected.allowed or found.denied != expected.denied
        ):
            raise ValueError(f'Existing firewall {expected.name} conflicts with the shared hub configuration')


def _boot_disk(disks, project, zone):
    disk = _lookup(disks.get, project=project, zone=zone, disk=HUB_NAME)
    if disk:
        # Reuse the owned persistent key and guest state if the VM was removed.
        if disk.labels.get('agoge-role') != LABELS['agoge-role'] or disk.users:
            raise ValueError(f'Cannot use existing boot disk {HUB_NAME}: ownership or attachment differs')
        return compute.AttachedDisk(boot=True, auto_delete=False, source=disk.self_link)
    return compute.AttachedDisk(
        boot=True, auto_delete=False,
        initialize_params=compute.AttachedDiskInitializeParams(
            disk_name=HUB_NAME, disk_size_gb=20, disk_type=f'zones/{zone}/diskTypes/pd-balanced',
            source_image=IMAGE, labels=LABELS,
        ),
    )


def _check_vm(vm, network_ref, subnet_ref, ip, hook_hash):
    metadata = {item.key: item.value for item in vm.metadata.items}
    if vm.labels.get('agoge-role') != LABELS['agoge-role']:
        raise ValueError(f'Existing instance {HUB_NAME} is not owned by the shared WireGuard setup')
    if hook_hash and metadata.get('agoge-first-start-sha256') != hook_hash:
        raise ValueError('The existing hub was provisioned with a different first-start script')
    if (
        len(vm.network_interfaces) != 1 or len(vm.network_interfaces[0].access_configs) != 1
        or not _reference_matches(vm.network_interfaces[0].network, network_ref)
        or (subnet_ref and not _reference_matches(vm.network_interfaces[0].subnetwork, subnet_ref))
        or vm.network_interfaces[0].access_configs[0].nat_i_p != ip
        or HUB_NAME not in vm.tags.items or vm.service_accounts or not vm.deletion_protection
        or metadata.get('enable-oslogin', '').upper() != 'TRUE'
        or not any(d.boot and not d.auto_delete for d in vm.disks)
    ):
        raise ValueError(f'Existing instance {HUB_NAME} differs from the expected network, disk, deletion protection or access settings')


def _upgrade_agent(instances, vm_scope, vm):
    """Stage the new guest policy without overwriting concurrent links or restarting a lab."""
    metadata = {item.key: item.value for item in vm.metadata.items}
    previous = metadata.get('startup-script', '')
    hooks = re.findall(r"^operator_hook='([A-Za-z0-9+/=]*)'$", previous, flags=re.MULTILINE)
    if ('# Rendered by central setup and installed from instance metadata.' not in previous
            or len(hooks) != 1):
        raise ValueError('Review the custom hub startup script before installing managed links.')
    hook = base64.b64decode(hooks[0], validate=True).decode('utf-8')
    digest = hashlib.sha256(hook.encode()).hexdigest() if hook else ''
    if digest != metadata.get('agoge-first-start-sha256', ''):
        raise ValueError('The saved first-start script does not match its digest. Inspect VM metadata.')
    startup = render_hub_startup(listen_port=PORT, first_start_script=hook)
    if len(startup.encode('utf-8')) > 256 * 1024:
        raise ValueError('Upgraded startup script exceeds the Compute metadata limit (256 KiB)')
    if previous == startup and metadata.get('enable-guest-attributes') == 'TRUE':
        return
    metadata.update({'startup-script': startup, 'enable-guest-attributes': 'TRUE'})
    # The instance metadata fingerprint provides optimistic concurrency control.
    # A concurrent controller write must fail this operation instead of losing a link.
    updated = compute.Metadata(fingerprint=vm.metadata.fingerprint, items=[
        compute.Items(key=key, value=value) for key, value in metadata.items()
    ])
    instances.set_metadata(**vm_scope, instance=HUB_NAME, metadata_resource=updated).result(timeout=120)
    ui.warning('Updated the hub startup metadata. No VM restart was requested. Before starting a lab, '
               'stop and start the idle hub or run sudo google_metadata_script_runner startup on it.')


def _ipv4_records(dns_manager, hostname):
    records = dns_manager.list_record_sets(hostname)
    for record in records:
        if record['type'] in {'AAAA', 'CNAME', 'ALIAS'}:
            raise ValueError(f"Existing {record['type']} record conflicts with IPv4-only hub hostname {hostname}")
    return [record for record in records if record['type'] == 'A']


def provision_shared_wireguard_hub(*, project, zone, dns_zone, network='default', subnet=None,
                                   hostname='wg.agoge-labs.com', first_start_script=None, managed_links=False):
    """Return the fixed hub endpoint; repeated setup never replaces an instance or key."""
    hostname = hostname.lower().rstrip('.')
    for label in hostname.split('.'):
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label):
            raise ValueError(f'Invalid hub hostname {hostname!r}')
    if not re.fullmatch(r'[a-z][a-z0-9-]*[0-9]-[a-z]', zone):
        raise ValueError(f'Invalid Compute zone {zone!r}')
    if not all(re.fullmatch(r'[a-z](?:[-a-z0-9]{0,61}[a-z0-9])?', value)
               for value in [network] + ([subnet] if subnet else [])):
        raise ValueError('Use network and subnet names in the selected shared project')
    region = zone.rsplit('-', 1)[0]
    network_ref = f'projects/{project}/global/networks/{network}'
    subnet_ref = f'projects/{project}/regions/{region}/subnetworks/{subnet}' if subnet else ''
    dns = discovery.build('dns', 'v1', cache_discovery=False)
    managed_zone = dns.managedZones().get(project=project, managedZone=dns_zone).execute()
    suffix = managed_zone['dnsName'].lower().rstrip('.')
    if managed_zone.get('visibility', 'public') != 'public' or not (hostname == suffix or hostname.endswith('.' + suffix)):
        raise ValueError(f'Hostname {hostname} is outside public zone {dns_zone}')
    startup = render_hub_startup(listen_port=PORT, first_start_script=first_start_script)
    if len(startup.encode('utf-8')) > 256 * 1024:
        raise ValueError('Rendered startup script exceeds the Compute metadata value limit (256 KiB)')
    hook_hash = hashlib.sha256(first_start_script.encode()).hexdigest() if first_start_script else ''
    instances = compute.InstancesClient()
    vm_scope = {'project': project, 'zone': zone}
    vm = _lookup(instances.get, **vm_scope, instance=HUB_NAME)
    if vm and vm.labels.get('agoge-role') != LABELS['agoge-role']:
        raise ValueError(f'Existing instance {HUB_NAME} is not owned by the shared WireGuard setup')

    dns_manager = DnsManager(env_dict={
        **vm_scope, 'region': region, 'parent_project': project, 'parent_dnszone': dns_zone,
        'parent_dns_suffix': suffix,
    })
    addresses = compute.AddressesClient()
    address_scope = {'project': project, 'region': region}
    address_marker = f'Agoge shared WireGuard hub ({project}/{zone})'
    records = _ipv4_records(dns_manager, hostname)
    if records:
        reserved = _lookup(addresses.get, **address_scope, address=HUB_NAME)
        if not reserved or not _owns_address(reserved, address_marker) or (
            len(records) != 1 or records[0].get('rrdatas') != [reserved.address]
        ):
            raise ValueError(f'DNS record {hostname} already points to a different address')

    _ensure_ingress(project, zone, network_ref, managed_links=managed_links)
    # Regional address insert defaults to IPv4 and can omit labels from the saved resource.
    address = _ensure(addresses, 'address', address_scope, compute.Address(
        name=HUB_NAME, description=address_marker, labels=LABELS,
        address_type='EXTERNAL', network_tier='PREMIUM',
    ))
    instance_ref = f'projects/{project}/zones/{zone}/instances/{HUB_NAME}'
    if (
        not _owns_address(address, address_marker) or address.address_type != 'EXTERNAL'
        or address.network_tier != 'PREMIUM' or ipaddress.ip_address(address.address).version != 4
        or any(not _reference_matches(user, instance_ref) for user in address.users)
    ):
        raise ValueError(f'Existing regional address {HUB_NAME} is not the expected hub reservation')
    ip = address.address
    if vm is None:
        nic = compute.NetworkInterface(
            network=network_ref, access_configs=[compute.AccessConfig(name='External NAT', type_='ONE_TO_ONE_NAT',
                                                                      nat_i_p=ip, network_tier='PREMIUM')],
        )
        if subnet_ref:
            nic.subnetwork = subnet_ref
        metadata = {'startup-script': startup, 'enable-oslogin': 'TRUE', 'block-project-ssh-keys': 'TRUE',
                    'enable-guest-attributes': 'TRUE'}
        if hook_hash:
            metadata['agoge-first-start-sha256'] = hook_hash
        instance = compute.Instance(
            name=HUB_NAME, labels=LABELS, tags=compute.Tags(items=[HUB_NAME]),
            machine_type=f'zones/{zone}/machineTypes/{INSTANCE_TYPE}',
            disks=[_boot_disk(compute.DisksClient(), project, zone)], network_interfaces=[nic],
            metadata=compute.Metadata(items=[compute.Items(key=k, value=v) for k, v in metadata.items()]),
            service_accounts=[], deletion_protection=True,
        )
        vm = _ensure(instances, 'instance', vm_scope, instance)
    _check_vm(vm, network_ref, subnet_ref, ip, hook_hash)
    if managed_links:
        _upgrade_agent(instances, vm_scope, vm)
    if not dns_manager.add_dns_record(hostname, ip_address=ip, replace_existing=False):
        raise RuntimeError(f'Could not publish {hostname} in {project}/{dns_zone}')
    # An IPv6 RRset can coexist with A and can appear after the initial check.
    _ipv4_records(dns_manager, hostname)
    return {'instance': HUB_NAME, 'zone': zone, 'address': ip, 'hostname': hostname, 'port': PORT}
