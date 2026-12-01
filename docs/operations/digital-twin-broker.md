# Configure the shared digital twin broker

Deploy one shared Mosquitto broker before enabling Digital Twin in Agoge. The
Agoge API creates the publisher and subscriber accounts for each session,
limits them to the session's topics, and removes the accounts when it cleans
up the session. Use a dedicated broker under the Agoge deployment team’s
control. The Dynamic Security management identity administers accounts for
every Agoge site on that broker. See the
[Connected Lab architecture](connected-lab-architecture.md).

## Configure Mosquitto

1. Provide a native MQTT listener over TLS, typically on port 8883 with a DNS
   name and certificate trusted by Cloud Run and the publisher. For
   browser-based headsets, optionally expose MQTT over secure WebSockets
   (`wss://`) on the same broker using the same authentication and topic
   permissions.
2. Enable the Mosquitto Dynamic Security plugin and initialize a writable,
   persistent configuration file with an administrative account for Agoge.
   You can initialize it with
   `mosquitto_ctrl dynsec init /var/lib/mosquitto/agoge-dynsec.json agoge-admin`.
   Point `plugin_opt_config_file` at the initialized file and give Mosquitto
   write access. Configure `allow_anonymous false` and leave the anonymous group
   unset.
   With both listeners enabled, apply Dynamic Security to both. See the
   [Mosquitto Dynamic Security guide](https://mosquitto.org/documentation/dynamic-security/).
3. Set the default ACLs to deny before starting any sessions. Substitute
   your broker hostname, CA bundle, and administrative username. Enter the
   password when prompted. The administrative role needs access to the Dynamic
   Security control and response topics. See the [mosquitto_ctrl connection options](https://mosquitto.org/man/mosquitto_ctrl-1.html).

   ```sh
   for acl in publishClientSend publishClientReceive subscribe; do
     mosquitto_ctrl -h mqtt.example.edu -p 8883 --cafile /path/to/ca.pem -u agoge-admin \
       dynsec setDefaultACLAccess "$acl" deny || break
   done
   ```

Set `retain_available false` to disable retained messages on the dedicated
telemetry broker. If the broker requires retained snapshots, have MQTT v5
publishers set a short Message
Expiry Interval. See the [Mosquitto configuration reference](https://mosquitto.org/man/mosquitto-conf-5.html).

## Configure the Agoge API on Cloud Run

| Setting | Value |
| --- | --- |
| `AGOGE_MQTT_URL` | Native TLS broker URL, for example `mqtts://mqtt.agoge-labs.com:8883` |
| `AGOGE_MQTT_ADMIN_USERNAME` | Dynamic Security administrator username |
| `AGOGE_MQTT_ADMIN_PASSWORD` | Dynamic Security administrator password from Secret Manager |
| `AGOGE_MQTT_CREDENTIAL_KEY` | Stable key of at least 32 bytes from Secret Manager. Generate it once with `openssl rand -hex 32` |
| `AGOGE_MQTT_WSS_URL` | Optional secure WebSocket URL for subscribers |
| `AGOGE_MQTT_CLEANUP_TOKEN` | Random bearer token from Secret Manager for the cleanup job |

Grant the Cloud Run runtime identity access to the referenced secrets and pin
the environment variables to secret versions. Active publisher and subscriber
accounts depend on the credential key. Plan key rotation after ending the
active sessions. See [Cloud Run secret configuration](https://cloud.google.com/run/docs/configuring/services/secrets).

## Schedule cleanup

Create one Cloud Scheduler HTTP job per Agoge site. Schedule a `POST` to that
site's API base URL followed by `/digital-twins/cleanup/`, for example every
five minutes using `*/5 * * * *`. Set the custom HTTP header
`Authorization: Bearer <AGOGE_MQTT_CLEANUP_TOKEN value>`. Use the same token
value as the Cloud Run service and restrict access to the job configuration.
Verify that the job succeeds before starting sessions. The API stops issuing
credentials at expiration. The next successful cleanup run removes the
existing credentials from the broker and disconnects their clients. Monitor
failed cleanup runs to limit how long already-issued credentials remain usable.
See [Cloud Scheduler HTTP targets](https://cloud.google.com/scheduler/docs/creating).

## Connect a publisher and headsets

1. The instructor starts a session in **Teachers → Connected Labs** or adds
   one to a WireGuard cloud lab. Enter the students' Agoge sign-in emails
   under **Viewer emails**.
2. The lab operator retrieves the publisher settings on the instructor page.
   The equipment or simulator connects with TLS certificate validation and
   publishes to a topic under the supplied `topic_root`, for example
   `<topic_root>/state`.
3. The instructor shares the **Lab Connection ID** with students. A compatible
   headset client uses the student's Firebase ID token for the configured
   Agoge site and sends `POST /digital-twins/join/` with a JSON body such as
   `{"connection_id":"10042"}`.
4. The API returns `broker_url`, `topic_root`, `username`, `password`, and
   `expires_at` to the authorized viewer. Use the returned TLS endpoint and a
   unique MQTT client ID on each headset. Subscribe to `<topic_root>/#` with
   the returned receive-only credentials. Leave Mosquitto’s
   `use_username_as_clientid` setting disabled to preserve the unique headset IDs.

To verify the connections, start a short Digital Twin Only session with one
approved viewer. Publish a test telemetry frame, confirm that two headset
connections with distinct MQTT client IDs can receive it, then end the session
and check that the broker disconnects both headset clients and rejects
reconnect attempts with the old credentials.
