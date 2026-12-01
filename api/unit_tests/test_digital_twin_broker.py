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
    assert commands == ["deleteClient", "deleteClient", "deleteRole", "deleteRole"]
