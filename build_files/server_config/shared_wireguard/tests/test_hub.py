import base64
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess

import pytest

from build_files.server_config.shared_wireguard import hub_agent as agent
from build_files.server_config.shared_wireguard.bootstrap import render_hub_startup


def key(byte):
    return base64.b64encode(bytes([byte]) * 32).decode()


class GuestCommands:
    def __init__(self):
        self.exists = False
        self.calls = []
        self.config = ""
        self.firewall = ""

    def __call__(self, *args, data=None):
        self.calls.append(args)
        if args == ("wg", "show", "interfaces"):
            return agent.INTERFACE if self.exists else ""
        if args == ("wg", "genkey"):
            return key(1)
        if args == ("wg", "pubkey"):
            assert data.strip() == key(1)
            return key(2)
        if args[:2] == ("nft", "-f"):
            self.firewall = data
        if args[:3] == ("ip", "link", "add"):
            self.exists = True
        if args[:2] == ("wg", "syncconf"):
            path = Path(args[-1])
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            self.config = path.read_text()
        return ""


@pytest.fixture
def guest(tmp_path, monkeypatch):
    commands = GuestCommands()
    monkeypatch.setattr(agent, "run", commands)
    monkeypatch.setattr(agent, "RUN_DIR", tmp_path)
    (tmp_path / "peers.json").write_text("[]")
    (tmp_path / "listen-port").write_text("51820")
    return tmp_path, commands


def test_peers_apply_replace_and_keep_identity(guest):
    state, commands = guest
    agent.apply(state)
    assert '[Peer]' not in commands.config
    peers = [dict(public_key=key(3), tunnel_ip="10.201.0.7"), dict(public_key=key(4), tunnel_ip="10.201.0.9")]
    (state / "peers.json").write_text(json.dumps(peers))
    agent.apply(state)
    assert commands.config.count('[Peer]') == 2
    assert "AllowedIPs = 10.201.0.7/32" in commands.config
    (state / "peers.json").write_text(json.dumps(peers[1:]))
    agent.apply(state)
    assert key(3) not in commands.config and key(4) in commands.config
    assert commands.calls.count(("wg", "genkey")) == 1
    assert stat.S_IMODE((state / "private.key").stat().st_mode) == 0o600
    assert f'iifname "{agent.INTERFACE}" drop' in commands.firewall
    assert f'oifname "{agent.INTERFACE}" drop' in commands.firewall
    assert "flush ruleset" not in commands.firewall
    assert not any(args[:2] == ("ip", "route") for args in commands.calls)


@pytest.mark.parametrize("peers", [
    [{"public_key": "garbage", "tunnel_ip": "10.0.0.5"}],
    [{"public_key": key(3), "tunnel_ip": "0.0.0.0/0"}],
    [{"public_key": key(3), "tunnel_ip": "10.0.0.0/24"}],
    [{"public_key": key(3), "tunnel_ip": "169.254.169.254"}],
    [{"public_key": key(3), "tunnel_ip": "10.0.0.3"}, {"public_key": key(4), "tunnel_ip": "10.0.0.3"}],
    [{"public_key": key(3), "tunnel_ip": "10.0.0.3"}, {"public_key": key(3), "tunnel_ip": "10.0.0.4"}],
    [{"public_key": key(2), "tunnel_ip": "10.0.0.3"}],
])
def test_invalid_set_disables_interface_then_recovers(guest, peers):
    state, commands = guest
    agent.apply(state)
    (state / "peers.json").write_text(json.dumps(peers))
    with pytest.raises(ValueError):
        agent.apply(state)
    assert commands.calls[-1] == ("ip", "link", "set", "dev", agent.INTERFACE, "down")
    (state / "peers.json").write_text("[]")
    agent.apply(state)
    assert commands.calls[-1] == ("ip", "link", "set", "dev", agent.INTERFACE, "up")


def test_existing_corrupt_key_is_preserved(guest):
    state, commands = guest
    (state / "private.key").write_text("damaged")
    (state / "private.key").chmod(0o600)
    with pytest.raises(ValueError):
        agent.apply(state)
    assert ("wg", "genkey") not in commands.calls
    assert (state / "private.key").read_text() == "damaged"


def test_firewall_failure_disables_live_interface(guest, monkeypatch):
    state, commands = guest
    agent.apply(state)
    def fail_filter(*args, **kwargs):
        if args[0] == "nft":
            raise subprocess.CalledProcessError(1, args)
        return commands(*args, **kwargs)
    monkeypatch.setattr(agent, "run", fail_filter)
    with pytest.raises(subprocess.CalledProcessError):
        agent.apply(state)
    assert commands.calls[-1][-1] == "down"


def test_startup_installs_and_preserves_admin_peers_and_first_start_hook(tmp_path):
    state = tmp_path / "state"
    bindir = tmp_path / "installed"
    units = tmp_path / "units"
    units.mkdir()
    commands = tmp_path / "commands"
    commands.mkdir()
    for command in ["systemctl", "nft", "wg", "ip"]:
        binary = commands / command
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
    ready = shlex.quote(str(tmp_path / "ready"))
    log = shlex.quote(str(tmp_path / "log"))
    hook = f"test -f {ready} || exit 1\necho performed >> {log}\n"
    script = render_hub_startup(54921, hook)
    assert "@HUB_AGENT@" not in script and "@FIRST_START_HOOK@" not in script
    assert 'echo performed' not in script
    script = (script.replace("/etc/agoge-wireguard-hub", str(state), 1)
              .replace("/usr/local/lib/agoge-wireguard-hub", str(bindir))
              .replace("/etc/systemd/system", str(units)))
    startup = tmp_path / "metadata-startup"
    startup.write_text(script)
    subprocess.run(["bash", "-n", startup], check=True)
    env = {**os.environ, "PATH": str(commands) + os.pathsep + os.environ["PATH"]}
    start = ["bash", str(startup)]
    assert subprocess.run(start, env=env).returncode != 0
    assert not (state / "operator-first-start.done").exists()
    (state / "peers.json").write_text('[{"operator": "edit"}]')
    (tmp_path / "ready").touch()
    for _ in range(2):
        subprocess.run(start, env=env, check=True)
    assert sorted(p.name for p in units.iterdir()) == ["agoge-wireguard-hub.service", "agoge-wireguard-hub.timer"]
    assert (state / "listen-port").read_text().strip() == "54921"
    assert (state / "peers.json").read_text() == '[{"operator": "edit"}]'
    assert (tmp_path / "log").read_text().splitlines() == ["performed"]
    assert (bindir / "hub_agent.py").read_bytes() == Path(agent.__file__).read_bytes()


@pytest.mark.parametrize("port", [0, "42", 65536, True])
def test_bad_listener_rejected(port):
    with pytest.raises(ValueError):
        render_hub_startup(port)
