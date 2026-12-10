#!/bin/bash
# Install the delivery observer alongside an existing systemd Mosquitto broker.
set -euo pipefail

[[ "$EUID" == 0 ]] || { echo "Run the MQTT observer installer as root." >&2; exit 1; }
[[ "$#" == 0 ]] || { echo "Usage: install.sh" >&2; exit 1; }
source_dir="$(cd -- "$(dirname -- "$0")" && pwd)"
broker_config=/etc/mosquitto/mosquitto.conf
plugin_dir=/usr/local/lib/agoge-mqtt-activity
plugin_config=/etc/mosquitto/conf.d/zz-agoge-mqtt-activity.conf
plugin="$plugin_dir/delivery_activity.so"

for binary in cc mosquitto python3 systemctl systemd-tmpfiles; do
    command -v "$binary" >/dev/null || { echo "Install $binary before installing the MQTT observer." >&2; exit 1; }
done
id -u mosquitto >/dev/null
systemctl cat mosquitto.service >/dev/null
version_output="$(mosquitto -h 2>&1 || true)"
if [[ "$version_output" =~ mosquitto[[:space:]]version[[:space:]]2\.([0-9]+)\. ]] \
    && (( 10#${BASH_REMATCH[1]} >= 1 )); then
    :
else
    echo "The Agoge delivery observer requires Mosquitto 2.1 or newer within the 2.x series." >&2
    exit 1
fi
if ! awk '$1 == "include_dir" && $2 == "/etc/mosquitto/conf.d" { found=1 } END { exit !found }' "$broker_config"; then
    echo "The broker must include /etc/mosquitto/conf.d in its main configuration." >&2
    exit 1
fi

stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT
cc -std=c11 -O2 -Wall -Wextra -Werror -shared -fPIC "$source_dir/delivery_activity.c" -o "$stage/delivery_activity.so"

printf 'global_plugin %s\n' "$plugin" > "$stage/activity.conf"
install -d -m 0755 "$plugin_dir"
if [[ -f "$plugin" ]]; then cp -- "$plugin" "$stage/previous.so"; fi
if [[ -f "$plugin_config" ]]; then cp -- "$plugin_config" "$stage/previous.conf"; fi
install -m 0644 "$stage/delivery_activity.so" "$plugin.new"
mv -f -- "$plugin.new" "$plugin"
install -m 0644 "$stage/activity.conf" "$plugin_config"
if ! mosquitto -c "$broker_config" --test-config >/dev/null 2>&1; then
    if [[ -f "$stage/previous.so" ]]; then
        install -m 0644 "$stage/previous.so" "$plugin.new"
        mv -f -- "$plugin.new" "$plugin"
    else
        rm -f -- "$plugin"
    fi
    if [[ -f "$stage/previous.conf" ]]; then
        install -m 0644 "$stage/previous.conf" "$plugin_config"
    else
        rm -f -- "$plugin_config"
    fi
    echo "The broker rejected the observer configuration. Its previous configuration was restored." >&2
    exit 1
fi

install -m 0644 "$source_dir/report_activity.py" "$plugin_dir/"
install -m 0644 "$source_dir/agoge-mqtt-activity.service" "$source_dir/agoge-mqtt-activity.timer" /etc/systemd/system/
install -m 0644 "$source_dir/agoge-mqtt-activity-tmpfiles.conf" /etc/tmpfiles.d/agoge-mqtt-activity.conf
systemd-tmpfiles --create /etc/tmpfiles.d/agoge-mqtt-activity.conf
systemctl daemon-reload
systemctl enable --now agoge-mqtt-activity.timer
echo "Observer installed. Restart mosquitto.service during the broker cutover to enable it."
