"""Manage physical lab registrations in the WireGuard hub's transactional state."""

import json
import re

from .hub_config import private_network, public_key


LABS_FIELD = 'hub_labs'
KIT_ID = re.compile(r'[a-z][a-z0-9-]{0,39}')
PROJECT_ID = re.compile(r'[a-z][a-z0-9-]{4,28}[a-z0-9]')
MQTT_TOPIC_ID = re.compile(r'9[0-9]{4}')
RELAY_PORTS = range(52000, 53000)
CATALOG_BYTES = 240 * 1024


class LabConflict(ValueError):
    """The registration conflicts with a reserved address, key, or active connection."""


def validate_tenants(tenants):
    if not isinstance(tenants, dict) or len(tenants) > 1000:
        raise ValueError('Configure a mapping of child project IDs to controller service accounts.')
    for project, account in tenants.items():
        if (not isinstance(project, str) or not PROJECT_ID.fullmatch(project)
                or not isinstance(account, str) or not re.fullmatch(
                    r'[a-z][a-z0-9-]{4,28}[a-z0-9]@' + re.escape(project) + r'\.iam\.gserviceaccount\.com',
                    account,
                )):
            raise ValueError('Each controller service account must belong to its configured child project.')
    return dict(tenants)


def parse_tenants(value):
    return validate_tenants(json.loads(value or '{}'))


def authorized_sites(state, tenants, legacy_sites=()):
    """Resolve current controller grants from the same snapshot used to claim a link."""
    labs = state.get(LABS_FIELD, {})
    sites = [site for site in legacy_sites if site['kit_id'] not in labs]
    for lab in labs.values():
        if not lab['enabled'] or not lab.get('physical_key'):
            continue
        projects = tenants if lab['projects'] is None else lab['projects']
        for project in projects:
            account = tenants.get(project)
            if account:
                sites.append({
                    'project': project, 'service_account': account, 'kit_id': lab['kit_id'],
                    'port': lab['port'], 'physical_key': lab['physical_key'],
                    'equipment_subnet': lab['equipment_subnet'],
                })
    return sites


class PhysicalLabs:
    def __init__(self, project, tenants, legacy_sites=(), *, registry=None):
        if registry is None:
            from .hub_control import Registry

            registry = Registry(project)
        self.registry = registry
        self.tenants = validate_tenants(tenants)
        self.legacy_sites = tuple(legacy_sites)

    def list_labs(self):
        return sorted(self.registry.snapshot().get(LABS_FIELD, {}).values(),
                      key=lambda lab: (lab['name'].casefold(), lab['kit_id']))

    def save(self, kit_id, *, name, physical_key=None, equipment_subnet=None, projects, enabled=True,
             create_only=False, mqtt_topic_id=None):
        if not isinstance(kit_id, str) or not KIT_ID.fullmatch(kit_id):
            raise ValueError('Use a lab ID of up to 40 lowercase letters, numbers and hyphens, starting with a letter.')
        name = name.strip() if isinstance(name, str) else ''
        if not name or len(name) > 80 or not name.isprintable() or type(enabled) is not bool:
            raise ValueError('Use a printable lab name of up to 80 characters and a valid enabled setting.')
        if mqtt_topic_id is not None and (
            not isinstance(mqtt_topic_id, str) or (mqtt_topic_id and not MQTT_TOPIC_ID.fullmatch(mqtt_topic_id))
        ):
            raise ValueError('Enter a five-digit MQTT topic ID from 90000 to 99999.')
        if bool(physical_key) != bool(equipment_subnet):
            raise ValueError('Enter both the WireGuard public key and equipment subnet, or leave both blank.')
        key = public_key(physical_key) if physical_key else None
        subnet = str(private_network(equipment_subnet)) if equipment_subnet else None
        if not self.tenants:
            raise ValueError('Configure at least one child project on the private WireGuard controller first.')
        if projects is not None and (
            not isinstance(projects, (list, tuple)) or not projects
            or any(not isinstance(project, str) or project not in self.tenants for project in projects)
        ):
            raise ValueError('Select one or more approved child projects or choose all approved projects.')
        selected = None if projects is None else sorted(set(projects))
        result = None

        def update(state):
            nonlocal result
            labs = state.get(LABS_FIELD, {})
            current = labs.get(kit_id)
            if current and create_only:
                raise LabConflict('This lab ID is already registered. Use Edit lab to change it.')
            current_topic_id = current.get('mqtt_topic_id') if current else None
            topic_id = current_topic_id if mqtt_topic_id is None else mqtt_topic_id
            if current_topic_id and topic_id != current_topic_id:
                raise LabConflict('The MQTT topic ID is fixed after it is assigned to a physical lab.')
            if not key and not topic_id:
                raise ValueError('Configure WireGuard or enter an MQTT topic ID for this physical lab.')
            older = [site for site in self.legacy_sites if site['kit_id'] == kit_id]
            unadopted = [site for site in self.legacy_sites if site['kit_id'] != kit_id and site['kit_id'] not in labs]
            other_labs = [lab for lab in labs.values() if lab['kit_id'] != kit_id]
            if topic_id and any(lab.get('mqtt_topic_id') == topic_id for lab in other_labs):
                raise LabConflict('That MQTT topic ID is already assigned to another physical lab.')
            links = state.get('hub_links', {}).values()
            if key and (key == state.get('hub_public_key')
                        or any(row['cloud_key'] == key for row in links)
                        or any(row['physical_key'] == key for row in (*other_labs, *unadopted))):
                raise LabConflict('That public key is already in use by the hub, a lab, or a gateway.')
            if current and current['port'] is not None:
                port = current['port']
            elif older:
                port = older[0]['port']
                if any((site['port'], site['physical_key'], site['equipment_subnet']) != (port, key, subnet)
                       for site in older):
                    raise LabConflict('Use the legacy lab’s existing public key and subnet to adopt its registration.')
                if any(row['port'] == port for row in (*other_labs, *unadopted)):
                    raise LabConflict('The legacy port is shared with another registration. Resolve its alias before adopting it.')
            elif key:
                reserved = {row['port'] for row in (*labs.values(), *self.legacy_sites, *links)}
                port = next((candidate for candidate in RELAY_PORTS if candidate not in reserved), None)
                if port is None:
                    raise LabConflict('No WireGuard relay ports are available.')
            else:
                port = None
            result = {
                'kit_id': kit_id, 'name': name, 'port': port, 'physical_key': key,
                'equipment_subnet': subnet, 'projects': selected, 'enabled': enabled,
            }
            if topic_id:
                result['mqtt_topic_id'] = topic_id
            if result == current:
                return None
            for row in links:
                if row['kit_id'] != kit_id or row['port'] != port:
                    continue
                project = row['project']
                if (not enabled or self.tenants.get(project) != row['service_account']
                        or (selected is not None and project not in selected)
                        or (key, subnet) != (row['physical_key'], row['equipment_subnet'])):
                    raise LabConflict('Stop the active connection before changing its lab registration.')
            updated = {**labs, kit_id: result}
            if len(json.dumps(updated, separators=(',', ':')).encode()) > CATALOG_BYTES:
                raise LabConflict('The WireGuard lab catalog has reached its storage limit.')
            return {LABS_FIELD: updated}

        self.registry.change(update)
        return result
