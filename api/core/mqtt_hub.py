"""Power and readiness checks for a tenant's enrolled MQTT broker."""

from functools import cached_property
from typing import Literal

import requests
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from pydantic import BaseModel, StrictBool

from common.constants.database import DbCollections
from common.exceptions import NotReady
from common.services.wireguard_hub import controller_url


MQTT_HUB_DOCUMENT = 'mqtt-hub'
VmStatus = Literal[
    'PROVISIONING', 'STAGING', 'RUNNING', 'STOPPING', 'SUSPENDING', 'SUSPENDED',
    'REPAIRING', 'TERMINATED',
]


class MqttPowerStatus(BaseModel):
    vm_status: VmStatus | None = None
    broker_ready: StrictBool = False


class MqttBrokerStatus(BaseModel):
    power: MqttPowerStatus | None = None


class MqttHub:
    def __init__(self, project, db):
        self.project = project
        self.document = db.db.collection(DbCollections.ADMIN_INFO.value).document(MQTT_HUB_DOCUMENT)

    @cached_property
    def url(self):
        try:
            snapshot = self.document.get()
            if not snapshot.exists:
                return None
            return controller_url(snapshot.to_dict().get('controller_url'))
        except (GoogleAPIError, ValueError):
            raise NotReady('Could not read the shared MQTT broker configuration.') from None

    def status(self, session_id=None):
        if self.url is None:
            return None
        try:
            body = {'session_id': session_id} if session_id is not None else {}
            return self._request('status', body, timeout=(3, 7))
        except NotReady:
            return MqttPowerStatus()

    def acquire(self, session_id, expires_at):
        if self.url is None:
            return None
        status = self._request('acquire', {'session_id': session_id, 'expires_at': expires_at}, timeout=(5, 150))
        if status.vm_status != 'RUNNING' or not status.broker_ready:
            raise NotReady('The shared MQTT broker is starting. Try again shortly.')
        return status

    def _request(self, action, body, *, timeout):
        try:
            token = id_token.fetch_id_token(Request(), self.url)
            response = requests.post(
                f'{self.url}/mqtt/{action}', json={'project': self.project, **body},
                headers={'Authorization': f'Bearer {token}', 'X-Agoge-Identity': token},
                allow_redirects=False, timeout=timeout,
            )
            if response.status_code == 200:
                result = response.json()
                if isinstance(result, dict) and result.get('ok') is True:
                    return MqttPowerStatus.model_validate(result.get('status'))
        except (GoogleAuthError, requests.RequestException, ValueError):
            raise NotReady('Could not check the shared MQTT broker. Try again shortly.') from None
        if response.status_code == 409:
            raise NotReady('The shared MQTT broker is undergoing maintenance.')
        if response.status_code == 423:
            raise NotReady('The shared MQTT broker is changing state. Try again shortly.')
        if response.status_code in (401, 403):
            raise NotReady('This site is unable to use the shared MQTT broker. Contact your Agoge administrator.')
        raise NotReady('The shared MQTT broker is unavailable. Try again shortly.')
