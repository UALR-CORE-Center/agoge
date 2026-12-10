#!/bin/bash
# Stage the host reporter for an existing Docker-managed Mosquitto broker.
set -euo pipefail

if [[ "$EUID" != 0 || "$#" != 3 || ! "$1" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$ \
      || ! "$2" =~ ^[1-9][0-9]{0,8}$ || ! "$3" =~ ^[1-9][0-9]{0,8}$ ]]; then
    echo "Run as root: install_docker_reporter.sh CONTAINER HOST_UID HOST_GID" >&2
    exit 1
fi

source_dir="$(cd -- "$(dirname -- "$0")" && pwd)"
plugin_dir=/usr/local/lib/agoge-mqtt-activity
dropin=/etc/systemd/system/agoge-mqtt-activity.service.d
container="$1"
broker_uid="$2"
broker_gid="$3"

install -d -m 0755 "$plugin_dir" "$dropin"
install -m 0644 "$source_dir/report_activity.py" "$plugin_dir/"
install -m 0644 "$source_dir/agoge-mqtt-activity.service" "$source_dir/agoge-mqtt-activity.timer" /etc/systemd/system/
printf 'd /run/agoge-mqtt-activity 0700 %s %s -\n' "$broker_uid" "$broker_gid" \
    > /etc/tmpfiles.d/agoge-mqtt-activity.conf
cat > "$dropin/docker.conf" <<EOF
[Unit]
After=docker.service

[Service]
User=root
Group=root
ExecStart=
ExecStart=/usr/bin/python3 $plugin_dir/report_activity.py --docker-container $container
EOF

systemd-tmpfiles --create /etc/tmpfiles.d/agoge-mqtt-activity.conf
systemctl daemon-reload
systemctl enable --now agoge-mqtt-activity.timer
echo "Reporter installed. Mount /run/agoge-mqtt-activity at the same path in the broker container."
