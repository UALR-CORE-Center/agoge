# Shared WireGuard hub

Central setup embeds the installer and peer-management program in the shared
VM's GCE startup metadata. The Ubuntu guest installs WireGuard, generates the
hub identity on its retained disk, and listens on the configured UDP port.
Every 30 seconds a systemd timer synchronizes the active WireGuard peers with
the administrator's configuration. New hubs start with an empty peer list.

## Enroll a link during checkout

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
traffic arriving at the host or being forwarded through the hub interface.
The service configures each key with its own tunnel `/32`. Equipment routes,
cross-peer forwarding and lab reservations are separate work.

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
