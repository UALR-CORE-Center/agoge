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

The hub administrator associates a fixed MQTT topic ID with a physical lab and
grants access to child sites. The equipment or simulator publishes telemetry to
the shared MQTT broker with its installed broker settings. The instructor selects
the lab when starting a viewer session. Multiple VR headsets can join through the
site using the physical lab's topic ID. The Agoge application and shared broker
serve Digital Twin Only sessions without per-lab cloud VMs or proxies.

[![The physical lab publishes to a fixed topic. The instructor selects the lab and shares its ID and site link for headsets to join.](../assets/connected-lab-architecture/digital-twin-only.png)](../assets/connected-lab-architecture/digital-twin-only.png)

[Mermaid source for the Digital Twin Only diagram](../assets/connected-lab-architecture/digital-twin-only.mmd)

The instructor page displays the topic ID as the **Lab Connection ID**.
Students open the site's `/digital-twins/join/` link in their headset browsers
and enter the ID. While the session is active, the API exchanges the ID for
temporary MQTT credentials scoped to receiving the lab's telemetry.

## Connected cloud lab with digital twin

With both capabilities enabled, the external environment uses a private
WireGuard connection to the cloud and publishes telemetry through MQTT. The
MQTT topic number that headsets enter belongs to the physical lab. The
WireGuard gateway uses its own number, authorization and connectivity state.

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

A hub-registered MQTT topic ID is unique across the hub and stays fixed for
the physical lab. The topic root is `agoge/twin/physical/<topic-id>`. The
publisher uses the TLS listener and a permanent publish-only broker account.
The lab operator installs these settings once. The same publisher and topic
serve subsequent viewer sessions.

A site can have one active viewer session at a time for a given physical lab. Each
authorized site can open its own session and issue subscribe-only credentials
for the same feed. Students use their site's join link and the five-digit
number without signing in. Publish only telemetry intended for attendees.

An instructor can end a session early. A cloud-linked session can run through
the expiration of its associated cloud lab. Ending or cleaning up a session
revokes its viewer and monitoring credentials. The publisher can continue
to send live telemetry between sessions.

Existing sessions that were created without a physical lab registration keep
their own code, publisher credential and `agoge/twin/<GCP-project>/<session-id>`
topic root through the end of the session.

See [Configure the shared digital twin broker](digital-twin-broker.md) for the
Mosquitto, Cloud Run, and cleanup job settings.
