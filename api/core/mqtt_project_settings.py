"""Project-managed digital twin configuration and versioned MQTT secrets."""

import json
import os
import re
from ipaddress import ip_address
from urllib.parse import urlsplit
from uuid import uuid4

from google.api_core.exceptions import GoogleAPIError
from google.cloud import secretmanager
from google.cloud.firestore_v1 import FieldFilter

from common.constants.database import DbCollections
from common.exceptions import BadRequest, Conflict, NotReady


MQTT_SETTINGS_DOCUMENT = 'digital-twin'
MQTT_SECRET = 'agoge-mqtt-credentials'
PUBLIC_FIELDS = {
    'mqtt_url': 'AGOGE_MQTT_URL',
    'mqtt_wss_url': 'AGOGE_MQTT_WSS_URL',
    'mqtt_admin_username': 'AGOGE_MQTT_ADMIN_USERNAME',
}
SECRET_FIELDS = {
    'mqtt_admin_password': 'AGOGE_MQTT_ADMIN_PASSWORD',
    'mqtt_credential_key': 'AGOGE_MQTT_CREDENTIAL_KEY',
}
EDITABLE_MQTT_FIELDS = PUBLIC_FIELDS.keys() | SECRET_FIELDS.keys()
LABELS = {
    'mqtt_url': 'Secure MQTT address',
    'mqtt_wss_url': 'Headset WebSocket address',
    'mqtt_admin_username': 'Broker management username',
    'mqtt_admin_password': 'Broker management password',
    'mqtt_credential_key': 'Session credential key',
}
URL_PROTOCOLS = {'mqtt_url': ('mqtts', 8883), 'mqtt_wss_url': ('wss', 443)}
DNS_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


def parse_tls_url(value: str, scheme: str, default_port: int) -> tuple[str, int]:
    """Apply the same TLS URL rules to deployment and project settings."""
    if not isinstance(value, str):
        raise NotReady('The digital twin broker URL is invalid.')
    try:
        url = urlsplit(value)
        port = url.port
        host = url.hostname
    except ValueError:
        raise NotReady('The digital twin broker URL is invalid.') from None
    if (
        url.scheme != scheme
        or not host
        or any(char.isspace() or ord(char) < 32 for char in value)
        or '\\' in value
        or url.username is not None
        or url.password is not None
        or '?' in value
        or '#' in value
        or port == 0
        or (scheme == 'mqtts' and url.path not in ('', '/'))
    ):
        raise NotReady('The digital twin broker requires a valid TLS URL.')
    return host, port or default_port


class MqttProjectSettings:
    def __init__(self, project: str, db, secret_client=None):
        self.project = project
        self.db = db
        self.document = db.db.collection(DbCollections.ADMIN_INFO.value).document(MQTT_SETTINGS_DOCUMENT)
        self._secret_client = secret_client

    @property
    def secret_client(self):
        if self._secret_client is None:
            self._secret_client = secretmanager.SecretManagerServiceClient()
        return self._secret_client

    @property
    def secret_path(self):
        return f'projects/{self.project}/secrets/{MQTT_SECRET}'

    def read(self, transaction=None):
        snapshot = self.document.get(transaction=transaction)
        return snapshot.to_dict() if snapshot.exists else {}

    @staticmethod
    def options(settings):
        return {key: settings.get(key, os.environ.get(variable)) for key, variable in PUBLIC_FIELDS.items()}

    @classmethod
    def public_settings(cls, settings):
        options = cls.options(settings)
        for key, (scheme, port) in URL_PROTOCOLS.items():
            if options[key]:
                try:
                    parse_tls_url(options[key], scheme, port)
                except NotReady:
                    options[key] = None
        return {
            **options,
            **{
                f'{key}_configured': bool(settings.get(f'{key}_configured') or os.environ.get(variable))
                for key, variable in SECRET_FIELDS.items()
            },
        }

    def credentials(self, settings):
        version = settings.get('secret_version')
        saved = {}
        if version is not None:
            if not isinstance(version, str) or not re.fullmatch(r'[1-9][0-9]*', version):
                raise NotReady('The saved digital twin credentials are invalid.')
            try:
                response = self.secret_client.access_secret_version(
                    name=f'{self.secret_path}/versions/{version}', timeout=5,
                )
                saved = json.loads(response.payload.data)
                if not isinstance(saved, dict) or any(
                    key not in SECRET_FIELDS or not isinstance(value, str) for key, value in saved.items()
                ):
                    raise ValueError('Invalid secret payload')
            except (GoogleAPIError, ValueError):
                raise NotReady('The saved digital twin credentials could not be read from Secret Manager.') from None
        return {key: saved.get(key, os.environ.get(variable, '')) for key, variable in SECRET_FIELDS.items()}

    @staticmethod
    def _validate_host(field, value, dns_suffix):
        scheme, port = URL_PROTOCOLS[field]
        try:
            host, _ = parse_tls_url(value, scheme, port)
        except NotReady:
            raise BadRequest(f'{LABELS[field]} must be a valid {scheme} URL.') from None
        host = host.rstrip('.')
        if len(host) > 253 or len(host.split('.')) < 2 or not all(
            DNS_LABEL.fullmatch(label) for label in host.split('.')
        ):
            raise BadRequest(f'{LABELS[field]} must use a DNS hostname.')
        try:
            ip_address(host)
        except ValueError:
            pass
        else:
            raise BadRequest(f'{LABELS[field]} must use a DNS hostname.')
        approved = {item.strip().lower().rstrip('.') for item in os.environ.get('AGOGE_MQTT_ALLOWED_HOSTS', '').split(',')}
        for endpoint_field in URL_PROTOCOLS:
            endpoint = os.environ.get(PUBLIC_FIELDS[endpoint_field], '')
            try:
                deployed_host, _ = parse_tls_url(endpoint, *URL_PROTOCOLS[endpoint_field])
            except NotReady:
                continue
            approved.add(deployed_host.rstrip('.'))
        suffix = dns_suffix.strip('.').lower()
        if host not in approved and not (suffix and (host == suffix or host.endswith(f'.{suffix}'))):
            raise BadRequest(f'{LABELS[field]} must use the site domain or a hostname approved by the deployment.')

    def prepare_update(self, settings, data, dns_suffix):
        """Validate a patch and stage secret versions before the Firestore commit."""
        options = self.options(settings)
        updates = {}
        replacements = {}
        for key, value in data.items():
            if value is not None and (not isinstance(value, str) or len(value) > 2048):
                raise BadRequest(f'{LABELS[key]} must be text of at most 2048 characters.')
            try:
                encoded = value.encode('utf-8') if value is not None else b''
            except UnicodeError:
                raise BadRequest(f'{LABELS[key]} must be valid UTF-8 text.') from None
            if key in SECRET_FIELDS:
                if value:
                    if not value.strip():
                        raise BadRequest(f'{LABELS[key]} must include non-whitespace characters.')
                    if key == 'mqtt_credential_key' and len(encoded) < 32:
                        raise BadRequest('Session credential key must be at least 32 bytes.')
                    replacements[key] = value
                continue
            normalized = (value.strip() or None) if value is not None else None
            if normalized == (options[key] or None):
                continue
            if key == 'mqtt_admin_username' and '\0' in (normalized or ''):
                raise BadRequest('Broker management username must be valid MQTT text.')
            if normalized and key in URL_PROTOCOLS:
                self._validate_host(key, normalized, dns_suffix)
            updates[key] = normalized

        changed_destination = updates.get('mqtt_url') or (
            updates.get('mqtt_admin_username') and updates.get('mqtt_url', options['mqtt_url'])
        )
        if changed_destination and 'mqtt_admin_password' not in replacements:
            raise BadRequest('Enter the broker management password when changing the MQTT address or management username.')

        if not updates and not replacements:
            return {}
        self.require_no_open_sessions()
        if replacements:
            # If a prior write set a single field, retain it without ending the
            # deployment fallback for the remaining field. Fully replacing both
            # values also lets an admin recover an inaccessible prior version.
            if settings.get('secret_version') and replacements.keys() != SECRET_FIELDS.keys():
                current = self.credentials(settings)
                for key in SECRET_FIELDS.keys() - replacements.keys():
                    if settings.get(f'{key}_configured'):
                        replacements[key] = current[key]
            updates['secret_version'] = self.stage_credentials(replacements)
            updates.update({f'{key}_configured': key in replacements for key in SECRET_FIELDS})
        updates['revision'] = uuid4().hex
        return updates

    def stage_credentials(self, values):
        try:
            version = self.secret_client.add_secret_version(
                parent=self.secret_path,
                payload={'data': json.dumps(values).encode()},
                retry=None,
                timeout=5,
            )
        except GoogleAPIError:
            raise NotReady('The digital twin credentials could not be saved. Check the project Secret Manager setup.') from None
        return version.name.rsplit('/', 1)[-1]

    def require_no_open_sessions(self, transaction=None):
        active = self.db.db.collection(DbCollections.DIGITAL_TWIN_SESSION.value).where(
            filter=FieldFilter('open', '==', True),
        ).limit(1).get(transaction=transaction)
        if active:
            raise Conflict('End all open digital twin sessions before changing broker settings.')

    def commit(self, saved_settings, updates, transaction):
        current = self.read(transaction)
        if current.get('revision') != saved_settings.get('revision'):
            raise Conflict('Digital twin settings changed. Reload the project settings and try again.')
        self.require_no_open_sessions(transaction)
        transaction.set(self.document, updates, merge=True)
