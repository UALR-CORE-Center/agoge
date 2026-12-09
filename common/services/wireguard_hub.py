"""Tenant-side, service-account-authenticated client for the shared WireGuard controller."""
import re
import time

import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.cloud import firestore
from google.oauth2 import id_token

from common.constants.database import DATABASE_NAME, DbCollections
from common.exceptions import NotReady

HUB_DOCUMENT = 'wireguard-hub'


def controller_url(value):
    # This URL is used as an ID-token audience and as its destination.
    if not isinstance(value, str) or not re.fullmatch(
            r'https://agoge-hub-controller-[0-9]+\.[a-z]+-[a-z]+[0-9]+\.run\.app', value):
        raise ValueError('Use the exact agoge-hub-controller run.app URL printed by shared setup.')
    return value


def settings_ref(project):
    return firestore.Client(project=project, database=DATABASE_NAME).collection(
        DbCollections.ADMIN_INFO.value).document(HUB_DOCUMENT)


class HubClient:
    def __init__(self, env_dict):
        self.project = env_dict['project']

    def acquire(self, lease):
        self._send('acquire', lease)

    def release(self, lease):
        self._send('release', lease)

    def refresh(self, lease):
        self._send('refresh', lease)

    def _send(self, action, lease):
        def field(name):
            return lease.get(name) if isinstance(lease, dict) else getattr(lease, name, None)

        body = {'project': self.project, 'unit_id': field('unit_id'), 'kit_id': field('kit_id'),
                'session': field('hub_session') or field('boot_id')}
        if action != 'release':
            body.update(port=field('hub_port'), hub_public_key=field('hub_public_key'),
                        physical_key=field('peer_public_key'), cloud_key=field('gateway_public_key'),
                        equipment_subnet=field('equipment_subnet'), student_subnets=field('student_subnets'),
                        expires=field('expires'))
        try:
            config = settings_ref(self.project).get().to_dict() or {}
            url = controller_url(config.get('controller_url'))
        except ValueError:
            raise NotReady('Configure this tenant with setup.py wireguard-hub-client before using a hub lab.') from None
        try:
            token = id_token.fetch_id_token(Request(), url)
            headers = {'Authorization': 'Bearer ' + token, 'X-Agoge-Identity': token}
            deadline = time.monotonic() + 180
            while True:
                response = requests.post(url + '/' + action, json=body, headers=headers,
                                         allow_redirects=False, timeout=(5, 165))
                if response.status_code == 200:
                    result = response.json()
                    if isinstance(result, dict) and result.get('ok') is True:
                        return
                    raise ValueError('Invalid acknowledgement')
                if response.status_code != 423 or time.monotonic() >= deadline:
                    break
                time.sleep(3)
        except (requests.RequestException, GoogleAuthError, ValueError):
            raise NotReady('Cannot verify the shared WireGuard hub response. Check the controller and retry.') from None
        if response.status_code == 409:
            raise NotReady('The hub or physical lab is busy, or its registration changed. Check the shared manager.')
        if response.status_code in (401, 403):
            raise NotReady('Check the tenant service account and physical lab enrollment on the shared hub.')
        raise NotReady(f'WireGuard hub {action} failed (HTTP {response.status_code}). Check the shared manager.')
