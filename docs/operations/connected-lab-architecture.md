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
WireGuard carries traffic from the cloud gateway to the physical router. A
shared connection routes through the WireGuard hub, while a direct connection
reaches the enrolled peer. Learners access their own cloud workstations through
the normal Agoge interface. Instructors can inspect the route and peer status in
the Lab details. [Instructor route checks](../guides/instructor-guide.md#check-the-wireguard-route)

[![Learners reach the lab from a cloud workstation through the cloud gateway and lab WireGuard peer.](../assets/connected-lab-architecture/cloud-connection.png)](../assets/connected-lab-architecture/cloud-connection.png)

[Mermaid source for the Cloud Connection diagram](../assets/connected-lab-architecture/cloud-connection.mmd)

See the [managed WireGuard guide](wireguard-provisioning.md) for registration,
gateway provisioning, and readiness checks.

## Digital Twin Only

The instructor starts a digital twin session for the external environment. The
publisher on the equipment or simulator sends telemetry to a shared MQTT broker.
Multiple authorized VR headsets can subscribe to the same session and each receive
its telemetry. The Digital Twin Only session uses zero per-lab cloud VMs,
WireGuard gateways, and Guacamole proxies. The Agoge application and shared
broker serve all sessions.

[![Agoge provisions MQTT access. The instructor shares the Lab Connection ID and authorized headsets subscribe to the lab publisher’s telemetry.](../assets/connected-lab-architecture/digital-twin-only.png)](../assets/connected-lab-architecture/digital-twin-only.png)

[Mermaid source for the Digital Twin Only diagram](../assets/connected-lab-architecture/digital-twin-only.mmd)

Agoge displays the Digital Twin Only **Lab Connection ID** only on the
instructor page. The instructor shares that ID with students to enter in their
headset. A compatible headset client joins through the configured Agoge site
using an approved viewer account. The publisher can send telemetry for the
session and authorized headsets can subscribe to it.

## Connected cloud lab with digital twin

With both capabilities enabled, the external environment uses a private
WireGuard connection to the cloud and publishes telemetry through MQTT. The
two capabilities share the same **Lab Connection ID**. Each keeps its own
authorization and connectivity state.

[![The lab uses a private WireGuard path to cloud workloads and an MQTT path through the broker to authorized headsets.](../assets/connected-lab-architecture/cloud-and-digital-twin.png)](../assets/connected-lab-architecture/cloud-and-digital-twin.png)

[Mermaid source for the combined lab diagram](../assets/connected-lab-architecture/cloud-and-digital-twin.mmd)

### fischertechnik lab

The two diagrams below summarize the current and proposed site wiring from the
student lab diagrams. The device models, subnets, and VLANs describe this lab.

#### Documented current state

The PLC, SIMATIC HMI, and TXT 4.0 share an isolated factory LAN. The Raspberry
Pi gateway connects to the campus-side NETGEAR switch through its single
Ethernet port. The gateway can establish a WireGuard tunnel while the factory
LAN remains isolated, leaving its PLC and telemetry unreachable from the Pi.

[![The factory LAN contains the PLC, HMI, and TXT 4.0. The Raspberry Pi is on the separate campus-connected LAN with a tunnel to Agoge.](../assets/connected-lab-architecture/fischertechnik-current.png)](../assets/connected-lab-architecture/fischertechnik-current.png)

[Mermaid source for the fischertechnik current state diagram](../assets/connected-lab-architecture/fischertechnik-current.mmd)

#### Proposed site network

The RUTM10 takes the campus uplink and terminates WireGuard at the site firewall.
The TSW212 switch connects the PLC, HMI, and Pi on the OT VLAN. The TXT 4.0
joins that VLAN over Wi-Fi. The IT workstation sits on its own VLAN. The Pi can
reach the PLC over OPC UA and the TXT 4.0 over local MQTT. For the Agoge twin,
the Pi or a lab gateway can forward selected state to the shared Agoge broker
over TLS. The optional fischertechnik Cloud bridge has its own destination.

[![The RUTM10 separates the target OT and IT VLANs, connects to the campus uplink, and runs the WireGuard tunnel to Agoge.](../assets/connected-lab-architecture/fischertechnik-proposed.png)](../assets/connected-lab-architecture/fischertechnik-proposed.png)

[Mermaid source for the fischertechnik proposed network diagram](../assets/connected-lab-architecture/fischertechnik-proposed.mmd)

### Proposed space lab

The flight controller and NOS3 simulation run on premises. WireGuard carries
traffic between the site and a cloud-hosted COSMOS ground station. A local
publisher sends selected telemetry to the shared Agoge broker for headset
visualization.

[![The on-premises flight controller and NOS3 connect to cloud COSMOS through WireGuard and publish telemetry to VR headsets through MQTT.](../assets/connected-lab-architecture/space-lab-proposed.png)](../assets/connected-lab-architecture/space-lab-proposed.png)

[Mermaid source for the proposed space lab diagram](../assets/connected-lab-architecture/space-lab-proposed.mmd)

## Connection monitoring

The instructor can check the broker's current publisher and headset counts in
**Connected Labs**. When Agoge sees fresh traffic on the session topic, the
monitor reports the most recent observation. Compatible headset clients can
also report when they received live telemetry, giving the instructor a
per-device receipt time. The monitor retains connection metadata and timestamps
only.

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
