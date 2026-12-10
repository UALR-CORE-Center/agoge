# Configure the shared digital twin broker

Deploy one shared Mosquitto broker before enabling Digital Twin in Agoge. The
broker administrator assigns each physical lab a persistent publish-only
account. The Agoge API creates temporary subscriber and monitoring accounts
for a viewer session, limits them to the lab's topic, and removes them when
it cleans up the session. Use a dedicated broker under the Agoge deployment
team’s control. The Dynamic Security management identity administers accounts
for every Agoge site on that broker. See the
[Connected Lab architecture](connected-lab-architecture.md).

The Agoge Hub can manage the broker VM in the shared project. The private hub
controller starts it when an enrolled site starts a digital twin session. An
instructor can also check broker status and choose **Start MQTT broker** from
**Teachers → Connected Labs**, even before a session exists. A raw MQTT
connection to a stopped broker cannot power it on. Physical publishers should
retry the connection after Agoge starts the broker.

## Register the broker with the hub

1. Install the [MQTT delivery observer](../../build_files/server_config/shared_mqtt/README.md)
   on the shared VM and verify its `agoge-mqtt/status` guest report.
2. Save a JSON object that maps each authorized child project ID to its Cloud
   Run API service account email. Deploy the hub with `--mqtt-instance`,
   `--mqtt-zone`, and `--mqtt-tenants FILE`. The arguments bind the controller to
   the VM's numeric Compute ID and authorize only the listed API identities.
3. In each enrolled site's `agoge-v1` Firestore database, set the `controller_url`
   field on `admin-info/mqtt-hub` to the private Cloud Run controller URL printed
   by setup. Deploy the updated site API and frontend. Use the same broker URLs
   and credentials from the site's Digital Twin settings.

The scheduler stops the VM after 30 minutes without an Agoge telemetry delivery
to a subscriber. MQTT keepalives, publisher connections, and instructor
monitoring do not reset the timer. The scheduler checks every five minutes
and leaves the VM running when it lacks a fresh report. A maintenance checkout
suspends automated power changes.

## Configure Mosquitto

1. Provide a native MQTT listener over TLS, typically on port 8883 with a DNS
   name and certificate trusted by Cloud Run and the publisher. For
   browser-based headsets, expose MQTT over secure WebSockets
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
telemetry broker. Physical publishers reuse the same topics across sessions,
so publish live updates with retain disabled. If the broker requires retained
snapshots, use MQTT v5 with a short Message Expiry Interval. See the
[Mosquitto configuration reference](https://mosquitto.org/man/mosquitto-conf-5.html).

## Configure Digital Twin in Project Settings

Open **Admin → Project Settings → Digital Twin → Edit** for the Agoge site.
Enter the shared broker URL and broker management username and password. Use
the same broker that the site's physical lab publishers connect to. Set the
headset WebSocket URL to the broker's `wss://` listener for students using
the browser join page. Generate a random **Session credential key** of at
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
| `AGOGE_MQTT_WSS_URL` | Secure WebSocket URL for subscribers, required for the headset browser join page |
| `AGOGE_MQTT_CLEANUP_TOKEN` | Random bearer token from Secret Manager for the cleanup job |

Grant the Cloud Run runtime identity access to the referenced secrets and pin
the environment variables to secret versions. The generated session accounts
depend on the credential key. Plan key rotation after ending active sessions.
See [Cloud Run secret configuration](https://cloud.google.com/run/docs/configuring/services/secrets).

## Schedule cleanup

Create one Cloud Scheduler HTTP job per Agoge site. Schedule a `POST` to that
site's API base URL followed by `/digital-twins/cleanup/`, for example every
five minutes using `*/5 * * * *`. Set the custom HTTP header
`Authorization: Bearer <AGOGE_MQTT_CLEANUP_TOKEN value>`. Use the same token
value as the Cloud Run service and restrict access to the job configuration.
Verify that the job succeeds before starting sessions. The API stops issuing
credentials at expiration. The next successful cleanup run removes the
expired session accounts from the broker and disconnects their clients. A physical
lab's publisher keeps its account and can continue publishing. Monitor failed
cleanup runs to limit how long already-issued session credentials remain usable.
See [Cloud Scheduler HTTP targets](https://cloud.google.com/scheduler/docs/creating).

## Configure a physical lab publisher

1. In the Agoge Hub, register or edit the **Physical lab**. Assign its fixed
   **MQTT topic ID** and grant access to the intended sites. Verify the number
   before saving. It stays assigned to that physical lab. See
   [Register or edit a physical lab](shared-server-manager.md#register-or-edit-a-physical-lab).
2. On the shared broker, create a separate Dynamic Security client for the
   lab with the username `agoge-physical-<topic-id>-publisher`. Set a strong
   random password unique to that lab. Give the client a role that allows only
   `publishClientSend` on `agoge/twin/physical/<topic-id>/#`.
3. Install the broker's native TLS endpoint, trusted CA, publisher username
   and password, and fixed topic root on the equipment or simulator. Keep the
   publisher password in its protected local configuration. Publish with TLS
   certificate validation to a topic such as `agoge/twin/physical/90042/state`.
   The hub stores the topic ID and site access. The lab operator uses the same
   publisher configuration across sessions.

For a new lab with topic ID `90042`, these commands create the client and
role. Substitute the broker hostname, CA bundle and administrator username.
Enter the new account's password and the broker administrator password as
prompted.

```sh
mqtt_admin() {
  mosquitto_ctrl -h mqtt.example.edu -p 8883 --cafile /path/to/ca.pem -u agoge-admin dynsec "$@"
}

mqtt_admin createClient agoge-physical-90042-publisher &&
  mqtt_admin createRole agoge-physical-90042-publisher &&
  mqtt_admin addRoleACL agoge-physical-90042-publisher publishClientSend 'agoge/twin/physical/90042/#' allow 5 &&
  mqtt_admin addClientRole agoge-physical-90042-publisher agoge-physical-90042-publisher 5
```

Rotate a lab password through the broker's `setClientPassword` command and
update the publisher's local configuration. To retire a publisher, disable its
broker account and its availability in the hub. The lab's assigned ID stays
reserved in the hub. See the [Mosquitto Dynamic Security guide](https://mosquitto.org/documentation/dynamic-security/).

## Connect headsets to a physical lab

1. The instructor starts a session in **Teachers → Connected Labs** or adds
   one to a WireGuard cloud lab. In either case, select the registered
   **Physical lab**. The join code is its MQTT topic ID.
2. The instructor shares the site's headset join link and five-digit **Lab
   Connection ID**. For UALR, students open
   `https://app.agoge-labs.com/ualr/digital-twins/join/` in their headset
   browser and enter the code. Anyone with the site's active code can join
   as a viewer without an account.
3. A native viewer can make the same join request to the **site API**.
   For UALR this is `POST https://api.agoge-labs.com/ualr/digital-twins/join/`
   with JSON `{"connection_id":"90042"}` and no Authorization header.
   The response's `data` object contains `broker_url`, `topic_root`,
   `username`, `password`, and `expires_at`. Use the returned TLS endpoint and a
   unique MQTT client ID on each headset. Subscribe to `<topic_root>/#` with
   the returned receive-only credentials. Leave Mosquitto’s
   `use_username_as_clientid` setting disabled to preserve the unique headset IDs.

Existing sessions created without a physical lab still use their session-specific
settings under **Configure publisher** until the instructor ends them or they expire.

If a client receives HTTP 429 after repeated incorrect codes, pause for the
indicated retry interval and confirm the current site and code with the
instructor.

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
includes it in the join request. The response adds `session_id`, `client_id`,
and `receipt_token`. Use the returned `client_id` for MQTT. After a successful
subscription, report activity to the site API with the receipt token for this
headset and session.

```http
POST /digital-twins/<session_id>/receipt/
Authorization: Bearer <receipt_token returned by join>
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

Verify the physical lab publisher is connected and sending updates. Start a
short Digital Twin Only session for that lab. With the monitor open, enter
the same ID on two headsets, or run two instances of the test viewer from the
repository root. Each run registers a distinct test device. Use the site's
API base URL, including its site path.

```sh
python -m tools.functional_tests.digital_twin_headset \
  --api-url https://<site-api-base-url> --connection-id <lab-connection-id>
```

Check that the publisher shows as connected, the headset count is two, and
live test telemetry updates the observation and both receipt times. Disconnect
one viewer and refresh to see the headset count drop. End the session and
verify the broker disconnects the remaining viewer and rejects reconnect
attempts with the old credentials. Start a new session for the same lab and join
again with the same ID. Verify telemetry from the existing publisher.
