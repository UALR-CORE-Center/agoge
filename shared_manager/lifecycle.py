"""Maintenance checkout of the two persistent VMs in the shared project."""

import logging
import os
import time
from dataclasses import dataclass
from typing import Callable

from httplib2 import HttpLib2Error
from google.api_core import exceptions as google_errors
from google.auth.exceptions import GoogleAuthError
from google.cloud import firestore
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .hub_status import read_status
from .site_releases import site_releases


DATABASE = 'agoge-shared-management'
COLLECTION = 'server-checkouts'
SERVER_NAMES = {'mqtt': 'MQTT broker', 'wireguard': 'WireGuard hub'}
logger = logging.getLogger(__name__)


class LifecycleConflict(Exception):
    """The submitted action no longer matches the checkout or VM state."""


@dataclass(frozen=True)
class Target:
    key: str
    project: str
    zone: str
    instance: str

    @property
    def configured(self):
        return bool(self.zone and self.instance)

    @property
    def resource(self):
        return f'projects/{self.project}/zones/{self.zone}/instances/{self.instance}'


class CheckoutStore:
    def __init__(self, project):
        self.client = firestore.Client(project=project, database=DATABASE)
        self.collection = self.client.collection(COLLECTION)

    def read(self, key):
        return self.collection.document(key).get().to_dict() or {}

    def change(self, key, update: Callable):
        ref = self.collection.document(key)

        @firestore.transactional
        def mutate(txn):
            current = ref.get(transaction=txn).to_dict() or {}
            patch = update(current)
            if patch is not None:
                txn.set(ref, patch, merge=True)

        mutate(self.client.transaction())


def _hub_busy(state, now):
    # The controller acquires and releases links in the same document as
    # maintenance checkouts. A final stop can still be pending with no links.
    return bool(state.get('hub_links') or state.get('hub_pending') or (state.get('hub_busy_until') or 0) > now)


def _hub_summary(state, status, report):
    """Separate requested assignments from observed WireGuard handshakes."""
    now = time.time()
    links = state.get('hub_links') or {}
    refreshed = report.get('refreshed_at') or 0
    key_changed = bool(state.get('hub_public_key') and report.get('public_key')
                       and state['hub_public_key'] != report['public_key'])
    # Ports are reused after release. Only count handshakes for the currently
    # applied set of keys, never for a previous occupant of the same port.
    current = bool(status == 'RUNNING' and state.get('hub_revision')
                   and state['hub_revision'] == report.get('revision')
                   and -10 <= now - refreshed <= 60
                   and not key_changed)
    observed = {item['port']: item for item in report.get('links', [])} if current else {}
    rows = []
    for link in links.values():
        pair = observed.get(link['port'], {})
        cloud = pair.get('cloud_handshake') or 0
        physical = pair.get('physical_handshake') or 0
        # Guest attributes are diagnostic only, and can contain malformed
        # epoch values. Only show plausible times from the current report.
        if not 0 < cloud <= refreshed:
            cloud = 0
        if not 0 < physical <= refreshed:
            physical = 0
        cloud_recent = cloud > 0 and now - cloud <= 180
        physical_recent = physical > 0 and now - physical <= 180
        if link['expires'] <= now:
            label = 'Expired'
        elif link['phase'] == 'starting':
            label = 'Starting'
        elif status != 'RUNNING':
            label = 'Hub offline' if status == 'TERMINATED' else 'Hub unavailable'
        elif not pair or link['phase'] != 'active':
            label = 'Awaiting report'
        elif cloud_recent and physical_recent:
            label = 'Connected'
        elif cloud_recent:
            label = 'Awaiting physical lab'
        elif physical_recent:
            label = 'Awaiting cloud lab'
        else:
            label = 'Awaiting handshakes'
        rows.append({
            'project': link['project'], 'unit_id': link['unit_id'], 'kit_id': link['kit_id'],
            'port': link['port'], 'expires': link['expires'], 'status': label,
            'cloud_handshake': cloud, 'physical_handshake': physical,
        })
    return {
        'busy': _hub_busy(state, now),
        'links': sorted(rows, key=lambda row: (row['project'], row['unit_id'])),
        'connected': sum(row['status'] == 'Connected' for row in rows),
        'public_key': None if key_changed else state.get('hub_public_key') or report.get('public_key'),
        'key_changed': key_changed,
        'error': bool(state.get('hub_error')),
        'refreshed_at': refreshed,
        'updated_at': state.get('hub_updated_at'),
    }


class SharedServers:
    def __init__(self, targets, store, compute_factory):
        self.targets = {target.key: target for target in targets}
        if self.targets.keys() != SERVER_NAMES.keys():
            raise ValueError('Configure exactly the MQTT and WireGuard server entries.')
        configured = [target.resource for target in self.targets.values() if target.configured]
        if len(configured) != len(set(configured)):
            raise ValueError('The MQTT and WireGuard entries must name different VMs.')
        self.store = store
        self.compute_factory = compute_factory

    @classmethod
    def from_env(cls):
        project = os.environ['AGOGE_SHARED_PROJECT']
        targets = [
            Target(key, project, os.getenv(f'AGOGE_{key.upper()}_ZONE', ''),
                   os.getenv(f'AGOGE_{key.upper()}_INSTANCE', ''))
            for key in SERVER_NAMES
        ]
        # A discovery client owns an httplib2 transport. Create one per request,
        # rather than sharing that transport between Cloud Run request threads.
        return cls(targets, CheckoutStore(project),
                   lambda: build('compute', 'v1', cache_discovery=False))

    @staticmethod
    def _vm(target, client):
        if not target.configured:
            return {'vm_status': 'NOT_CONFIGURED'}
        try:
            data = client.instances().get(
                project=target.project, zone=target.zone, instance=target.instance,
                fields='id,status,labels',
            ).execute()
        except HttpError as exc:
            if exc.resp.status == 404:
                return {'vm_status': 'MISSING'}
            logger.warning('Compute read failed for %s (HTTP %s)', target.resource, exc.resp.status)
            return {'vm_status': 'UNAVAILABLE'}
        except (OSError, HttpLib2Error, GoogleAuthError, google_errors.GoogleAPICallError):
            logger.warning('Compute read unavailable for %s', target.resource)
            return {'vm_status': 'UNAVAILABLE'}
        if target.key == 'wireguard' and data.get('labels', {}).get('agoge-role') != 'wireguard-hub':
            return {'vm_status': 'UNVERIFIED'}
        if not data.get('id'):
            return {'vm_status': 'UNAVAILABLE'}
        return {'vm_status': data.get('status') or 'UNAVAILABLE', 'vm_id': str(data['id'])}

    def list_site_releases(self):
        return site_releases(self.store.client, self.targets['wireguard'].project)

    def list_servers(self, subject):
        client = self.compute_factory()
        result = []
        for target in self.targets.values():
            state = self.store.read(target.key)
            vm = self._vm(target, client)
            status = vm['vm_status']
            if state.get('owner_sub') and vm.get('vm_id') and (
                state.get('vm_id') != vm['vm_id'] or state.get('resource') != target.resource
            ):
                status = 'REPLACED'
            hub = None
            if target.key == 'wireguard':
                report = {}
                if status == 'RUNNING':
                    try:
                        report = read_status(target, client)
                    except (HttpError, OSError, HttpLib2Error, GoogleAuthError, google_errors.GoogleAPIError):
                        logger.warning('Unable to read WireGuard guest status for %s', target.resource)
                hub = _hub_summary(state, status, report)
            result.append({
                'hub': hub,
                'key': target.key, 'name': SERVER_NAMES[target.key], 'project': target.project,
                'zone': target.zone, 'instance': target.instance, 'configured': target.configured,
                'vm_status': status, 'owner': state.get('owner_email') or '',
                'mine': bool(subject and state.get('owner_sub') == subject),
                'checked_out_at': state.get('checked_out_at'), 'revision': state.get('revision', 0),
                'last_checkin_by': state.get('last_checkin_by') or '',
                'last_checkin_at': state.get('last_checkin_at'),
                'last_action': state.get('last_release_action') or '',
                'previous_owner': state.get('last_lease_owner') or '',
            })
        return result

    def checkout(self, key, subject, email, revision):
        target = self.targets[key]
        vm = self._vm(target, self.compute_factory())
        self._change('checkout', target, subject, email, revision, vm)

    def checkin(self, key, subject, email, revision):
        self._change('checkin', self.targets[key], subject, email, revision)

    def release(self, key, subject, email, revision):
        self._change('release', self.targets[key], subject, email, revision)

    def _change(self, action, target, subject, email, revision, vm=None):
        if type(revision) is not int or revision < 0 or not subject or not email:
            raise LifecycleConflict('Invalid checkout request. Refresh the server list.')

        def update(state):
            current = state.get('revision', 0)
            if current == revision + 1 and state.get('action') == action and state.get('actor_sub') == subject:
                # The Firestore write succeeded even if the browser lost the response.
                return None
            if current != revision:
                raise LifecycleConflict('The checkout changed. Refresh the server list and review its current owner.')
            owner = state.get('owner_sub')
            patch = {'revision': current + 1, 'action': action, 'actor_sub': subject}
            if action == 'checkout':
                if owner:
                    raise LifecycleConflict('This server already has an active checkout.')
                if target.key == 'wireguard' and _hub_busy(state, time.time()):
                    raise LifecycleConflict('Wait for lab connections and power changes to finish before maintenance.')
                if target.key == 'mqtt' and (state.get('mqtt_busy_until') or 0) > time.time():
                    raise LifecycleConflict('Wait for the MQTT power change to finish before maintenance.')
                if vm['vm_status'] != 'RUNNING':
                    raise LifecycleConflict('Checkout requires a verified, running shared server.')
                patch.update(owner_sub=subject, owner_email=email, checked_out_at=firestore.SERVER_TIMESTAMP,
                             resource=target.resource, vm_id=vm['vm_id'])
            else:
                if not owner:
                    raise LifecycleConflict('This server has no active checkout.')
                if action == 'checkin' and owner != subject:
                    raise LifecycleConflict('Only the checkout owner can check in this server.')
                if action == 'release' and owner == subject:
                    raise LifecycleConflict('Use Check in for a checkout you own.')
                patch.update(owner_sub=None, owner_email=None, checked_out_at=None,
                             last_checkin_by=email, last_checkin_at=firestore.SERVER_TIMESTAMP,
                             last_release_action=action, last_lease_owner=state.get('owner_email'))
            return patch

        self.store.change(target.key, update)
