#!/usr/bin/python3
"""Apply root-managed tunnel peers on the central Agoge host."""
import base64
import binascii
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


STATE = Path("/etc/agoge-wireguard-hub")
RUN_DIR = Path("/run")
INTERFACE = "wg-agoge-hub"
PRIVATE_RANGES = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))

# Drop decrypted packets even if the image already allows forwarding. Only
# this interface is matched. Handshakes arrive through the host's network NIC.
FILTER = f"""add table inet agoge_wg_hub
delete table inet agoge_wg_hub
table inet agoge_wg_hub {{
    chain input {{
        type filter hook input priority -10; policy accept;
        iifname "{INTERFACE}" drop
    }}
    chain forward {{
        type filter hook forward priority -10; policy accept;
        iifname "{INTERFACE}" drop
        oifname "{INTERFACE}" drop
    }}
}}
"""


def run(*args, data=None):
    # wg can echo offending configuration lines on errors. Never send its
    # stderr or configuration (including the server key) to the serial log.
    return subprocess.run(
        args, input=data, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=True, timeout=30,
    ).stdout.strip()


def valid_key(value):
    if not isinstance(value, str) or len(value) != 44:
        return False
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        return False
    return len(raw) == 32 and any(raw) and base64.b64encode(raw).decode("ascii") == value


def read_peers(path):
    peers = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(peers, list):
        raise ValueError("expected a list of peers")
    addresses = set()
    keys = set()
    normalized = []
    for peer in peers:
        if not isinstance(peer, dict) or set(peer) != {"public_key", "tunnel_ip"}:
            raise ValueError("each peer needs a public_key and tunnel_ip")
        key = peer["public_key"]
        if not valid_key(key) or key in keys:
            raise ValueError("invalid or duplicate peer public key")
        if not isinstance(peer["tunnel_ip"], str):
            raise ValueError("expected a private IPv4 tunnel address")
        address = ipaddress.IPv4Address(peer["tunnel_ip"])
        if address in addresses or not any(address in block for block in PRIVATE_RANGES):
            raise ValueError("expected a unique private IPv4 tunnel address")
        addresses.add(address)
        keys.add(key)
        normalized.append((key, address))
    return normalized


def hub_key(state):
    path = state / "private.key"
    if not path.exists():
        key = run("wg", "genkey")
        if not valid_key(key):
            raise ValueError("failed to generate a WireGuard key")
        with tempfile.NamedTemporaryFile(mode="w", dir=state, delete=False) as tmp:
            tmp.write(key + "\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    if path.stat().st_mode & 0o077:
        raise ValueError("hub key is accessible to other users")
    key = path.read_text(encoding="ascii").strip()
    if not valid_key(key):
        raise ValueError("existing server key is invalid")
    return key


def apply(state):
    # Serialize direct admin invocation with the periodic systemd job.
    with (state / "apply.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        interfaces = run("wg", "show", "interfaces").split()
        exists = INTERFACE in interfaces
        try:
            run("nft", "-f", "-", data=FILTER)
            port = int((state / "listen-port").read_text().strip())
            if not 1 <= port <= 65535:
                raise ValueError("invalid listen port")
            peers = read_peers(state / "peers.json")
            key = hub_key(state)
            public_key = run("wg", "pubkey", data=key + "\n")
            if any(public_key == peer_key for peer_key, _ in peers):
                raise ValueError("hub cannot be a peer of itself")
            if not exists:
                run("ip", "link", "add", "dev", INTERFACE, "type", "wireguard")
                exists = True
            with tempfile.NamedTemporaryFile(mode="w", dir=RUN_DIR) as config:
                config.write(f"[Interface]\nPrivateKey = {key}\nListenPort = {port}\n")
                for peer_key, address in peers:
                    config.write(f"\n[Peer]\nPublicKey = {peer_key}\nAllowedIPs = {address}/32\n")
                config.flush()
                run("wg", "syncconf", INTERFACE, config.name)
            run("ip", "link", "set", "dev", INTERFACE, "up")
        except Exception:
            # A revoked peer must not stay active after an invalid edit or a
            # failed firewall/configuration application. Next refresh retries.
            if exists:
                run("ip", "link", "set", "dev", INTERFACE, "down")
            raise


if __name__ == "__main__":
    try:
        apply(STATE)
    except subprocess.CalledProcessError as error:
        sys.exit(f"Agoge hub could not run {error.cmd[0]} (exit {error.returncode})")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"Agoge hub refresh failed ({type(error).__name__}); check the root-managed configuration")
