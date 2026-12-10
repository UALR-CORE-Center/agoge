from base64 import b64encode
from copy import deepcopy

import pytest

from shared_manager.physical_labs import LABS_FIELD, LabConflict, PhysicalLabs, authorized_sites, parse_tenants


TENANTS = {project: f'agoge-service@{project}.iam.gserviceaccount.com' for project in ('campus-a', 'campus-b')}
SUBNET = '192.168.50.0/24'
KEY = b64encode(b'A' * 32).decode()
SECOND_KEY = b64encode(b'B' * 32).decode()
CLOUD_KEY = b64encode(b'C' * 32).decode()


class InMemoryRegistry:
    def __init__(self):
        self.state = {}

    def snapshot(self):
        return deepcopy(self.state)

    def change(self, update):
        patch = update(self.snapshot())
        self.state.update(patch or {})


@pytest.fixture
def manager():
    return PhysicalLabs('agoge-shared', TENANTS, registry=InMemoryRegistry())


def save(manager, kit_id='lab-a', **changes):
    options = dict(name='Physical lab', physical_key=KEY, equipment_subnet=SUBNET, projects=None)
    return manager.save(kit_id, **(options | changes))


def test_reserves_unique_ports_and_supports_all_or_selected_tenants(manager):
    lab = save(manager, projects=['campus-a'])
    other = save(manager, 'lab-b', physical_key=SECOND_KEY)
    assert (lab['port'], other['port']) == (52000, 52001)
    state = manager.registry.snapshot()
    assert [lab['kit_id'] for lab in manager.list_labs()] == ['lab-a', 'lab-b']
    grants = authorized_sites(state, TENANTS)
    assert {(grant['kit_id'], grant['project']) for grant in grants} == {
        ('lab-a', 'campus-a'), ('lab-b', 'campus-a'), ('lab-b', 'campus-b'),
    }
    assert all(grant['service_account'] == TENANTS[grant['project']] for grant in grants)
    assert authorized_sites(state, {}) == []


def test_active_port_holds_key_subnet_and_tenant_access_until_release(manager):
    save(manager)
    state = manager.registry.state
    [tenant] = [site for site in authorized_sites(state, TENANTS) if site['project'] == 'campus-b']
    state['hub_links'] = {'pending': {**tenant, 'cloud_key': CLOUD_KEY}}
    for change in (dict(enabled=False), dict(projects=['campus-a']), dict(physical_key=SECOND_KEY),
                   dict(equipment_subnet='192.168.60.0/24')):
        with pytest.raises(LabConflict, match='Stop the active connection'):
            save(manager, **change)
    assert save(manager, name='Renamed Physical Lab')['name'] == 'Renamed Physical Lab'
    with pytest.raises(LabConflict, match='already in use'):
        save(manager, 'lab-cloud', physical_key=CLOUD_KEY)
    state['hub_links'].clear()
    assert save(manager, enabled=False)['port'] == 52000
    assert authorized_sites(state, TENANTS) == []


def test_rejects_duplicate_or_unapproved_registration(manager):
    save(manager)
    with pytest.raises(LabConflict, match='already in use'):
        save(manager, 'lab-b')
    with pytest.raises(ValueError, match='approved child projects'):
        save(manager, 'lab-b', physical_key=SECOND_KEY, projects=['other-tenant'])
    with pytest.raises(ValueError, match='approved child projects'):
        save(manager, 'lab-b', physical_key=SECOND_KEY, projects=[])
    with pytest.raises(ValueError, match='RFC1918'):
        save(manager, 'lab-b', physical_key=SECOND_KEY, equipment_subnet='203.0.113.0/24')
    assert set(manager.registry.snapshot()[LABS_FIELD]) == {'lab-a'}


def test_mqtt_topic_id_is_unique_even_when_disabled_and_stays_fixed(manager):
    save(manager)
    assert save(manager, mqtt_topic_id='90001')['mqtt_topic_id'] == '90001'
    assert save(manager, enabled=False)['mqtt_topic_id'] == '90001'
    for topic_id in ('90002', ''):
        with pytest.raises(LabConflict, match='is fixed'):
            save(manager, mqtt_topic_id=topic_id)
    with pytest.raises(LabConflict, match='assigned to another physical lab'):
        save(manager, 'lab-b', physical_key=SECOND_KEY, mqtt_topic_id='90001')
    with pytest.raises(ValueError, match='five-digit MQTT topic ID'):
        save(manager, 'lab-b', physical_key=SECOND_KEY, mqtt_topic_id='80001')
    assert save(manager, 'lab-b', physical_key=SECOND_KEY, mqtt_topic_id='90002')['mqtt_topic_id'] == '90002'


def test_mqtt_only_lab_can_add_wireguard_later(manager):
    with pytest.raises(ValueError, match='both the WireGuard public key'):
        save(manager, physical_key=None, mqtt_topic_id='90001')
    with pytest.raises(ValueError, match='Configure WireGuard or enter'):
        save(manager, physical_key=None, equipment_subnet=None)
    lab = save(manager, physical_key=None, equipment_subnet=None, mqtt_topic_id='90001')
    assert lab['port'] is None
    assert authorized_sites(manager.registry.snapshot(), TENANTS) == []
    lab = save(manager)
    assert lab['port'] == 52000
    assert lab['mqtt_topic_id'] == '90001'
    assert len(authorized_sites(manager.registry.snapshot(), TENANTS)) == 2


def test_adopts_legacy_registration_without_changing_existing_port():
    legacy = [{
        'kit_id': 'lab-a', 'project': 'campus-a', 'service_account': TENANTS['campus-a'],
        'port': 52002, 'physical_key': KEY, 'equipment_subnet': SUBNET,
    }]
    manager = PhysicalLabs('agoge-shared', TENANTS, legacy, registry=InMemoryRegistry())
    with pytest.raises(LabConflict, match='existing public key'):
        save(manager, physical_key=SECOND_KEY)
    assert save(manager)['port'] == 52002
    assert len(authorized_sites(manager.registry.snapshot(), TENANTS, legacy)) == 2
    assert save(manager, enabled=False)['port'] == 52002
    assert authorized_sites(manager.registry.snapshot(), TENANTS, legacy) == []


def test_tenant_config_rejects_cross_project_service_account():
    with pytest.raises(ValueError, match='belong'):
        parse_tenants('{"campus-a":"agoge-service@campus-b.iam.gserviceaccount.com"}')
