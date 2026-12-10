"""Tenant-side, service-account-authenticated client for the shared WireGuard controller."""
import re
import time

import requests
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.cloud import firestore
from google.oauth2 import id_token
from pydantic import BaseModel, ConfigDict, Field

from common.constants.database import DATABASE_NAME, DbCollections
from common.exceptions import NotReady
from common.models.wireguard_provisioning import WireGuardHubLab, WireGuardHubRoute
from common.services.lab_connection_number import PHYSICAL_LAB_MQTT_TOPIC_ID_PATTERN

HUB_DOCUMENT = 'wireguard-hub'


class DigitalTwinPhysicalLab(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-z][a-z0-9-]{0,39}$')
    name: str = Field(min_length=1, max_length=80)
    mqtt_topic_id: str = Field(pattern=PHYSICAL_LAB_MQTT_TOPIC_ID_PATTERN)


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

    def list_labs(self, configured_url):
        try:
            labs = [WireGuardHubLab.model_validate(record) for record in self._catalog(configured_url, 'labs')]
            if len({lab.kit_id for lab in labs}) == len(labs):
                return labs
        except (requests.RequestException, GoogleAuthError, ValueError):
            pass
        raise NotReady('The shared WireGuard physical lab catalog is unavailable. Check the hub controller.')

    def list_digital_twin_labs(self) -> list[DigitalTwinPhysicalLab]:
        try:
            config = settings_ref(self.project).get(retry=None, timeout=5).to_dict() or {}
            if not config.get('controller_url'):
                return []
            records = self._catalog(config['controller_url'], 'digital-twin-labs')
            labs = [DigitalTwinPhysicalLab.model_validate(record) for record in records]
            if len({lab.id for lab in labs}) == len({lab.mqtt_topic_id for lab in labs}) == len(labs):
                return labs
        except (GoogleAPIError, GoogleAuthError, requests.RequestException, ValueError):
            pass
        raise NotReady('The physical lab Digital Twin catalog is unavailable. Check the hub controller.')

    def _catalog(self, configured_url, action):
        url = controller_url(configured_url)
        token = id_token.fetch_id_token(Request(), url)
        response = requests.post(f'{url}/{action}', json={'project': self.project},
                                 headers=self._headers(token), allow_redirects=False, timeout=(5, 10))
        # A controller that has yet to be upgraded may lack this catalog.
        if response.status_code == 404:
            return []
        if response.status_code == 200:
            result = response.json()
            if isinstance(result, dict) and result.get('ok') is True and isinstance(result.get('labs'), list):
                return result['labs']
        raise ValueError('Invalid hub catalog response.')

    def route_status(self, lease):
        try:
            config = settings_ref(self.project).get(retry=None, timeout=5).to_dict() or {}
            url = controller_url(config.get('controller_url'))
            token = id_token.fetch_id_token(Request(), url)
            response = requests.post(url + '/route-status', json={
                'project': self.project, 'kit_id': lease.kit_id, 'unit_id': lease.unit_id,
                'session': lease.hub_session,
            }, headers=self._headers(token), allow_redirects=False, timeout=(3, 7))
            if response.status_code == 200:
                body = response.json()
                if isinstance(body, dict) and body.get('ok') is True:
                    return WireGuardHubRoute.model_validate(body.get('route'))
        except (GoogleAPIError, GoogleAuthError, requests.RequestException, ValueError):
            pass
        return WireGuardHubRoute(status='unavailable')

    @staticmethod
    def _headers(token):
        return {'Authorization': 'Bearer ' + token, 'X-Agoge-Identity': token}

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
            headers = self._headers(token)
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
