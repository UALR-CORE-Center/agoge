from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from common.exceptions import NotReady
from core.digital_twin_broker import DigitalTwinBroker


SESSION = "a" * 32
TOPIC = f"agoge/twin/agoge-test/{SESSION}"
DEFAULT_ACLS = [
    {"acltype": acl_type, "allow": False}
    for acl_type in ("publishClientSend", "publishClientReceive", "subscribe")
]


@pytest.fixture
def broker():
    return DigitalTwinBroker("mqtts://broker.example.org", "control", "password", "k" * 32)


def test_provision_retries_use_same_accounts_and_limit_each_role(broker, monkeypatch):
    batches = []

    def exchange(controls, _expected):
        batches.append(controls)
        if controls[0]["command"] == "getDefaultACLAccess":
            return [{**controls[0], "data": {"acls": DEFAULT_ACLS}}]
        if len(batches) > 2:
            return [
                {"command": control["command"], "error": (
                    "Role already exists" if control["command"] == "createRole" else "Client already exists"
                )}
                for control in controls
            ]
        return [{"command": control["command"]} for control in controls]

    monkeypatch.setattr(broker, "_exchange", exchange)
    broker.provision(SESSION, TOPIC)
    broker.provision(SESSION, TOPIC)

    first = [{k: v for k, v in control.items() if k != "correlationData"} for control in batches[1]]
    second = [{k: v for k, v in control.items() if k != "correlationData"} for control in batches[3]]
    assert first == second
    assert first[0]["acls"] == [
        {"acltype": "publishClientSend", "topic": f"{TOPIC}/#", "allow": True}
    ]
    assert first[2]["acls"] == [
        {"acltype": "subscribeLiteral", "topic": f"{TOPIC}/#", "allow": True},
        {"acltype": "publishClientReceive", "topic": f"{TOPIC}/#", "allow": True},
    ]
    assert first[1]["password"] != first[3]["password"]
    assert first[4]["username"].endswith("-observer")
    assert first[4]["roles"] == [{"rolename": first[3]["username"]}]
    assert first[4]["password"] != first[3]["password"]


def test_broker_rejects_permissive_defaults(broker, monkeypatch):
    permissive = [{**item, "allow": item["acltype"] == "subscribe"} for item in DEFAULT_ACLS]

    def exchange(controls, _expected):
        assert len(controls) == 1 and controls[0]["command"] == "getDefaultACLAccess"
        return [{**controls[0], "data": {"acls": permissive}}]

    monkeypatch.setattr(broker, "_exchange", exchange)
    with pytest.raises(NotReady, match="deny"):
        broker.provision(SESSION, TOPIC)


@pytest.mark.parametrize("topic", [f"agoge/twin/+/{'a' * 32}", f"agoge/twin/agoge-test/{'b' * 32}"])
def test_provision_rejects_unscoped_topics(broker, topic):
    with pytest.raises(ValueError, match="topic"):
        broker.provision(SESSION, topic)


def test_revoke_removes_clients_and_roles_even_on_retry(broker, monkeypatch):
    commands = []

    def exchange(controls, _expected):
        commands.extend(control["command"] for control in controls)
        return [
            {"command": control["command"], "error": (
                "Client not found" if control["command"] == "deleteClient" else "Role not found"
            )}
            for control in controls
        ]

    monkeypatch.setattr(broker, "_exchange", exchange)
    broker.revoke(SESSION)
    assert commands == ["deleteClient", "deleteClient", "deleteClient", "deleteRole", "deleteRole"]


def test_connection_counts_use_sockets_and_keep_older_broker_count_unknown(broker, monkeypatch):
    def exchange(controls, _expected):
        assert [control["command"] for control in controls] == ["getClient", "getClient"]
        assert [control["username"].rsplit("-", 1)[1] for control in controls] == ["publisher", "subscriber"]
        return [
            {"data": {"client": {"username": controls[0]["username"]}}},
            {"data": {"client": {"connections": [{"address": "192.0.2.1"}] * 2}}},
        ]

    monkeypatch.setattr(broker, "_exchange", exchange)
    assert broker.connection_counts(SESSION) == (None, 2)


def test_physical_twin_broker_only_manages_session_viewers(broker, monkeypatch):
    controls = []

    def exchange(batch, _expected):
        controls.extend(batch)
        if batch[0]["command"] == "getDefaultACLAccess":
            return [{**batch[0], "data": {"acls": DEFAULT_ACLS}}]
        return [{**control, "data": {"client": {"connections": []}}} for control in batch]

    monkeypatch.setattr(broker, "_exchange", exchange)
    topic = "agoge/twin/physical/90042"
    broker.provision(SESSION, topic)
    assert [control["command"] for control in controls] == [
        "getDefaultACLAccess", "createRole", "createClient", "createClient",
    ]
    assert controls[1]["acls"] == [
        {"acltype": "subscribeLiteral", "topic": f"{topic}/#", "allow": True},
        {"acltype": "publishClientReceive", "topic": f"{topic}/#", "allow": True},
    ]
    assert controls[2]["username"].endswith("-subscriber")
    assert controls[3]["username"].endswith("-observer")

    controls.clear()
    assert broker.connection_counts(SESSION, physical_topic_id="90042") == (0, 0)
    assert controls[0]["username"] == "agoge-physical-90042-publisher"
    controls.clear()
    broker.revoke(SESSION, viewers_only=True)
    assert [control["command"] for control in controls] == ["deleteClient", "deleteClient", "deleteRole"]
    assert all("publisher" not in str(control) for control in controls)


def test_sample_ignores_retained_and_unrelated_messages(broker, monkeypatch):
    client = Mock()
    broker_client = Mock(return_value=client)
    monkeypatch.setattr(broker, "_mqtt_client", broker_client)
    client.subscribe.return_value = (0, 1)
    ok = SimpleNamespace(is_failure=False)
    events = iter([
        lambda: client.on_connect(client, None, None, ok, None),
        lambda: client.on_subscribe(client, None, 1, [ok], None),
        lambda: client.on_message(client, None, SimpleNamespace(topic=TOPIC + "/state", retain=True)),
        lambda: client.on_message(client, None, SimpleNamespace(topic=TOPIC + "-other/state", retain=False)),
        lambda: client.on_message(client, None, SimpleNamespace(topic=TOPIC + "/state", retain=False)),
    ])

    def loop(**_kwargs):
        next(events)()
        return 0

    client.loop.side_effect = loop
    assert broker.sample_telemetry(SESSION, TOPIC) is True
    assert client.loop.call_count == 5
    assert broker_client.call_args.args[0].endswith("-observer")
    assert client.subscribe.call_args.args == (TOPIC + "/#",)
    assert client.subscribe.call_args.kwargs["options"].retainHandling == 2
    client.disconnect.assert_called_once()
