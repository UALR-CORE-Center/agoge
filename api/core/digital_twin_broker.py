"""Provision session-scoped accounts on the shared Mosquitto TLS broker."""

import hashlib
import hmac
import json
import os
import re
import ssl
from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from paho.mqtt import client as mqtt

from common.exceptions import NotReady


CONTROL_TOPIC = "$CONTROL/dynamic-security/v1"
RESPONSE_TOPIC = CONTROL_TOPIC + "/response"
SESSION_ID = re.compile(r"[0-9a-f]{32}")
TOPIC_ROOT = re.compile(r"agoge/twin/[a-z][a-z0-9-]{4,28}[a-z0-9]/[0-9a-f]{32}")
ROLES = ("publisher", "subscriber")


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
    ):
        self.broker_url = broker_url
        self.subscriber_url = subscriber_url or broker_url
        self._host, self._port = self._parse_url(broker_url, "mqtts", 8883)
        if subscriber_url:
            self._parse_url(subscriber_url, "wss", 443)
        if not admin_username or not admin_password or len(credential_key.encode()) < 32:
            raise NotReady("Digital twin broker credentials are missing or invalid.")
        self._admin_username = admin_username
        self._admin_password = admin_password
        self._credential_key = credential_key.encode()

    @classmethod
    def from_environment(cls):
        return cls(
            broker_url=os.environ.get("AGOGE_MQTT_URL", ""),
            admin_username=os.environ.get("AGOGE_MQTT_ADMIN_USERNAME", ""),
            admin_password=os.environ.get("AGOGE_MQTT_ADMIN_PASSWORD", ""),
            credential_key=os.environ.get("AGOGE_MQTT_CREDENTIAL_KEY", ""),
            subscriber_url=os.environ.get("AGOGE_MQTT_WSS_URL"),
        )

    @staticmethod
    def _parse_url(value: str, scheme: str, default_port: int) -> tuple[str, int]:
        try:
            url = urlsplit(value)
            port = url.port
        except ValueError:
            raise NotReady("The digital twin broker URL is invalid.") from None
        if (
            url.scheme != scheme
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or port == 0
            or (scheme == "mqtts" and url.path not in ("", "/"))
        ):
            raise NotReady("The digital twin broker requires a valid TLS URL.")
        return url.hostname, port or default_port

    @staticmethod
    def _username(session_id: str, role: str) -> str:
        if not SESSION_ID.fullmatch(session_id) or role not in ROLES:
            raise ValueError("Invalid digital twin session or broker role.")
        return f"agoge-twin-{session_id}-{role}"

    def credentials(self, session_id: str, role: str) -> BrokerCredentials:
        username = self._username(session_id, role)
        password = hmac.new(self._credential_key, username.encode(), hashlib.sha256).hexdigest()
        return BrokerCredentials(username, password)

    def provision(self, session_id: str, topic_root: str) -> None:
        if not TOPIC_ROOT.fullmatch(topic_root) or not topic_root.endswith(f"/{session_id}"):
            raise ValueError("Invalid digital twin topic root.")
        topic_filter = f"{topic_root}/#"
        publisher = self.credentials(session_id, "publisher")
        subscriber = self.credentials(session_id, "subscriber")
        self._require_restricted_defaults()
        role_acls = (
            (publisher, ("publishClientSend",)),
            (subscriber, ("subscribeLiteral", "publishClientReceive")),
        )
        commands = []
        for account, acl_types in role_acls:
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
        self._apply(commands, {"createRole": "Role already exists", "createClient": "Client already exists"})

    def revoke(self, session_id: str) -> None:
        usernames = [self._username(session_id, role) for role in ROLES]
        commands = [{"command": "deleteClient", "username": name} for name in usernames]
        commands.extend({"command": "deleteRole", "rolename": name} for name in usernames)
        self._apply(commands, {"deleteClient": "Client not found", "deleteRole": "Role not found"})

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

    def _exchange(self, controls: list[dict], expected: dict[str, str]) -> list[dict]:
        subscribed = False
        results = {}
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5, reconnect_on_failure=False)
        client.username_pw_set(self._admin_username, self._admin_password)
        client.tls_set_context(ssl.create_default_context())
        client.connect_timeout = 5

        def connected(client, _userdata, _flags, reason, _properties):
            if not reason.is_failure:
                client.subscribe(RESPONSE_TOPIC, qos=1)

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

        def wait_for(predicate):
            deadline = monotonic() + 5
            while not predicate():
                remaining = deadline - monotonic()
                if remaining <= 0 or client.loop(timeout=min(0.2, remaining)) != mqtt.MQTT_ERR_SUCCESS:
                    raise NotReady("The digital twin broker did not respond.")

        client.on_connect = connected
        client.on_subscribe = acknowledged
        client.on_message = received
        try:
            client.connect(self._host, self._port, keepalive=15)
            wait_for(lambda: subscribed)
            message = client.publish(CONTROL_TOPIC, json.dumps({"commands": controls}), qos=1)
            if message.rc != mqtt.MQTT_ERR_SUCCESS:
                raise NotReady("The digital twin broker is unavailable.")
            wait_for(lambda: len(results) == len(expected))
            return [results[key] for key in expected]
        except OSError:
            raise NotReady("The digital twin broker is unavailable.") from None
        finally:
            client.disconnect()
