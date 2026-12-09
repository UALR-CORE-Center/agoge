"""Public enrollment information shared by the installer and the private controller."""
import base64
import ipaddress
import re

PRIVATE = tuple(map(ipaddress.IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
TUNNEL = ipaddress.IPv4Network('10.254.254.0/30')


def public_key(value):
    if not isinstance(value, str) or len(value) != 44:
        raise ValueError('Expected a WireGuard public key.')
    raw = base64.b64decode(value, validate=True)
    if len(raw) != 32 or not any(raw) or base64.b64encode(raw).decode() != value:
        raise ValueError('Invalid WireGuard public key.')
    return value


def private_network(value):
    if not isinstance(value, str):
        raise ValueError('Expected a private IPv4 subnet.')
    net = ipaddress.IPv4Network(value, strict=True)
    if str(net) != value or net.overlaps(TUNNEL) or not any(net.subnet_of(block) for block in PRIVATE):
        raise ValueError('Expected an RFC1918 network outside the tunnel subnet.')
    return net


def validate_sites(sites):
    """Several tenants can share a router, but its port and key must be unambiguous."""
    if not isinstance(sites, list) or len(sites) > 1000:
        raise ValueError('Provide a JSON array of at most 1000 authorized site registrations.')
    identities, ports, keys = set(), {}, {}
    for site in sites:
        if not isinstance(site, dict) or set(site) != {
            'project', 'service_account', 'kit_id', 'port', 'physical_key', 'equipment_subnet'
        }:
            raise ValueError('Specify project, service_account, kit_id, port, physical_key and equipment_subnet.')
        project, kit, port = site['project'], site['kit_id'], site['port']
        if (not isinstance(project, str) or not re.fullmatch('[a-z][a-z0-9-]{4,28}[a-z0-9]', project)
                or not isinstance(kit, str) or not re.fullmatch('[a-z][a-z0-9-]{0,39}', kit)
                or not isinstance(site['service_account'], str) or not re.fullmatch(
                    r'[a-z][a-z0-9-]{4,28}[a-z0-9]@' + re.escape(project) + r'\.iam\.gserviceaccount\.com',
                    site['service_account'])):
            raise ValueError('Each site requires a valid project, tenant service account and physical lab ID.')
        if type(port) is not int or not 52000 <= port <= 52999:
            raise ValueError('Select one fixed UDP port from 52000 through 52999 for each physical lab.')
        key, lan = public_key(site['physical_key']), private_network(site['equipment_subnet'])
        if ((project, kit) in identities or ports.setdefault(port, (key, lan)) != (key, lan)
                or keys.setdefault(key, port) != port):
            raise ValueError('Use one registration per tenant and kit, and one port per physical key and LAN.')
        identities.add((project, kit))
    return sites
