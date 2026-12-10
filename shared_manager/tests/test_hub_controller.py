"""Offline control-plane and data-plane contract tests for overlapping community labs."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from shared_manager import controller, hub_control as control, hub_status
from shared_manager.hub_config import validate_sites
from shared_manager.lifecycle import Target


def key(byte):
    return base64.b64encode(bytes([byte]) * 32).decode()


def site(i):
    project = f'tenant-{i}'
    return dict(project=project, kit_id='water', port=52000+i, physical_key=key(i),
                equipment_subnet='192.168.1.0/24', service_account=f'agoge-service@{project}.iam.gserviceaccount.com')


def link(i):
    record = site(i)
    record.pop('service_account')
    # Both tenants use identical Unit IDs and private networks.
    return dict(record, unit_id='abcdefghij', session='a'*32, cloud_key=key(i+20), hub_public_key=key(77),
                expires=2000, student_subnets=['10.1.0.0/24'])


class FakeRegistry:
    def __init__(self):
        self.state = {'revision': 11, 'mqtt': 'unchanged'}

    def change(self, callback):
        patch = callback(deepcopy(self.state))
        if patch:
            self.state.update(deepcopy(patch))
        return patch

    def snapshot(self):
        return deepcopy(self.state)


class Compute:
    def __init__(self, clock):
        self.vm = dict(status='TERMINATED', labels={'agoge-role': 'wireguard-hub'},
                       metadata=dict(fingerprint='abcd', items=[
                           dict(key='enable-guest-attributes', value='TRUE'),
                           dict(key='startup-script', value='keep this')]))
        self.power = []
        self.writes = 0
        self.applied = True
        self.telemetry = True
        self.clock = clock
        self.counters = {}

    def instances(self):
        return self

    def get(self, **kwargs):
        return Mock(execute=lambda: deepcopy(self.vm))

    def setMetadata(self, body, **kwargs):
        assert body['fingerprint'] == self.vm['metadata']['fingerprint']
        self.writes += 1
        self.vm['metadata'] = dict(body, fingerprint=f'next{self.writes}')
        return Mock()

    @property
    def manifest(self):
        value = next((i['value'] for i in self.vm['metadata']['items'] if i['key'] == control.METADATA_KEY), None)
        return json.loads(value) if value else dict(revision='', links=[])

    def start(self, **kwargs):
        assert self.manifest['links']
        self.vm['status'] = 'RUNNING'
        self.vm['lastStartTimestamp'] = datetime.fromtimestamp(self.clock(), tz=timezone.utc).isoformat()
        self.power.append('start')
        return Mock()

    def stop(self, **kwargs):
        self.vm['status'] = 'TERMINATED'
        self.power.append('stop')
        return Mock()

    def getGuestAttributes(self, queryPath, **kwargs):
        assert queryPath == 'agoge-hub/status'
        payload = dict(revision=self.manifest['revision'] if self.applied else 'stale',
                       public_key=key(77), refreshed_at=int(self.clock()),
                       links=[dict(port=x['port'], cloud_handshake=0, physical_handshake=0)
                              for x in self.manifest['links'] if x['expires'] > self.clock()])
        if self.telemetry:
            payload['boot_id'] = f'00000000-0000-4000-8000-{self.power.count("start") + 1:012}'
            for row in payload['links']:
                cloud, physical = self.counters.get(row['port'], (0, 0))
                row.update(cloud_received_bytes=cloud, physical_received_bytes=physical)
        return Mock(execute=lambda: {'queryValue': {'items': [
            {'namespace': 'agoge-hub', 'key': 'status', 'value': json.dumps(payload)}]}})


@pytest.fixture
def env(monkeypatch):
    now = [1000]
    clock = lambda: now[0]
    def wait(seconds):
        now[0] += seconds
    db = FakeRegistry()
    api = Compute(clock)
    monkeypatch.setattr(hub_status, 'time', SimpleNamespace(time=clock))
    target = Target('wireguard', 'central', 'us-central1-a', 'agoge-wireguard-hub')
    machine = control.Machine(target, api, clock, wait)
    hub = control.Hub(validate_sites([site(1), site(2)]), db, machine, clock)

    def invoke(action, i=1, **changes):
        hub.run(action, site(i)['service_account'], dict(link(i), **changes))

    return invoke, db.state, api, now, hub


def test_overlapping_sites_keep_hub_running_until_idle(env):
    invoke, state, api, now, _ = env
    invoke('acquire')
    invoke('acquire')
    assert api.writes == 1 and len(state['hub_links']) == 1
    invoke('acquire', 2)
    assert [pair['port'] for pair in api.manifest['links']] == [52001, 52002]
    assert all('session' not in pair and 'project' not in pair for pair in api.manifest['links'])
    assert api.manifest['revision'] == state['hub_revision']
    invoke('release')
    invoke('release')
    assert api.power == ['start'] and len(state['hub_links']) == 1
    assert api.manifest['links'][0]['cloud_key'] == link(2)['cloud_key']
    invoke('release', 2)
    invoke('reconcile')
    assert api.power == ['start'] and not api.manifest['links']
    now[0] += control.IDLE_SECONDS - 1
    invoke('reconcile')
    assert api.power == ['start']
    now[0] += 1
    invoke('reconcile')
    assert api.power == ['start', 'stop']
    assert state['hub_links'] == {} and not state['hub_pending']
    assert state['revision'] == 11 and state['mqtt'] == 'unchanged'
    assert dict(key='startup-script', value='keep this') in api.vm['metadata']['items']


@pytest.mark.parametrize('counters', [(64, 0), (0, 64)])
def test_either_peer_keepalive_delays_shutdown_until_full_idle_window(env, counters):
    invoke, state, api, now, _ = env
    invoke('acquire', expires=20000)
    invoke('reconcile')
    now[0] += control.IDLE_SECONDS - 1
    api.counters[52001] = counters
    invoke('reconcile')
    assert state['hub_idle']['last_activity_at'] == now[0]
    now[0] += control.IDLE_SECONDS - 1
    invoke('reconcile')
    assert api.power == ['start']
    now[0] += 1
    invoke('reconcile')
    assert api.power == ['start', 'stop']
    assert len(state['hub_links']) == 1

    # Neither a maintenance heartbeat nor a scheduler tick wakes the hub.
    invoke('refresh', expires=20000)
    invoke('reconcile')
    assert api.power == ['start', 'stop']
    invoke('acquire', expires=20000)
    assert api.power == ['start', 'stop', 'start']
    invoke('reconcile')
    assert state['hub_idle']['last_activity_at'] == now[0]


def test_existing_running_hub_with_no_leases_stops_after_healthy_idle(env):
    invoke, state, api, now, _ = env
    api.vm['status'] = 'RUNNING'
    invoke('reconcile')
    assert state['hub_idle']['received'] == {}
    now[0] += control.IDLE_SECONDS
    invoke('reconcile')
    assert api.power == ['stop']


def test_missing_counter_telemetry_never_stops_the_hub(env):
    invoke, state, api, now, _ = env
    api.vm['status'] = 'RUNNING'
    invoke('reconcile')
    observed = deepcopy(state['hub_idle'])
    api.telemetry = False
    now[0] += 3 * 3600
    invoke('reconcile')
    assert state['hub_idle'] == observed
    assert not api.power and api.vm['status'] == 'RUNNING'


def test_previous_boot_report_is_never_used_before_current_telemetry(env, monkeypatch):
    invoke, state, api, now, hub = env
    api.vm['status'] = 'RUNNING'
    invoke('reconcile')
    now[0] += control.IDLE_SECONDS + 2
    before_restart = api.getGuestAttributes('agoge-hub/status').execute()
    api.vm['lastStartTimestamp'] = datetime.fromtimestamp(now[0] + 1, tz=timezone.utc).isoformat()
    now[0] += 5
    monkeypatch.setattr(api, 'getGuestAttributes', Mock(return_value=Mock(execute=lambda: before_restart)))
    assert hub.machine.observe() == ('RUNNING', {})
    invoke('reconcile')
    assert not api.power


def test_stale_stop_refresh_and_delayed_first_in_cannot_reopen_or_displace(env):
    invoke, state, api, _, _ = env
    invoke('acquire')
    invoke('release')
    invoke('refresh')
    with pytest.raises(control.Conflict):
        invoke('acquire')
    invoke('acquire', session='b'*32)
    invoke('release')
    invoke('refresh', expires=9999)
    assert len(state['hub_links']) == 1 and api.manifest['links'][0]['expires'] == 2000
    assert api.power == ['start']


def test_expiry_heartbeat_and_removed_site_reconcile(env):
    invoke, state, api, now, hub = env
    invoke('acquire')
    invoke('acquire', 2, expires=100000)
    now[0] = 2100
    invoke('reconcile')
    assert len(state['hub_links']) == 1 and api.power == ['start']
    invoke('reconcile')
    now[0] = 7000
    invoke('refresh', 2, expires=100000)
    assert api.manifest['links'][0]['expires'] == 7000 + control.HEARTBEAT_LIMIT
    now[0] += control.HEARTBEAT_LIMIT + 1
    invoke('reconcile')
    invoke('reconcile')
    assert api.power[-1] == 'stop'
    invoke('acquire', 2, session='z'*32, expires=100000)
    hub.sites.clear()
    invoke('reconcile')
    invoke('reconcile')
    now[0] += control.IDLE_SECONDS
    invoke('reconcile')
    assert api.power == ['start', 'stop'] * 2


def test_operator_checkout_lock_and_concurrent_start_are_mutually_exclusive(env):
    invoke, state, api, now, _ = env
    state['owner_sub'] = 'maintainer'
    with pytest.raises(control.Conflict):
        invoke('acquire')
    invoke('reconcile')
    del state['owner_sub']
    state.update(hub_busy_until=now[0]+10)
    with pytest.raises(control.Busy):
        invoke('acquire')
    assert api.power == []
    now[0] += 11
    invoke('acquire')
    assert api.power == ['start']


def test_partial_failure_retries_guest_confirmation_without_duplicate_start(env):
    invoke, state, api, _, _ = env
    api.applied = False
    with pytest.raises(control.Unavailable):
        invoke('acquire')
    assert state['hub_pending'] and not state['hub_busy']
    assert list(state['hub_links'].values())[0]['phase'] == 'starting'
    api.applied = True
    invoke('reconcile')
    assert not state['hub_pending'] and api.power == ['start']
    assert list(state['hub_links'].values())[0]['phase'] == 'active'


def test_interrupted_link_release_repairs_manifest_and_keeps_hub_on(env):
    invoke, state, api, now, _ = env
    invoke('acquire')
    api.vm['labels'] = {}
    with pytest.raises(control.Unavailable):
        invoke('release')
    assert state['hub_pending'] and not state['hub_links'] and 'stop' not in api.power
    api.vm['labels'] = {'agoge-role': 'wireguard-hub'}
    invoke('reconcile')
    invoke('reconcile')
    assert api.power == ['start'] and not api.manifest['links']
    now[0] += control.IDLE_SECONDS
    invoke('reconcile')
    assert api.power == ['start', 'stop'] and not state['hub_pending']


@pytest.mark.parametrize('bad', [dict(port=52002), dict(physical_key=key(2)), dict(cloud_key=key(2)),
    dict(equipment_subnet='10.22.0.0/24'), dict(student_subnets=['192.168.1.0/25']),
    dict(student_subnets=['0.0.0.0/0']), dict(expires=float('nan')), dict(expires=900)])
def test_untrusted_tenant_payload_never_changes_the_vm(env, bad):
    invoke, state, api, _, _ = env
    with pytest.raises((control.Conflict, ValueError)):
        invoke('acquire', **bad)
    assert not api.power and not api.writes and 'hub_links' not in state


def test_cross_project_principal_and_shared_port_conflict(env):
    invoke, state, api, _, hub = env
    with pytest.raises(PermissionError):
        hub.run('acquire', site(2)['service_account'], link(1))
    hub.sites[('tenant-2', 'water')].update(physical_key=key(1), port=52001)
    invoke('acquire')
    with pytest.raises(control.Conflict):
        invoke('acquire', 2, physical_key=key(1), port=52001)
    assert api.writes == 1


def test_signed_caller_and_scheduler_are_distinct(monkeypatch, env):
    _, _, api, _, hub = env
    monkeypatch.setenv('AGOGE_HUB_AUDIENCE', 'https://controller')
    monkeypatch.setenv('AGOGE_HUB_SCHEDULER', 'scheduled@example.com')
    monkeypatch.setattr(controller, 'controller', lambda: hub)
    claims = {'email': site(1)['service_account'], 'email_verified': True}
    verify = Mock(return_value=claims)
    monkeypatch.setattr(controller.id_token, 'verify_oauth2_token', verify)
    client = controller.app.test_client()
    assert client.post('/acquire', json=link(1)).status_code == 403
    headers = {'X-Agoge-Identity': 'signed'}
    assert client.post('/acquire', headers=headers, json=link(2)).status_code == 403
    assert client.post('/reconcile', headers=headers).status_code == 403
    assert client.post('/acquire', headers=headers, json=link(1)).status_code == 200
    assert verify.call_args.kwargs['audience'] == 'https://controller'
    claims['email'] = 'scheduled@example.com'
    assert client.post('/reconcile', headers={'Authorization': 'Bearer oidc'}).status_code == 200
    assert client.post('/release', headers=headers, json=link(1)).status_code == 403
    assert api.power == ['start']


def test_central_lab_is_discoverable_and_exclusive_across_authorized_tenants(monkeypatch, env):
    _, state, api, _, hub = env
    hub.sites.clear()
    hub.tenants = {site(i)['project']: site(i)['service_account'] for i in (1, 2, 3)}
    hub.hub_public_key = key(77)
    state['hub_labs'] = {'water': dict(
        kit_id='water', name='Water system', port=52001, physical_key=key(1),
        equipment_subnet='192.168.1.0/24', projects=['tenant-1', 'tenant-2'], enabled=True,
    )}
    monkeypatch.setattr(controller, 'controller', lambda: hub)
    monkeypatch.setattr(controller, 'identity', lambda: site(1)['service_account'])
    client = controller.app.test_client()
    assert client.post('/labs', json={'project': 'tenant-2'}).status_code == 403
    assert client.post('/labs', json={'project': 'tenant-1', 'port': 52001}).status_code == 400
    expected = {'kit_id': 'water', 'name': 'Water system', 'port': 52001, 'physical_key': key(1),
                'equipment_subnet': '192.168.1.0/24', 'hub_public_key': key(77), 'available': True}
    assert client.post('/labs', json={'project': 'tenant-1'}).get_json() == {'ok': True, 'labs': [expected]}
    assert api.writes == 0 and not api.power
    assert hub.list_labs(site(3)['service_account'], 'tenant-3') == []

    assert client.post('/acquire', json=link(1)).status_code == 200
    competing = dict(link(2), physical_key=key(1), port=52001)
    assert hub.list_labs(site(2)['service_account'], 'tenant-2') == [dict(expected, available=False)]
    with pytest.raises(control.Conflict, match='already in use'):
        hub.run('acquire', site(2)['service_account'], competing)
    hub.run('release', site(1)['service_account'], link(1))
    hub.run('acquire', site(2)['service_account'], competing)
    assert api.manifest['links'][0]['cloud_key'] == link(2)['cloud_key']


def test_central_acquisition_uses_live_catalog_and_pinned_hub_key(env):
    _, state, api, _, hub = env
    hub.tenants = {site(1)['project']: site(1)['service_account']}
    hub.hub_public_key = key(77)
    state['hub_labs'] = {'water': dict(
        kit_id='water', name='Water system', port=52001, physical_key=key(1),
        equipment_subnet='192.168.1.0/24', projects=None, enabled=True,
    )}
    with pytest.raises(control.Conflict, match='hub key'):
        hub.run('acquire', site(1)['service_account'], dict(link(1), hub_public_key=key(90)))
    state['hub_labs']['water']['enabled'] = False
    with pytest.raises(PermissionError):
        hub.run('acquire', site(1)['service_account'], link(1))
    assert hub.list_labs(site(1)['service_account'], 'tenant-1') == []
    assert api.writes == 0


def test_digital_twin_catalog_is_tenant_scoped_and_independent_of_wireguard(monkeypatch, env):
    _, state, api, _, hub = env
    hub.tenants = {site(i)['project']: site(i)['service_account'] for i in (1, 2)}
    assert hub.hub_public_key is None
    mqtt_only = {
        'kit_id': 'water', 'name': 'Water system', 'mqtt_topic_id': '90001',
        'enabled': True, 'projects': ['tenant-1'], 'physical_key': None,
    }
    state['hub_labs'] = {
        'water': mqtt_only,
        'disabled': dict(mqtt_only, kit_id='disabled', enabled=False, mqtt_topic_id='90002'),
        'wireguard': dict(mqtt_only, kit_id='wireguard', mqtt_topic_id=None, physical_key=key(1)),
    }
    monkeypatch.setattr(controller, 'controller', lambda: hub)
    monkeypatch.setattr(controller, 'identity', lambda: site(1)['service_account'])
    client = controller.app.test_client()
    assert client.post('/digital-twin-labs', json={'project': 'tenant-2'}).status_code == 403
    assert client.post('/digital-twin-labs', json={'project': 'tenant-1', 'kit_id': 'water'}).status_code == 400
    assert client.post('/digital-twin-labs', json={'project': 'tenant-1'}).get_json() == {
        'ok': True, 'labs': [{'id': 'water', 'name': 'Water system', 'mqtt_topic_id': '90001'}],
    }
    assert hub.list_digital_twin_labs(site(2)['service_account'], 'tenant-2') == []
    assert api.writes == 0 and not api.power


def test_guest_status_invalid_or_expired_is_unavailable(env, monkeypatch):
    invoke, _, api, _, hub = env
    invoke('acquire')
    result = api.getGuestAttributes('agoge-hub/status').execute()
    monkeypatch.setattr(api, 'getGuestAttributes', lambda **kw: Mock(execute=lambda: result))
    target = hub.machine.target
    assert hub_status.read_status(target, api)['revision'] == api.manifest['revision']
    item = result['queryValue']['items'][0]
    item['value'] = json.dumps(dict(json.loads(item['value']), refreshed_at=1))
    assert hub_status.read_status(target, api) == {}
    item['value'] = 'invalid'
    assert hub_status.read_status(target, api) == {}


@pytest.mark.parametrize('change', [dict(physical_key=key(1)), dict(port=52001), dict(port=51820),
                                    dict(service_account=site(1)['service_account']), dict(private_key='secret')])
def test_ambiguous_or_unsafe_enrollment_rejected(change):
    with pytest.raises(ValueError):
        validate_sites([site(1), dict(site(2), **change)])


def test_tenant_to_guest_pairing_contract(monkeypatch, env):
    """Exercise both sides of the HTTP contract and parse the actual guest manifest."""
    from build_files.server_config.shared_wireguard.hub_agent import validate_links
    from common.services import wireguard_hub as tenant

    _, _, api, now, hub = env
    url = 'https://agoge-hub-controller-123456789.us-central1.run.app'
    monkeypatch.setenv('AGOGE_HUB_AUDIENCE', url)
    monkeypatch.setattr(controller, 'controller', lambda: hub)
    monkeypatch.setattr(controller.id_token, 'verify_oauth2_token',
                        lambda token, *args, **kw: {'email': token, 'email_verified': True})
    settings = Mock()
    settings.return_value.get.return_value.to_dict.return_value = {'controller_url': url}
    monkeypatch.setattr(tenant, 'settings_ref', settings)
    web = controller.app.test_client()

    def post(endpoint, json, headers, **kwargs):
        assert endpoint.startswith(url + '/') and not kwargs['allow_redirects']
        response = web.post(endpoint[len(url):], json=json, headers=headers)
        return Mock(status_code=response.status_code, json=response.get_json)

    monkeypatch.setattr(tenant.requests, 'post', post)
    sessions = []
    for i in (1, 2):
        row = link(i)
        client = tenant.HubClient({'project': row['project']})
        lease = dict(row, hub_session=row['session'], hub_port=row['port'],
                     peer_public_key=row['physical_key'], gateway_public_key=row['cloud_key'])
        email = site(i)['service_account']
        monkeypatch.setattr(tenant.id_token, 'fetch_id_token', Mock(return_value=email))
        client.acquire(lease)
        client.refresh(lease)
        sessions.append((email, client, lease))
    revision, pairs = validate_links(api.manifest, key(77), 51820, now[0])
    assert revision == api.manifest['revision'] and len(pairs) == 2
    assert {p['port'] for p in pairs.values()} == {52001, 52002}
    for email, client, lease in sessions:
        monkeypatch.setattr(tenant.id_token, 'fetch_id_token', Mock(return_value=email))
        client.release(lease)
    assert api.power == ['start']
    assert not validate_links(api.manifest, key(77), 51820, now[0])[1]


def test_route_status_is_scoped_to_current_session_and_observed_revision(monkeypatch, env):
    invoke, state, api, now, hub = env
    invoke('acquire', 1)
    invoke('acquire', 2)
    request = {name: link(1)[name] for name in ('project', 'kit_id', 'unit_id', 'session')}
    report = dict(revision=state['hub_revision'], public_key=key(77), refreshed_at=now[0], links=[
        dict(port=52001, cloud_handshake=now[0] - 5, physical_handshake=0),
        dict(port=52002, cloud_handshake=now[0] - 10, physical_handshake=now[0] - 4),
    ])
    observe = Mock(return_value=('RUNNING', report))
    monkeypatch.setattr(hub.machine, 'observe', observe)
    monkeypatch.setattr(controller, 'controller', lambda: hub)
    monkeypatch.setattr(controller, 'identity', lambda: site(1)['service_account'])
    http = controller.app.test_client()
    assert http.post('/route-status', json={**request, 'project': 'tenant-2'}).status_code == 403
    assert http.post('/route-status', json={**request, 'port': 52002}).status_code == 400
    assert http.post('/route-status', json={**request, 'session': 'b'*32}).get_json()['route'] == {
        'status': 'awaiting_assignment',
    }
    observe.assert_not_called()
    assert http.post('/route-status', json=request).get_json()['route'] == {
        'status': 'observed', 'reported_at': now[0],
        'cloud_handshake': now[0] - 5, 'physical_handshake': 0,
    }
    report['revision'] = 'previous-port-owner'
    assert http.post('/route-status', json=request).get_json()['route'] == {'status': 'awaiting_report'}
    assert api.writes == 2
