"""Serialized desired state for one shared VM, with one lease per community Unit."""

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

METADATA_KEY = 'agoge-hub-links'
LOCK_SECONDS = 210
APPLY_SECONDS = 135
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


class Registry:
    def __init__(self, project):
        self.client = firestore.Client(project=project, database=DATABASE)
        self.ref = self.client.collection(COLLECTION).document('wireguard')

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


class Hub:
    def __init__(self, sites, registry, machine, clock=time.time):
        self.sites = {(s['project'], s['kit_id']): s for s in sites}
        self.registry, self.machine, self.clock = registry, machine, clock

    def _authorized(self, row):
        site = self.sites.get((row['project'], row['kit_id']))
        return site and all(row[k] == v for k, v in site.items())

    def run(self, action, email, data):
        if action not in ('acquire', 'release', 'refresh', 'reconcile'):
            raise ValueError('Unknown hub action.')
        if action != 'reconcile':
            project, kit, unit, session = (data[k] for k in ('project', 'kit_id', 'unit_id', 'session'))
            site = self.sites.get((project, kit))
            if not site or email != site['service_account']:
                raise PermissionError()
            if not re.fullmatch('[a-z]{10}', unit) or not re.fullmatch('[A-Za-z0-9_-]{16,128}', session):
                raise ValueError('Invalid Unit or boot identifier.')
            key = digest(project, unit)
            generation = digest(project, kit, unit, session)
            if action != 'release':
                incoming = verify_link(site, data)
                if any(s['physical_key'] == incoming['cloud_key'] for s in self.sites.values()):
                    raise Conflict('Cloud and physical keys must be distinct across registrations.')
                expires = data['expires']
                if type(expires) not in (int, float) or not math.isfinite(expires) or int(expires) <= self.clock():
                    raise ValueError('Invalid lab expiry.')
        token = uuid.uuid4().hex

        def claim(state):
            now = int(self.clock())
            if (state.get('hub_busy_until') or 0) > now:
                raise Busy()
            if state.get('owner_sub'):
                if action == 'acquire':
                    raise Conflict('The shared hub is checked out for maintenance.')
                return None
            original = state.get('hub_links', {})
            links = {k: v for k, v in original.items() if v['expires'] > now and self._authorized(v)}
            closed = {k: v for k, v in state.get('hub_closed', {}).items() if v > now}
            if action != 'reconcile':
                current = links.get(key)
                matched = current and current['session'] == generation
                if action == 'release':
                    # A delayed last-out or a retry can only retire the exact generation it owns.
                    if matched:
                        del links[key]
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
                    pinned = state.get('hub_public_key')
                    if pinned and pinned != incoming['hub_public_key']:
                        raise Conflict('The registered hub key differs from the running hub.')
                    expiry = min(int(expires), now + HEARTBEAT_LIMIT)
                    if (action == 'refresh' and not state.get('hub_pending') and links == original
                            and current['expires'] >= expiry - 1800 and current['expires'] <= expiry
                            and current['expires'] - now > 3600):
                        return None  # Coalesce the routine tenant maintenance ticks.
                    links[key] = dict(incoming, unit_id=unit, session=generation, updated_at=now,
                                      phase=(current or {}).get('phase', 'starting'), expires=expiry)
            if not links and not original and not state.get('hub_pending'):
                return {'hub_closed': closed} if closed != state.get('hub_closed', {}) else None
            revision, _ = desired(links)
            return dict(hub_links=links, hub_closed=closed, hub_busy=token, hub_busy_until=now+LOCK_SECONDS,
                        hub_revision=revision, hub_pending=True, hub_updated_at=now)

        patch = self.registry.change(claim)
        if not patch or 'hub_busy' not in patch:
            return
        links = patch['hub_links']
        report = {}
        failure = True
        try:
            report = self.machine.apply(links, patch['hub_busy_until'] - 30)
            failure = False
        finally:
            def finish(state):
                if state.get('hub_busy') != token:
                    raise Busy()
                changes = dict(hub_busy=None, hub_busy_until=0, hub_updated_at=int(self.clock()),
                               hub_pending=failure, hub_error='Hub synchronization pending' if failure else None)
                if not failure:
                    changes['hub_links'] = {k: dict(v, phase='active') for k, v in links.items()}
                    if links:
                        changes['hub_public_key'] = report['public_key']
                return changes
            self.registry.change(finish)


class Machine:
    """Apply the desired set before first boot and wait for the guest to confirm each change."""
    def __init__(self, target, client, clock=time.time, sleep=time.sleep):
        self.target, self.client, self.clock, self.sleep = target, client, clock, sleep
        self.scope = dict(project=target.project, zone=target.zone, instance=target.instance)

    def apply(self, links, fence):
        deadline = min(fence, self.clock() + APPLY_SECONDS)
        revision, value = desired(links)
        instances = self.client.instances()
        requested = set()
        while self.clock() < deadline:
            vm = instances.get(**self.scope, fields='id,status,labels,metadata').execute()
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
                elif not links and status == 'TERMINATED':
                    return {}
                elif not links:
                    if 'stop' not in requested:
                        instances.stop(**self.scope).execute()
                        requested.add('stop')
                elif status == 'TERMINATED':
                    if 'start' not in requested:
                        instances.start(**self.scope).execute()
                        requested.add('start')
                else:
                    report = read_status(self.target, self.client)
                    if report.get('revision') == revision:
                        if any(v['hub_public_key'] != report['public_key'] for v in links.values()):
                            raise Unavailable('Unexpected hub public key.')
                        if {v['port'] for v in links.values()} == {v['port'] for v in report['links']}:
                            return report
                    self.sleep(8)
                    continue
            self.sleep(2)
        raise Unavailable('The hub did not confirm the requested state before the deadline.')
