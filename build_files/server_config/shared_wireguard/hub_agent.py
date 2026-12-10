#!/usr/bin/python3
"""Apply root-managed tunnel peers on the central Agoge host."""
import base64
import binascii
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from uuid import UUID


STATE = Path("/etc/agoge-wireguard-hub")
RUN_DIR = Path("/run")
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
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
            return key, public_key, port
        except Exception:
            # A revoked peer must not stay active after an invalid edit or a
            # failed firewall/configuration application. Next refresh retries.
            if exists:
                run("ip", "link", "set", "dev", INTERFACE, "down")
            raise


# Each relay interface lives in its own network namespace, but its encrypted
# UDP socket stays in the namespace in which WireGuard created the interface.
# This allows identical student and equipment subnets in different labs.
METADATA = "http://169.254.169.254/computeMetadata/v1/instance/"
TUNNEL = ipaddress.IPv4Network("10.254.254.0/30")
NAMESPACE = re.compile(r"agoge-hub-(52[0-9]{3})-[a-f0-9]{32}")
DEVICE = re.compile(r"agwg52[0-9]{3}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("unexpected metadata redirect")


HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def read_links():
    request = urllib.request.Request(METADATA + "attributes/agoge-hub-links",
                                     headers={"Metadata-Flavor": "Google"})
    try:
        with HTTP.open(request, timeout=5) as response:
            raw = response.read(262145)
            if len(raw) > 262144:
                raise ValueError("oversized link manifest")
            return json.loads(raw)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return None


def publish_status(status):
    # Never report configuration, private keys, or connection endpoints.
    request = urllib.request.Request(
        METADATA + "guest-attributes/agoge-hub/status",
        headers={"Metadata-Flavor": "Google", "Content-Type": "application/json"},
        data=json.dumps(status, separators=(",", ":")).encode("ascii"), method="PUT",
    )
    with HTTP.open(request, timeout=5) as response:
        if response.status not in (200, 201, 204):
            raise ValueError("guest attribute update failed")


def private_network(value):
    if not isinstance(value, str):
        raise ValueError("expected a subnet")
    network = ipaddress.IPv4Network(value)
    if (str(network) != value or network.overlaps(TUNNEL)
            or not any(network.subnet_of(block) for block in PRIVATE_RANGES)):
        raise ValueError("expected a canonical private subnet outside the tunnel")
    return network


def validate_links(manifest, public_key, listen_port, now):
    if manifest is None:
        return "", {}
    if not isinstance(manifest, dict) or set(manifest) != {"revision", "links"}:
        raise ValueError("invalid link manifest")
    revision, links = manifest["revision"], manifest["links"]
    if (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision)
            or not isinstance(links, list) or len(links) > 1000):
        raise ValueError("invalid revision or link list")
    ports = {listen_port}
    keys = {public_key}
    desired = {}
    for link in links:
        if not isinstance(link, dict) or set(link) != {
            "port", "cloud_key", "physical_key", "student_subnets", "equipment_subnet", "expires"
        }:
            raise ValueError("invalid link")
        if type(link["expires"]) is not int or link["expires"] <= 0:
            raise ValueError("invalid link expiration")
        if link["expires"] <= now:
            continue
        port = link["port"]
        if type(port) is not int or not 52000 <= port <= 52999 or port in ports:
            raise ValueError("invalid or duplicate relay port")
        ports.add(port)
        for key in (link["cloud_key"], link["physical_key"]):
            if not valid_key(key) or key in keys:
                raise ValueError("invalid or duplicate relay key")
            keys.add(key)
        students = link["student_subnets"]
        if not isinstance(students, list) or not 1 <= len(students) <= 16:
            raise ValueError("invalid student subnet list")
        networks = [private_network(link["equipment_subnet"])]
        for student in students:
            network = private_network(student)
            if any(network.overlaps(other) for other in networks):
                raise ValueError("overlapping networks within one pair")
            networks.append(network)
        # A port reassignment must retire the old network namespace and its
        # conntrack state. A revision for an unrelated lab must not disturb it.
        identity = dict(link, student_subnets=sorted(students))
        del identity["expires"]  # A renewal must not reset sessions.
        canonical = json.dumps([public_key, identity], sort_keys=True)
        digest = hashlib.sha256(canonical.encode("ascii")).hexdigest()[:32]
        desired[f"agoge-hub-{port}-{digest}"] = link
    return revision, desired


def relay_filter(device, link):
    students = ", ".join(link["student_subnets"])
    equipment = link["equipment_subnet"]
    return f"""table inet agoge_pair {{
    chain input {{
        type filter hook input priority filter; policy drop;
    }}
    chain forward {{
        type filter hook forward priority filter; policy drop;
        iifname "{device}" oifname "{device}" ip saddr {{ {students} }} ip daddr {equipment} ct state new,established,related accept
        iifname "{device}" oifname "{device}" ip saddr {equipment} ip daddr {{ {students} }} ct state established,related accept
    }}
}}
"""


def retire(namespace):
    # Explicit deletion revokes the interface even if an operator has a shell
    # open inside the namespace and deletion of its name would leave it alive.
    device = "agwg" + NAMESPACE.fullmatch(namespace).group(1)
    if device in run("ip", "netns", "exec", namespace, "wg", "show", "interfaces").split():
        run("ip", "-n", namespace, "link", "delete", "dev", device)
    run("ip", "netns", "delete", namespace)
    (RUN_DIR / namespace).unlink(missing_ok=True)


def prune(desired):
    # Recover from interrupted creates before reusing a UDP port. A host-side
    # relay device has never been enabled, so it can always be discarded.
    for device in run("wg", "show", "interfaces").split():
        if DEVICE.fullmatch(device):
            run("ip", "link", "delete", "dev", device)
    current = {line.split()[0] for line in run("ip", "netns", "list").splitlines()
               if line.strip() and NAMESPACE.fullmatch(line.split()[0])}
    # A killed startup may have created the interface but never enabled the
    # forwarding rules or finished routing. Only reuse completed namespaces.
    active = set()
    for namespace in current:
        if namespace in desired and (RUN_DIR / namespace).is_file():
            active.add(namespace)
        else:
            retire(namespace)
    return active


def create_pair(namespace, link, private_key):
    port = link["port"]
    device = f"agwg{port}"
    inside = ("ip", "netns", "exec", namespace)
    students = ", ".join(link["student_subnets"])
    config = (f"[Interface]\nPrivateKey = {private_key}\nListenPort = {port}\n"
              f"[Peer]\nPublicKey = {link['cloud_key']}\nAllowedIPs = 10.254.254.1/32, {students}\n"
              f"[Peer]\nPublicKey = {link['physical_key']}\nAllowedIPs = 10.254.254.2/32, {link['equipment_subnet']}\n")
    marker = RUN_DIR / namespace
    marker.unlink(missing_ok=True)
    run("ip", "netns", "add", namespace)
    run("ip", "link", "add", "dev", device, "type", "wireguard")
    run("ip", "link", "set", "dev", device, "netns", namespace)
    # Apply the default-deny policy before bringing up the only data interface.
    run(*inside, "nft", "-f", "-", data=relay_filter(device, link))
    run(*inside, "sysctl", "-qw", "net.ipv4.ip_forward=1",
        "net.ipv4.conf.all.send_redirects=0", f"net.ipv4.conf.{device}.send_redirects=0")
    run(*inside, "wg", "setconf", device, "/dev/stdin", data=config)
    run("ip", "-n", namespace, "link", "set", "dev", device, "mtu", "1420", "up")
    for network in (*link["student_subnets"], link["equipment_subnet"]):
        run("ip", "-n", namespace, "route", "add", network, "dev", device)
    marker.touch(mode=0o600)


def pair_status(namespace, link):
    device = f"agwg{link['port']}"
    inspect = ("ip", "netns", "exec", namespace, "wg", "show", device)
    handshakes = dict(line.split() for line in run(*inspect, "latest-handshakes").splitlines())
    # Linux WireGuard adds received keepalives to each peer's transfer
    # counter. Plaintext interface counters miss empty transport packets.
    received = {key: int(rx) for key, rx, _ in
                (line.split() for line in run(*inspect, "transfer").splitlines())}
    cloud = link["cloud_key"]
    physical = link["physical_key"]
    if handshakes.keys() != {cloud, physical} or received.keys() != handshakes.keys():
        raise ValueError("unexpected relay peers")
    return {
        "port": link["port"],
        "cloud_handshake": int(handshakes[cloud]),
        "physical_handshake": int(handshakes[physical]),
        "cloud_received_bytes": received[cloud],
        "physical_received_bytes": received[physical],
    }


def read_boot_id():
    # The kernel changes this ID whenever counters reset after a VM reboot.
    return str(UUID(BOOT_ID_PATH.read_text(encoding="ascii").strip()))


def refresh(state):
    # Use a separate lock across both the original manual peer update and the
    # relay update so a delayed refresh cannot resurrect a revoked connection.
    with (state / "refresh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            key, public_key, port = apply(state)
            manifest = read_links()
            revision, desired = validate_links(manifest, public_key, port, time.time())
        except Exception:
            # Includes metadata failures. No stale desired state is cached.
            prune({})
            raise
        active = prune(desired)
        links = []
        for namespace, link in desired.items():
            try:
                if namespace not in active:
                    create_pair(namespace, link, key)
                links.append(pair_status(namespace, link))
            except Exception:
                # Remove a partially configured or externally changed link.
                # The other namespaces keep their sessions.
                prune({name: value for name, value in desired.items() if name != namespace})
                raise
        try:
            publish_status({"revision": revision, "public_key": public_key, "links": links,
                            "refreshed_at": int(time.time()), "boot_id": read_boot_id()})
        except urllib.error.HTTPError as error:
            # An older manually managed hub can have guest attributes disabled.
            if manifest is not None or error.code not in (403, 404):
                raise


if __name__ == "__main__":
    try:
        refresh(STATE)
    except subprocess.CalledProcessError as error:
        sys.exit(f"Agoge hub could not run {error.cmd[0]} (exit {error.returncode})")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"Agoge hub refresh failed ({type(error).__name__}); check the root-managed configuration")
