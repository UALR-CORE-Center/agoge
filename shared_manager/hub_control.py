"""Serialized desired state for one shared VM, with one lease per community Unit."""

from datetime import datetime
import hashlib
import json
import math
import re
import time
import uuid

from google.cloud import firestore

from .hub_config import private_network, public_key
from .hub_status import read_status
from .lifecycle import COLLECTION, DATABASE
from .physical_labs import LABS_FIELD, authorized_sites, validate_tenants

METADATA_KEY = 'agoge-hub-links'
LOCK_SECONDS = 210
APPLY_SECONDS = 135
IDLE_SECONDS = 30 * 60
# Tenant maintenance renews active links. Bound the lifetime of an orphaned
# connection even when the original course expiration is months away.
HEARTBEAT_LIMIT = 3 * 3600


class Conflict(Exception):
    pass


class Busy(Exception):
    pass


class Unavailable(Exception):
    pass


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def verify_link(site, payload):
    """Never let a tenant substitute its own physical key, port or remote LAN."""
    if any(payload.get(name) != site[name] for name in ('port', 'physical_key', 'equipment_subnet')):
        raise Conflict('Physical lab registration differs from the authorized site.')
    cloud = public_key(payload['cloud_key'])
    hub = public_key(payload['hub_public_key'])
    if len({cloud, hub, site['physical_key']}) != 3:
        raise ValueError('Peer keys must be different.')
    students = payload['student_subnets']
    if not isinstance(students, list) or not 1 <= len(students) <= 16:
        raise ValueError('Invalid student network list.')
    networks = [private_network(site['equipment_subnet'])]
    for subnet in students:
        net = private_network(subnet)
        if any(net.overlaps(other) for other in networks):
            raise ValueError('Overlapping networks within a lab.')
        networks.append(net)
    return dict(site, cloud_key=cloud, hub_public_key=hub, student_subnets=sorted(students))


def desired(links):
    # Exclude project identifiers and session tokens from VM metadata. A new
    # boot, even with the same key, must get its own guest acknowledgement.
    ordered = sorted(links.values(), key=lambda entry: entry['port'])
    pairs = [{k: row[k] for k in ('cloud_key', 'physical_key', 'port', 'equipment_subnet',
                                  'student_subnets', 'expires')} for row in ordered]
    revision = digest(pairs, [row['session'] for row in ordered])
    value = json.dumps({'revision': revision, 'links': pairs}, separators=(',', ':'))
    if len(value.encode()) > 240 * 1024:
        raise Conflict('The shared hub has reached its link limit.')
    return revision, value


def idle_sample(previous, report, revision, links, now):
    """Observe only fresh counters for the guest's running boot and manifest."""
    boot = report.get('boot_id')
    sampled = report.get('refreshed_at')
    if (not boot or report.get('revision') != (revision or '')
            or type(sampled) not in (int, float) or not -10 <= now - sampled <= 60):
        return None
    active = {row['port']: row['session'] for row in links.values()}
    pairs = report.get('links', [])
    if len(pairs) != len(active) or {row['port'] for row in pairs} != active.keys():
        return None
    received = {
        active[row['port']]: [row.get('cloud_received_bytes'), row.get('physical_received_bytes')]
        for row in pairs
    }
    if any(type(value) is not int or value < 0 for counters in received.values() for value in counters):
        return None
    same_boot = previous.get('boot_id') == boot
    if same_boot and sampled <= previous['sampled_at']:
        return None
    sampled = min(sampled, now)
    last_activity = previous.get('last_activity_at', sampled) if same_boot else sampled
    if same_boot:
        previous_counters = previous.get('received', {})
        # Counter decreases imply an interface recreation, so allow the new
        # interface a full idle window even if its counters have reset to zero.
        if any(counters != previous_counters.get(session, [0, 0])
               for session, counters in received.items()):
            last_activity = max(last_activity, sampled)
    last_handshake = max((row[name] for row in pairs
                          for name in ('cloud_handshake', 'physical_handshake')
                          if 0 < row[name] <= sampled), default=0)
    return {'boot_id': boot, 'sampled_at': sampled, 'received': received,
            'last_activity_at': max(last_activity, last_handshake)}


class Registry:
    def __init__(self, project, key='wireguard'):
        self.client = firestore.Client(project=project, database=DATABASE)
        self.ref = self.client.collection(COLLECTION).document(key)

    def change(self, callback):
        @firestore.transactional
        def commit(txn):
            state = self.ref.get(transaction=txn).to_dict() or {}
            patch = callback(state)
            if patch:
                # Replace each whole map. Recursive merge would resurrect released keys.
                txn.set(self.ref, patch, merge=list(patch))
            return patch
        return commit(self.client.transaction())

    def snapshot(self):
        return self.ref.get(retry=None, timeout=10).to_dict() or {}


class Hub:
    def __init__(self, sites, registry, machine, clock=time.time, *, tenants=None, hub_public_key=None):
        self.sites = {(s['project'], s['kit_id']): s for s in sites}
        self.registry, self.machine, self.clock = registry, machine, clock
        self.tenants = validate_tenants({} if tenants is None else tenants)
        self.hub_public_key = public_key(hub_public_key) if hub_public_key is not None else None

    @staticmethod
    def _authorized(sites, row):
        site = sites.get((row['project'], row['kit_id']))
        return site and all(row[k] == v for k, v in site.items())

    def list_digital_twin_labs(self, email, project):
        if not email or email != self.tenants.get(project):
            raise PermissionError()
        labs = self.registry.snapshot().get(LABS_FIELD, {}).values()
        records = [
            {'id': lab['kit_id'], 'name': lab['name'], 'mqtt_topic_id': lab['mqtt_topic_id']}
            for lab in labs
            if lab['enabled'] and lab.get('mqtt_topic_id')
            and (lab['projects'] is None or project in lab['projects'])
        ]
        return sorted(records, key=lambda lab: (lab['name'].casefold(), lab['id']))

    def list_labs(self, email, project):
        if not email or email != self.tenants.get(project):
            raise PermissionError()
        state = self.registry.snapshot()
        labs = state.get(LABS_FIELD, {})
        sites = authorized_sites(state, {project: email})
        if not sites:
            return []
        key = state.get('hub_public_key') or self.hub_public_key
        if not key:
            raise Unavailable('Configure the hub public key before publishing physical labs.')
        public_key(key)
        now = self.clock()
        occupied = {row['port'] for row in state.get('hub_links', {}).values() if row['expires'] > now}
        return [
            {**{name: site[name] for name in ('kit_id', 'port', 'physical_key', 'equipment_subnet')},
             'name': labs[site['kit_id']]['name'], 'hub_public_key': key,
             'available': site['port'] not in occupied and not state.get('owner_sub')}
            for site in sorted(sites, key=lambda entry: entry['kit_id'])
        ]

    def _link_identity(self, email, data):
        project, kit, unit, session = (data[k] for k in ('project', 'kit_id', 'unit_id', 'session'))
        if not all(isinstance(value, str) for value in (project, kit, unit, session)):
            raise ValueError('Invalid lab identifiers.')
        legacy = self.sites.get((project, kit), {})
        if not email or email not in (self.tenants.get(project), legacy.get('service_account')):
            raise PermissionError()
        if not re.fullmatch('[a-z]{10}', unit) or not re.fullmatch('[A-Za-z0-9_-]{16,128}', session):
            raise ValueError('Invalid Unit or boot identifier.')
        return project, kit, unit, digest(project, unit), digest(project, kit, unit, session)

    def route_status(self, email, data):
        """Return guest evidence only for the requested tenant's current link."""
        project, kit, _, key, generation = self._link_identity(email, data)
        state = self.registry.snapshot()
        tenants = {project: self.tenants[project]} if project in self.tenants else {}
        site = next((site for site in authorized_sites(state, tenants, self.sites.values())
                     if (site['project'], site['kit_id']) == (project, kit)), None)
        if not site or site['service_account'] != email:
            raise PermissionError()
        row = state.get('hub_links', {}).get(key)
        now = self.clock()
        if state.get('owner_sub'):
            return {'status': 'maintenance'}
        if not row or row['session'] != generation or row['expires'] <= now:
            return {'status': 'awaiting_assignment'}
        if not all(row.get(name) == value for name, value in site.items()):
            return {'status': 'awaiting_assignment'}
        if state.get('hub_error'):
            return {'status': 'unavailable'}
        if row['phase'] != 'active':
            return {'status': 'starting'}
        vm_status, report = self.machine.observe()
        if vm_status == 'TERMINATED':
            return {'status': 'offline'}
        if vm_status != 'RUNNING':
            return {'status': 'starting'}
        refreshed = report.get('refreshed_at')
        if (not state.get('hub_revision') or report.get('revision') != state['hub_revision']
                or report.get('public_key') != row['hub_public_key']
                or type(refreshed) not in (int, float) or not -10 <= now - refreshed <= 60):
            return {'status': 'awaiting_report'}
        pair = next((pair for pair in report['links'] if pair['port'] == row['port']), None)
        if not pair:
            return {'status': 'awaiting_report'}
        # The port can be reused. The current guest revision above associates
        # the observed counters with this specific generation.
        return {
            'status': 'observed',
            'reported_at': refreshed,
            **{name: pair[name] if 0 < pair[name] <= refreshed else 0
               for name in ('cloud_handshake', 'physical_handshake')},
        }

    def run(self, action, email, data):
        if action not in ('acquire', 'release', 'refresh', 'reconcile'):
            raise ValueError('Unknown hub action.')
        if action != 'reconcile':
            project, kit, unit, key, generation = self._link_identity(email, data)
            if action != 'release':
                expires = data['expires']
                if type(expires) not in (int, float) or not math.isfinite(expires) or int(expires) <= self.clock():
                    raise ValueError('Invalid lab expiry.')
        token = uuid.uuid4().hex
        previous = {}

        def claim(state):
            nonlocal previous
            now = int(self.clock())
            original = state.get('hub_links', {})
            projects = {row['project'] for row in original.values()}
            if action != 'reconcile':
                projects.add(project)
            tenants = {name: self.tenants[name] for name in projects if name in self.tenants}
            # Use the same snapshot for the catalog and the lease. Catalog edits
            # and acquisitions can never authorize against different revisions.
            sites = {(site['project'], site['kit_id']): site for site in
                     authorized_sites(state, tenants, self.sites.values())}
            if action != 'reconcile':
                site = sites.get((project, kit))
                if not site or email != site['service_account']:
                    raise PermissionError()
                if action != 'release':
                    incoming = verify_link(site, data)
                    physical = (*self.sites.values(), *state.get(LABS_FIELD, {}).values())
                    if any(s['physical_key'] == incoming['cloud_key'] for s in physical):
                        raise Conflict('Cloud and physical keys must be distinct across registrations.')
            if (state.get('hub_busy_until') or 0) > now:
                raise Busy()
            if state.get('owner_sub'):
                if action == 'acquire':
                    raise Conflict('The shared hub is checked out for maintenance.')
                return None
            links = {k: v for k, v in original.items() if v['expires'] > now and self._authorized(sites, v)}
            closed = {k: v for k, v in state.get('hub_closed', {}).items() if v > now}
            idle = state.get('hub_idle', {})
            if action != 'reconcile':
                current = links.get(key)
                matched = current and current['session'] == generation
                if action == 'release':
                    # A delayed last-out or a retry can only retire the exact generation it owns.
                    if matched:
                        del links[key]
                        if idle:
                            idle = dict(idle, last_activity_at=now)
                    closed[generation] = now + 3600
                elif action == 'refresh' and not matched:
                    return None
                else:
                    if generation in closed or (current and not matched):
                        raise Conflict('The requested lab session has been superseded.')
                    if current and any(current[name] != value for name, value in incoming.items()):
                        raise Conflict('Stop the current session before changing the physical lab.')
                    for other, row in links.items():
                        if other != key and (row['port'] == site['port'] or row['cloud_key'] == incoming['cloud_key']):
                            raise Conflict('The physical lab or cloud gateway is already in use.')
                    pinned = state.get('hub_public_key') or self.hub_public_key
                    if pinned and pinned != incoming['hub_public_key']:
                        raise Conflict('The registered hub key differs from the running hub.')
                    expiry = min(int(expires), now + HEARTBEAT_LIMIT)
                    if (action == 'refresh' and not state.get('hub_pending') and links == original
                            and current['expires'] >= expiry - 1800 and current['expires'] <= expiry
                            and current['expires'] - now > 3600):
                        return None  # Coalesce the routine tenant maintenance ticks.
                    links[key] = dict(incoming, unit_id=unit, session=generation, updated_at=now,
                                      phase=(current or {}).get('phase', 'starting'), expires=expiry)
                    if action == 'acquire' and not matched and idle:
                        idle = dict(idle, last_activity_at=now)
            if action != 'reconcile' and not links and not original and not state.get('hub_pending'):
                return {'hub_closed': closed} if closed != state.get('hub_closed', {}) else None
            revision, _ = desired(links)
            previous = {'revision': state.get('hub_revision'), 'links': original, 'idle': idle}
            return dict(hub_links=links, hub_closed=closed, hub_busy=token, hub_busy_until=now+LOCK_SECONDS,
                        hub_revision=revision, hub_pending=True, hub_updated_at=now, hub_idle=idle)

        patch = self.registry.change(claim)
        if not patch or 'hub_busy' not in patch:
            return
        links = patch['hub_links']
        report = {}
        sample = None
        failure = True
        try:
            stop = False
            if action == 'reconcile':
                status, observed = self.machine.observe()
                if status == 'RUNNING':
                    sample = idle_sample(
                        previous['idle'], observed, previous['revision'], previous['links'], self.clock(),
                    )
                    stop = sample is not None and sample['sampled_at'] - sample['last_activity_at'] >= IDLE_SECONDS
            report = self.machine.apply(links, patch['hub_busy_until'] - 30, start=action == 'acquire', stop=stop)
            failure = False
        finally:
            def finish(state):
                if state.get('hub_busy') != token:
                    raise Busy()
                changes = dict(hub_busy=None, hub_busy_until=0, hub_updated_at=int(self.clock()),
                               hub_pending=failure, hub_error='Hub synchronization pending' if failure else None)
                if sample is not None:
                    changes['hub_idle'] = sample
                if not failure and report:
                    changes['hub_links'] = {k: dict(v, phase='active') for k, v in links.items()}
                    changes['hub_public_key'] = report['public_key']
                return changes
            self.registry.change(finish)


class Machine:
    """Apply the desired set before first boot and wait for the guest to confirm each change."""
    def __init__(self, target, client, clock=time.time, sleep=time.sleep):
        self.target, self.client, self.clock, self.sleep = target, client, clock, sleep
        self.scope = dict(project=target.project, zone=target.zone, instance=target.instance)

    def observe(self):
        vm = self.client.instances().get(**self.scope, fields='labels,status,lastStartTimestamp').execute()
        if vm.get('labels', {}).get('agoge-role') != 'wireguard-hub':
            raise Unavailable('Unverified WireGuard instance.')
        status = vm['status']
        return status, self._running_report(vm) if status == 'RUNNING' else {}

    def _running_report(self, vm):
        report = read_status(self.target, self.client)
        started = vm.get('lastStartTimestamp')
        if started and report:
            try:
                boot = datetime.fromisoformat(started.replace('Z', '+00:00'))
                if boot.tzinfo is None or report['refreshed_at'] < int(boot.timestamp()):
                    return {}
            except (ValueError, AttributeError, OverflowError):
                return {}
        return report

    def apply(self, links, fence, *, start=False, stop=False):
        deadline = min(fence, self.clock() + APPLY_SECONDS)
        revision, value = desired(links)
        instances = self.client.instances()
        requested = set()
        while self.clock() < deadline:
            vm = instances.get(**self.scope, fields='id,status,labels,metadata,lastStartTimestamp').execute()
            if vm.get('labels', {}).get('agoge-role') != 'wireguard-hub':
                raise Unavailable('Unverified WireGuard instance.')
            status = vm['status']
            metadata = vm['metadata']
            items = {item['key']: item['value'] for item in metadata.get('items', [])}
            if items.get('enable-guest-attributes', '').lower() != 'true':
                raise Unavailable('Install the managed hub agent first.')
            if self.clock() >= deadline:
                break
            if status in ('RUNNING', 'TERMINATED'):
                if items.get(METADATA_KEY) != value:
                    if 'metadata' not in requested:
                        items[METADATA_KEY] = value
                        body = {'fingerprint': metadata['fingerprint'],
                                'items': [{'key': k, 'value': v} for k, v in items.items()]}
                        instances.setMetadata(**self.scope, body=body).execute()
                        requested.add('metadata')
                elif status == 'TERMINATED':
                    if not start or not links:
                        return {}
                    if 'start' not in requested:
                        instances.start(**self.scope).execute()
                        requested.add('start')
                elif stop:
                    if 'stop' not in requested:
                        instances.stop(**self.scope).execute()
                        requested.add('stop')
                elif not links:
                    return {}
                else:
                    report = self._running_report(vm)
                    if report.get('revision') == revision:
                        if any(v['hub_public_key'] != report['public_key'] for v in links.values()):
                            raise Unavailable('Unexpected hub public key.')
                        if {v['port'] for v in links.values()} == {v['port'] for v in report['links']}:
                            return report
                    self.sleep(8)
                    continue
            self.sleep(2)
        raise Unavailable('The hub did not confirm the requested state before the deadline.')
