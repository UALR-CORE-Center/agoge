# Connected Lab architecture

A Connected Lab links Agoge to physical equipment, an external simulator, or an
environment that contains both. Instructors can enable a **Cloud Connection**,
a **Digital Twin (VR)**, or both for the same session.

| Lab configuration | Cloud Connection | Digital Twin (VR) | Resources used |
| --- | --- | --- | --- |
| Standard cloud lab | Off | Off | Cloud workstations and browser access |
| Connected cloud lab | On | Off | Cloud workstations, browser access, and a WireGuard gateway |
| Digital Twin Only | Off | On | A session in Agoge and the shared MQTT broker |
| Connected cloud lab with digital twin | On | On | Cloud workstations, browser access, a WireGuard gateway, and the shared MQTT broker |

## Standard cloud lab

Learners claim Workouts and access their cloud workstations. Each Workout
belongs to the instructor's Lab. A standard cloud lab uses the existing
[build and distribution workflow](../guides/instructor-guide.md#build-a-lab-from-the-catalog).

## Connected cloud lab

A Cloud Connection extends a cloud lab to its assigned external environment.
WireGuard carries traffic between the cloud gateway and the enrolled remote peer.
Learners access their own cloud workstations through the normal Agoge interface.

![Agoge assigns a private WireGuard tunnel to the lab. Learners reach the assigned equipment through their cloud workstation.](../assets/connected-lab-architecture/cloud-connection.png)

See the [managed WireGuard guide](wireguard-provisioning.md) for registration,
gateway provisioning, and readiness checks.

## Digital Twin Only

The instructor starts a digital twin session for the external environment. The
publisher on the equipment or simulator sends telemetry to a shared MQTT broker.
Multiple authorized VR headsets can subscribe to the same session and each receive
its telemetry. The Digital Twin Only session uses zero per-lab cloud VMs,
WireGuard gateways, and Guacamole proxies. The Agoge application and shared
broker serve all sessions.

![The instructor shares the session ID with students. The equipment publishes telemetry through the shared MQTT broker and authorized headsets receive it.](../assets/connected-lab-architecture/digital-twin-only.png)

Agoge displays the Digital Twin Only **Lab Connection ID** only on the
instructor page. The instructor shares that ID with students to enter in their
headset. A compatible headset client joins through the configured Agoge site
using an approved viewer account. The ID identifies the session. The publisher can send telemetry
for the session and the authorized headset has read-only access.

## Connected cloud lab with digital twin

With both capabilities enabled, the external environment uses a private
WireGuard connection to the cloud and publishes telemetry through MQTT. The
two capabilities share the same **Lab Connection ID**. Each keeps its own
authorization and connectivity state.

![One Lab Connection ID identifies a session with two paths. WireGuard connects the equipment to cloud workloads, and MQTT delivers telemetry to authorized headsets.](../assets/connected-lab-architecture/cloud-and-digital-twin.png)

For example, a Fischertechnik lab can stream equipment state to headsets during
a VR activity. A space lab can connect an on-premises flight controller and
NOS3 simulation environment to its cloud-hosted COSMOS ground station while
streaming telemetry to headsets for visualization. Each headset uses the
digital twin's read-only telemetry connection.

## IDs, topics, and broker setup

The visible Lab Connection ID is a five-digit number scoped to the Agoge site.
For hybrid labs it matches the WireGuard endpoint number. The configured site
provides the scope when a headset resolves that number. The WireGuard connection
reference of the form `project:unit` and the MQTT topic path are separate values
that Agoge can look up from the session.

Each MQTT topic begins with `agoge/twin/<GCP-project>/<session-id>`. Agoge
returns the broker address, the topic to use, and scoped credentials to
authorized clients. The publisher uses TLS and a publish-only credential.
Headsets use a subscribe-only credential. A new session receives its own topic
namespace even when the five-digit number is reused.

The deployment administrator configures the shared TLS broker once for the site.
The instructor can retrieve the publisher settings from the active session in
**Connected Labs** and give them to the lab operator. Students receive the ID
and use their own approved viewer account.

A standalone session ends at its scheduled expiration or when the instructor
ends it. A hybrid session can run through the expiration of its associated
cloud lab. Agoge's session cleanup revokes the MQTT credentials and releases
the session's reservation.

See [Configure the shared digital twin broker](digital-twin-broker.md) for the
Mosquitto, Cloud Run, and cleanup job settings.
