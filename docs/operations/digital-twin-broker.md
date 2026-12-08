# Configure the shared digital twin broker

Deploy one shared Mosquitto broker before enabling Digital Twin in Agoge. The
Agoge API creates the publisher and subscriber accounts for each session,
limits them to the session's topics, and removes the accounts when it cleans
up the session. Use a dedicated broker under the Agoge deployment team’s
control. The Dynamic Security management identity administers accounts for
every Agoge site on that broker. See the
[Connected Lab architecture](connected-lab-architecture.md).

An existing broker VM in the shared project can be registered in the [shared server manager](shared-server-manager.md) for maintenance checkout. Use the broker configuration below for MQTT listeners, TLS and session accounts.

## Configure Mosquitto

1. Provide a native MQTT listener over TLS, typically on port 8883 with a DNS
   name and certificate trusted by Cloud Run and the publisher. For
   browser-based headsets, optionally expose MQTT over secure WebSockets
   (`wss://`) on the same broker using the same authentication and topic
   permissions.
2. Enable the Mosquitto Dynamic Security plugin and initialize a writable,
   persistent configuration file with an administrative account for Agoge.
   Use Mosquitto 2.1 or newer for live publisher and headset counts in the
   instructor monitor.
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

## Configure Digital Twin in Project Settings

Open **Admin → Project Settings → Digital Twin → Edit** for the Agoge site.
Enter the broker URL, optional headset WebSocket URL, and broker management
username and password. Generate a random **Session credential key** of at
least 32 bytes once for the site, for example with `openssl rand -hex 32`.
Keep this key stable while sessions are open. Password and key fields show
whether a value is configured. Leave a field blank while editing to keep its
current value.

On the first save of a broker management password or session credential key,
Agoge creates `agoge-mqtt-credentials` in the site project if the API service
account has permission to create secrets. For a restricted service account,
have a Google Cloud administrator create the secret and grant the `agoge-api`
runtime service account Secret Accessor and Secret Version Adder on that
secret. Agoge saves the credentials in a secret version and stores its
version reference with the project's settings.
[Secret Manager access control](https://cloud.google.com/secret-manager/docs/access-control)

UI-configured broker hostnames must match the site's shared DNS suffix or a
hostname allowed by the deployment. Set `AGOGE_MQTT_ALLOWED_HOSTS` on the API
to a comma-separated list of approved broker hostnames outside that suffix.
End and clean up open Digital Twin sessions before changing the connection
settings or rotating credentials.

### Deployment-managed settings

Agoge supports deployment environment values for settings that have yet to be
saved for the site. The cleanup token is managed by the deployment.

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

## Monitor a session

In **Teachers → Connected Labs**, open **Monitor connections** on an active
session. The panel refreshes while it is open and the tab is visible. It shows
broker reachability, the publisher connection, the broker's subscriber count,
the most recent live telemetry observed during a check, and headset reports.
The short MQTT check samples new messages on the session's topic and stores
the time of the latest observation. Messages sent between checks may be missed.
A check records timestamps and connection status without saving telemetry
payloads. Earlier Mosquitto versions can still support telemetry sampling, with
broker-side connection counts marked unavailable.

### Headset reporting

To show its own activity in the monitor, the headset generates a random
32-character lowercase hexadecimal `device_id` once per installation and
includes it in the join request. The response adds `session_id` and `client_id`.
Use the returned `client_id` for MQTT. After a successful subscription, send
this HTTPS request with the approved viewer's current Firebase ID token.

```http
POST /digital-twins/<session_id>/receipt/
Authorization: Bearer <Firebase ID token>
Content-Type: application/json

{"device_id":"<same device_id used to join>","state":"connected"}
```

- Report `connected` after the broker acknowledges the subscription and as a
  heartbeat while the headset is idle.
- Report `received` when the client receives a new live telemetry message.
  Exclude retained snapshots and send the report in place of the next
  heartbeat. Batch reports at about one every 15 seconds during normal use.
- Report `disconnected` on graceful exit. The monitor marks missing reports as
  stale. The broker's aggregate connection count is independent of these reports.

### Verify with two viewers

Start a short Digital Twin Only session with an approved viewer and connect
the lab publisher. With the monitor open, run two headsets or two instances of
the test viewer from the repository root. Each run registers a distinct test
device and prompts for an approved viewer's Firebase ID token.
Use the site's API base URL, including its site path.

```sh
python -m tools.functional_tests.digital_twin_headset \
  --api-url https://<site-api-base-url> --connection-id <lab-connection-id>
```

Check that the publisher shows as connected, the headset count is two, and
live test telemetry updates the observation and both receipt times. Disconnect
one viewer and refresh to see the headset count drop. End the session and
verify the broker disconnects the remaining clients and rejects reconnect
attempts with the old credentials.
