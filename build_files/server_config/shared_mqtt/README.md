# Shared MQTT broker activity

The observer measures outgoing Agoge telemetry to application subscribers on a dedicated Mosquitto broker. It counts ordinary session and physical lab PUBLISH messages that Mosquitto is preparing to forward to a connected subscriber. It excludes retained messages, control and system topics, publisher connections, and the instructor monitor's separate observer account. A delivery to each subscriber counts separately. MQTT QoS 0 has no receipt acknowledgement from the subscriber. The count provides broker-side activity evidence.

The observer does not log or upload MQTT topics, usernames, passwords, payloads, or endpoints. A separate systemd timer publishes the delivery count and broker health under `agoge-mqtt/status` in GCE guest attributes. The report identifies both the Linux boot and the broker process that owns the counter. Missing or stale measurements produce an unavailable status without a count.

## Install on an existing broker VM

1. Confirm the VM runs Mosquitto 2.1 or newer in the 2.x series as `mosquitto.service`. The installer needs a C compiler, the matching Mosquitto development headers, Python 3, and the standard `mosquitto` user and group. It expects `include_dir /etc/mosquitto/conf.d` in the broker configuration. [Mosquitto 2.1 release notes](https://mosquitto.org/blog/2026/01/version-2-1-0-released/)
2. Enable `enable-guest-attributes=TRUE` in the broker VM's GCE instance metadata. The reporter writes through the local metadata service and does not need a cloud service account or MQTT credentials. [GCE guest attributes](https://cloud.google.com/compute/docs/metadata/manage-guest-attributes)
3. Copy this directory to the VM and run `sudo bash install.sh`. The installer adds the observer as a global plugin and configures the reporter timer. It validates the resulting broker configuration and preserves the existing TLS listeners and Dynamic Security state.
4. Restart `mosquitto.service` during the cutover window. Verify the existing TLS clients can connect and the MQTT guest status reports `broker_ready` with a delivery count. Check `systemctl status agoge-mqtt-activity.timer` and `journalctl -u agoge-mqtt-activity.service` if the report is missing.
5. Verify that a real viewer receiving new lab telemetry advances the count. Leave only the instructor observer or an idle client connected and verify the count stays unchanged.

On Ubuntu 24.04, the upstream `ppa:mosquitto-dev/mosquitto-ppa` offers Mosquitto 2.1. Check the installed broker binary and the available package versions before upgrading a migrated VM. For a package-managed broker, use the same 2.1 release for `mosquitto`, `mosquitto-dev` and `libmosquitto-dev`. Install `build-essential` and `libcjson-dev` for the observer build. [Mosquitto Ubuntu packages](https://mosquitto.org/download/)

Mosquitto 2.0 does not expose the outgoing PUBLISH extension point. Keep the broker outside managed idle shutdown until it is upgraded and the new observer report is available. The installer leaves older broker configurations intact.

## Install with an existing Alpine broker container

1. Obtain the Mosquitto source release matching the installed broker. Verify the container's Mosquitto version and the mapped host UID and GID of the Mosquitto user. The examples below use the container name `cci-broker` and UID and GID `1883`. [Mosquitto source releases](https://mosquitto.org/download/)
2. Build the observer using a temporary container from the exact running broker image. Then install the reporter as a systemd timer on the VM.

   ```sh
   sudo bash build_docker_plugin.sh cci-broker /path/to/mosquitto-source/include
   sudo bash install_docker_reporter.sh cci-broker 1883 1883
   ```

3. Add the following bind mounts to the broker service. Keep the existing certificates, broker configuration and data volumes mounted.

   ```yaml
   volumes:
     - /usr/local/lib/agoge-mqtt-activity/delivery_activity.so:/mosquitto/observer/delivery_activity.so:ro
     - /run/agoge-mqtt-activity:/run/agoge-mqtt-activity
   ```

4. Include `global_plugin /mosquitto/observer/delivery_activity.so` in the broker configuration. Validate the updated configuration with `mosquitto --test-config` and recreate the broker container during the cutover window.
5. Enable GCE guest attributes and verify the report and delivery counter as above. The host reporter checks the running broker process through the local Docker socket and publishes only the activity report.
