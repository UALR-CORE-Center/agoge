# Shared WireGuard hub

The shared VM retains its WireGuard identity on its boot disk. The central
installer embeds the agent in Compute Engine startup metadata. A systemd
timer runs it about every eight seconds. The manual interface and managed
community connections use separate listeners.

## Managed community connections

Use the [application hub setup guide](../../../docs/operations/shared-server-manager.md)
to authorize physical labs and their cloud projects. For an existing hub,
apply the updated startup metadata and run the installer on the idle VM
before starting a community lab. Confirm that guest attributes are enabled.
Keep the existing boot disk, private key and operator hook.

Each physical router has a permanent registered UDP port between 52000 and
52999 on `wg.agoge-labs.com`. The physical router and cloud gateway initiate
connections to that port using the same hub public key. The physical router
uses tunnel address `10.254.254.2/32` and should allow `10.254.254.1/32`
and the cloud student subnets through the peer. Use
`PersistentKeepalive = 25` behind NAT. Route replies for student subnets to
the physical router or use source NAT at that router for its equipment LAN.
The student LAN, equipment LAN and `10.254.254.0/30` must be disjoint within
one pair. Different pairs can reuse all three networks.

The controller sets the VM’s `agoge-hub-links` instance attribute. Each
unexpired assignment gets a separate Linux network namespace with one
WireGuard interface and two authenticated peers. The encrypted socket stays
on the host. Decrypted traffic stays inside the namespace, with independent
routes, firewall rules and connection tracking. Students can initiate
traffic to the assigned equipment LAN. Equipment can return traffic for
established and related connections. Neither peer can access hub services.

The guest removes expired and released assignments on refresh and retires
old routes and connection state before reassigning a port. Renewals preserve
active sessions. Missing or invalid link metadata removes the managed
interfaces. The guest publishes the applied revision, hub public key,
refresh time and per-port handshake times in the `agoge-hub/status` guest
attribute. A handshake time of zero means the peer has yet to connect.
Use the hub dashboard to check both ends. To inspect the guest directly,
run the following commands on the VM.

```sh
sudo systemctl status agoge-wireguard-hub.timer
sudo journalctl -u agoge-wireguard-hub.service --since '15 minutes ago'
sudo ip netns list
# Substitute the namespace and port shown for the link.
sudo ip netns exec agoge-hub-52000-DIGEST wg show agwg52000 latest-handshakes
```

## Manual handshake checks on port 51820

These optional peers use the static interface for handshake checks.
Managed community connections are configured by the controller, so no
manual edits to `peers.json` are needed for them.

1. Get the public key from the gateway being enrolled. Keep its private key
   on that gateway. Choose a unique private IPv4 address for its tunnel.
2. On the shared hub, edit a temporary copy of the root-owned
   `/etc/agoge-wireguard-hub/peers.json`. Its complete contents specify
   the desired peer set. For example, replace the placeholder below with
   the actual public key.

   ```json
   [
     {
       "public_key": "<peer WireGuard public key>",
       "tunnel_ip": "10.250.0.10"
     }
   ]
   ```

3. Set the copy's owner to root and mode to `0600`, then rename it over
   `peers.json` on the same filesystem. To apply immediately and read the hub's
   public key, run:

   ```sh
   sudo systemctl start agoge-wireguard-hub.service
   sudo wg show wg-agoge-hub public-key
   ```

4. Configure the enrolled gateway with the hub's public key and public
   endpoint (normally `wg.agoge-labs.com:51820`). A site behind NAT can
   initiate the handshake and keep its mapping alive using
   `PersistentKeepalive = 25`. On the hub,
   `sudo wg show wg-agoge-hub latest-handshakes` reports each authenticated
   peer's latest handshake time.

Removing an entry revokes that peer at the next successful refresh. If the
peer file or key is invalid, the service takes the managed interface down.
Repair the configuration, then run the service again. The firewall drops
traffic arriving at the host or being forwarded through this manual interface.
The service configures each manual key with its own tunnel `/32`.

The hub identity is `/etc/agoge-wireguard-hub/private.key`. Retain the disk
and protect snapshots as private-key material. Restarting preserves the key.
Only its public counterpart belongs on the cloud and physical gateways.
Diagnostics are available through `journalctl -u agoge-wireguard-hub.service`.

## Optional first-start script

The setup operator can supply a local Bash script during initial provisioning.
The bundled installer runs it as root after the default hub is configured and
applies the peer configuration again. A marker on the retained disk records
success. A failed hook retries on the next startup, so its actions should
tolerate partial completion. GCE instance metadata contains the hook's text.
Supply secrets separately using an appropriately scoped mechanism.

## Optional isolated Linux verification

On a disposable Linux test VM, install Python 3.10 or later with pytest,
WireGuard kernel support and tools, nftables, iproute2, procps, iputils-ping
and util-linux. Run from the repository root with an interpreter that has
pytest installed. The default test suite skips this exercise.

```sh
sudo env AGOGE_TEST_ISOLATED_RELAY=1 /path/to/venv/bin/python -m pytest -q \
  build_files/server_config/shared_wireguard/tests/test_linux_relay.py
```

The test requires permission to create network and mount namespaces. Its
helper checks both namespaces before configuring any network interface and
uses a private temporary `/run`. It substitutes local data for GCE metadata,
generates temporary keys and runs real WireGuard and nftables commands.
Two labs use the same student address and identical equipment subnets.
The test requires four handshakes, verifies student traffic to each assigned
device, checks isolation and blocked unsolicited traffic, then releases one
pair while checking that the other stays connected. It removes both pairs
and the kernel discards the temporary mounts, interfaces and namespaces
when the helper exits, including on failure. No Google credentials or live
lab are needed. Keep the isolation checks in place if the VM restricts
namespace creation.
