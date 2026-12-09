#!/bin/bash
# Rendered by central setup and installed from instance metadata.
set -euo pipefail
umask 077
state_dir=/etc/agoge-wireguard-hub
bin_dir=/usr/local/lib/agoge-wireguard-hub
if ! command -v wg >/dev/null || ! command -v nft >/dev/null || ! command -v ip >/dev/null || ! command -v sysctl >/dev/null || ! command -v python3 >/dev/null; then
  apt-get -o Acquire::Retries=3 -o DPkg::Lock::Timeout=120 update
  DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 -o DPkg::Lock::Timeout=120 install -y --no-install-recommends wireguard-tools nftables iproute2 procps python3
fi
install -d -m 0700 "$state_dir"
exec 9>"$state_dir/install.lock"
flock -x 9
install -d -m 0755 "$bin_dir"
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
cat > "$stage/hub_agent.py" <<'AGOGE_WIREGUARD_HUB_AGENT'
@HUB_AGENT@
AGOGE_WIREGUARD_HUB_AGENT
install -m 0755 "$stage/hub_agent.py" "$bin_dir/hub_agent.py.new"
mv -f "$bin_dir/hub_agent.py.new" "$bin_dir/hub_agent.py"
printf '%s\n' '@LISTEN_PORT@' > "$state_dir/listen-port.new"
mv -f "$state_dir/listen-port.new" "$state_dir/listen-port"
if [ ! -e "$state_dir/peers.json" ]; then
  printf '[]\n' > "$state_dir/peers.json.new"
  mv -n "$state_dir/peers.json.new" "$state_dir/peers.json"
fi
cat > "$stage/agoge-wireguard-hub.service" <<'UNIT'
[Unit]
Description=Apply the shared Agoge hub WireGuard peers
After=network.target nftables.service

[Service]
Type=oneshot
UMask=0077
ExecStart=/usr/bin/python3 /usr/local/lib/agoge-wireguard-hub/hub_agent.py
UNIT
cat > "$stage/agoge-wireguard-hub.timer" <<'UNIT'
[Unit]
Description=Refresh shared Agoge hub peer configuration

[Timer]
OnBootSec=5s
OnUnitInactiveSec=8s
AccuracySec=1s

[Install]
WantedBy=timers.target
UNIT
install -m 0644 "$stage/agoge-wireguard-hub.service" "$stage/agoge-wireguard-hub.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now agoge-wireguard-hub.timer
systemctl start agoge-wireguard-hub.service

# The optional operator hook is public instance metadata. Never embed secrets.
operator_hook='@FIRST_START_HOOK@'
if [[ -n "$operator_hook" && ! -e "$state_dir/operator-first-start.done" ]]; then
  printf '%s' "$operator_hook" | base64 -d > "$stage/operator-first-start.sh"
  /bin/bash "$stage/operator-first-start.sh"
  systemctl start agoge-wireguard-hub.service
  touch "$state_dir/operator-first-start.done"
fi
