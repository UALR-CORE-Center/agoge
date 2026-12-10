#!/bin/bash
# Build the observer using the existing Alpine broker image's ABI.
set -euo pipefail

if [[ "$EUID" != 0 || "$#" != 2 || ! "$1" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$ ]]; then
    echo "Run as root: build_docker_plugin.sh CONTAINER MATCHING_MOSQUITTO_HEADER_DIRECTORY" >&2
    exit 1
fi
source_dir="$(cd -- "$(dirname -- "$0")" && pwd)"
headers="$(cd -- "$2" && pwd)"
[[ -f "$headers/mosquitto.h" && -f "$headers/mosquitto/broker.h" ]] || {
    echo "Supply the include directory from the running broker's Mosquitto 2.1+ source release." >&2
    exit 1
}
image="$(docker inspect --type container --format '{{.Image}}' "$1")"
stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT
docker run --rm --user 0:0 --entrypoint /bin/sh \
    --mount "type=bind,source=$headers,target=/observer-headers,readonly" \
    --mount "type=bind,source=$source_dir,target=/observer-source,readonly" \
    --mount "type=bind,source=$stage,target=/observer-build" \
    "$image" -ec '
        apk add --no-cache build-base cjson-dev
        cc -std=c11 -O2 -Wall -Wextra -Werror -shared -fPIC -I /observer-headers \
            /observer-source/delivery_activity.c -o /observer-build/delivery_activity.so
    '
plugin_dir=/usr/local/lib/agoge-mqtt-activity
install -d -m 0755 "$plugin_dir"
install -m 0644 "$stage/delivery_activity.so" "$plugin_dir/delivery_activity.so.new"
mv -f -- "$plugin_dir/delivery_activity.so.new" "$plugin_dir/delivery_activity.so"
echo "Observer built. Bind-mount $plugin_dir/delivery_activity.so read-only into the broker."
