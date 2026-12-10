"""Provision session-scoped accounts on the shared Mosquitto TLS broker."""

import hashlib
import hmac
import json
import re
import ssl
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from paho.mqtt import client as mqtt

from common.exceptions import NotReady
from common.services.lab_connection_number import PHYSICAL_LAB_MQTT_TOPIC_ID_PATTERN
from .mqtt_project_settings import parse_tls_url


CONTROL_TOPIC = "$CONTROL/dynamic-security/v1"
RESPONSE_TOPIC = CONTROL_TOPIC + "/response"
SESSION_ID = re.compile(r"[0-9a-f]{32}")
TOPIC_ROOT = re.compile(r"agoge/twin/[a-z][a-z0-9-]{4,28}[a-z0-9]/[0-9a-f]{32}")
PHYSICAL_TOPIC_ROOT = re.compile(r"agoge/twin/physical/9[0-9]{4}")
ROLES = ("publisher", "subscriber")
OBSERVER_ROLE = "observer"
TELEMETRY_SAMPLE_SECONDS = 1.5


@dataclass(frozen=True)
class BrokerCredentials:
    username: str
    password: str = field(repr=False)


class DigitalTwinBroker:
    """Mosquitto Dynamic Security adapter for an administrator-configured broker."""

    def __init__(
        self,
        broker_url: str,
        admin_username: str,
        admin_password: str,
        credential_key: str,
        subscriber_url: str | None = None,
        *,
        settings_revision: str | None = None,
    ):
        self.broker_url = broker_url
        self.subscriber_url = subscriber_url or broker_url
        self.settings_revision = settings_revision
        self._host, self._port = parse_tls_url(broker_url, "mqtts", 8883)
        if subscriber_url:
            parse_tls_url(subscriber_url, "wss", 443)
        if not admin_username or not admin_password or len(credential_key.encode()) < 32:
            raise NotReady("Digital twin broker credentials are missing or invalid.")
        self._admin_username = admin_username
        self._admin_password = admin_password
        self._credential_key = credential_key.encode()

    @classmethod
    def from_project(cls, settings):
        saved = settings.read()
        options = settings.options(saved)
        credentials = settings.credentials(saved)
        return cls(
            broker_url=options['mqtt_url'] or '',
            admin_username=options['mqtt_admin_username'] or '',
            admin_password=credentials['mqtt_admin_password'],
            credential_key=credentials['mqtt_credential_key'],
            subscriber_url=options['mqtt_wss_url'],
            settings_revision=saved.get('revision'),
        )

    @staticmethod
    def _username(session_id: str, role: str) -> str:
        if not SESSION_ID.fullmatch(session_id) or role not in (*ROLES, OBSERVER_ROLE):
            raise ValueError("Invalid digital twin session or broker role.")
        return f"agoge-twin-{session_id}-{role}"

    def credentials(self, session_id: str, role: str) -> BrokerCredentials:
        username = self._username(session_id, role)
        password = hmac.new(self._credential_key, username.encode(), hashlib.sha256).hexdigest()
        return BrokerCredentials(username, password)

    def receipt_token(self, project: str, session_id: str, device_id: str) -> str:
        # Separate headset reporting credentials from every MQTT role.
        message = f'agoge-headset-receipt:{project}:{session_id}:{device_id}'.encode()
        return hmac.new(self._credential_key, message, hashlib.sha256).hexdigest()

    @staticmethod
    def _validate_topic(session_id: str, topic_root: str) -> bool:
        if SESSION_ID.fullmatch(session_id):
            if PHYSICAL_TOPIC_ROOT.fullmatch(topic_root):
                return True
            if TOPIC_ROOT.fullmatch(topic_root) and topic_root.endswith(f"/{session_id}"):
                return False
        raise ValueError("Invalid digital twin topic root.")

    def provision(self, session_id: str, topic_root: str) -> None:
        physical = self._validate_topic(session_id, topic_root)
        topic_filter = f"{topic_root}/#"
        self._require_restricted_defaults()
        role_acls = [("subscriber", ("subscribeLiteral", "publishClientReceive"))]
        if not physical:
            role_acls.insert(0, ("publisher", ("publishClientSend",)))
        commands = []
        for role, acl_types in role_acls:
            account = self.credentials(session_id, role)
            commands.extend(
                [
                    {
                        "command": "createRole",
                        "rolename": account.username,
                        "acls": [
                            {"acltype": acl_type, "topic": topic_filter, "allow": True}
                            for acl_type in acl_types
                        ],
                    },
                    {
                        "command": "createClient",
                        "username": account.username,
                        "password": account.password,
                        "roles": [{"rolename": account.username}],
                    },
                ]
            )
        commands.append(self._observer_command(session_id))
        self._apply(commands, {"createRole": "Role already exists", "createClient": "Client already exists"})

    def provision_observer(self, session_id: str) -> None:
        """Upgrade an active session created before connection monitoring."""
        self._apply([self._observer_command(session_id)], {"createClient": "Client already exists"})

    def _observer_command(self, session_id: str) -> dict:
        observer = self.credentials(session_id, OBSERVER_ROLE)
        return {
            "command": "createClient",
            "username": observer.username,
            "password": observer.password,
            "roles": [{"rolename": self._username(session_id, "subscriber")}],
        }

    def revoke(self, session_id: str, *, viewers_only=False) -> None:
        roles = ("subscriber",) if viewers_only else ROLES
        usernames = [self._username(session_id, role) for role in roles]
        clients = [*usernames, self._username(session_id, OBSERVER_ROLE)]
        commands = [{"command": "deleteClient", "username": name} for name in clients]
        commands.extend({"command": "deleteRole", "rolename": name} for name in usernames)
        self._apply(commands, {"deleteClient": "Client not found", "deleteRole": "Role not found"})

    def connection_counts(self, session_id: str, *, physical_topic_id: str | None = None) -> tuple[int | None, int | None]:
        if physical_topic_id is None:
            publisher_name = self._username(session_id, "publisher")
        elif re.fullmatch(PHYSICAL_LAB_MQTT_TOPIC_ID_PATTERN, physical_topic_id):
            publisher_name = f"agoge-physical-{physical_topic_id}-publisher"
        else:
            raise ValueError("Invalid physical lab MQTT topic ID.")
        commands = [
            {"command": "getClient", "username": publisher_name},
            {"command": "getClient", "username": self._username(session_id, "subscriber")},
        ]
        publisher, subscriber = self._apply(commands, {"getClient": "Client not found"})
        return self._connection_count(publisher), self._connection_count(subscriber)

    @staticmethod
    def _connection_count(response: dict) -> int | None:
        connections = response.get("data", {}).get("client", {}).get("connections")
        # Mosquitto 2.0 does not report connections. Even 2.1 exposes addresses,
        # rather than active client IDs, so only return the aggregate count.
        return len(connections) if isinstance(connections, list) else None

    def sample_telemetry(self, session_id: str, topic_root: str) -> bool:
        self._validate_topic(session_id, topic_root)
        observer = self.credentials(session_id, OBSERVER_ROLE)
        client = self._mqtt_client(observer.username, observer.password)
        subscribed = None
        observed = False

        def connected(client, _userdata, _flags, reason, _properties):
            nonlocal subscribed
            if reason.is_failure:
                subscribed = False
                return
            result, _ = client.subscribe(
                f"{topic_root}/#",
                options=mqtt.SubscribeOptions(qos=0, retainHandling=2),
            )
            if result != mqtt.MQTT_ERR_SUCCESS:
                subscribed = False

        def acknowledged(_client, _userdata, _mid, reasons, _properties):
            nonlocal subscribed
            subscribed = bool(reasons) and all(not reason.is_failure for reason in reasons)

        def received(_client, _userdata, message):
            nonlocal observed
            if not message.retain and (message.topic == topic_root or message.topic.startswith(f"{topic_root}/")):
                observed = True

        client.on_connect = connected
        client.on_subscribe = acknowledged
        client.on_message = received
        try:
            client.connect(self._host, self._port, keepalive=15)
            self._wait_for(client, lambda: subscribed is not None)
            if not subscribed:
                raise NotReady("The digital twin broker denied telemetry observation.")
            deadline = monotonic() + TELEMETRY_SAMPLE_SECONDS
            while not observed and (remaining := deadline - monotonic()) > 0:
                if client.loop(timeout=min(0.2, remaining)) != mqtt.MQTT_ERR_SUCCESS:
                    raise NotReady("The digital twin broker disconnected during telemetry observation.")
            return observed
        except OSError:
            raise NotReady("The digital twin broker is unavailable.") from None
        finally:
            client.disconnect()

    def _require_restricted_defaults(self) -> None:
        response = self._apply([{"command": "getDefaultACLAccess"}], {})[0]
        configured = {item["acltype"]: item["allow"] for item in response.get("data", {}).get("acls", [])}
        if any(configured.get(key) is not False for key in ("publishClientSend", "publishClientReceive", "subscribe")):
            raise NotReady("The digital twin broker must deny publishing, receiving, and subscribing by default.")

    def _apply(self, commands: list[dict], repeat_errors: dict[str, str]) -> list[dict]:
        controls = [{**command, "correlationData": uuid4().hex} for command in commands]
        expected = {control["correlationData"]: control["command"] for control in controls}
        responses = self._exchange(controls, expected)
        for response in responses:
            error = response.get("error")
            if error and repeat_errors.get(response["command"]) != error:
                raise NotReady("The digital twin broker rejected a session configuration change.")
        return responses

    @staticmethod
    def _mqtt_client(username: str, password: str):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5, reconnect_on_failure=False)
        client.username_pw_set(username, password)
        client.tls_set_context(ssl.create_default_context())
        client.connect_timeout = 5
        return client

    @staticmethod
    def _wait_for(client, predicate):
        deadline = monotonic() + 5
        while not predicate():
            remaining = deadline - monotonic()
            if remaining <= 0 or client.loop(timeout=min(0.2, remaining)) != mqtt.MQTT_ERR_SUCCESS:
                raise NotReady("The digital twin broker did not respond.")

    def _exchange(self, controls: list[dict], expected: dict[str, str]) -> list[dict]:
        subscribed = None
        results = {}
        client = self._mqtt_client(self._admin_username, self._admin_password)

        def connected(client, _userdata, _flags, reason, _properties):
            nonlocal subscribed
            if reason.is_failure:
                subscribed = False
                return
            result, _ = client.subscribe(RESPONSE_TOPIC, qos=1)
            if result != mqtt.MQTT_ERR_SUCCESS:
                subscribed = False

        def acknowledged(_client, _userdata, _mid, reasons, _properties):
            nonlocal subscribed
            subscribed = bool(reasons) and all(not reason.is_failure for reason in reasons)

        def received(_client, _userdata, message):
            if message.topic != RESPONSE_TOPIC or message.retain:
                return
            try:
                replies = json.loads(message.payload)["responses"]
                for response in replies:
                    key = response.get("correlationData")
                    if key in expected and response.get("command") == expected[key]:
                        results[key] = response
            except (ValueError, TypeError, KeyError, AttributeError):
                return

        client.on_connect = connected
        client.on_subscribe = acknowledged
        client.on_message = received
        try:
            client.connect(self._host, self._port, keepalive=15)
            self._wait_for(client, lambda: subscribed is not None)
            if not subscribed:
                raise NotReady("The digital twin broker denied the control connection.")
            message = client.publish(CONTROL_TOPIC, json.dumps({"commands": controls}), qos=1)
            if message.rc != mqtt.MQTT_ERR_SUCCESS:
                raise NotReady("The digital twin broker is unavailable.")
            self._wait_for(client, lambda: len(results) == len(expected))
            return [results[key] for key in expected]
        except OSError:
            raise NotReady("The digital twin broker is unavailable.") from None
        finally:
            client.disconnect()
