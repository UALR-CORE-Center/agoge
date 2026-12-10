# Managed WireGuard remote labs

A WireGuard Community Lab gives students access to an assigned physical
network from their Agoge Workouts. Each community has one cloud gateway and one
shared Guacamole proxy. Students open their own workstation in the browser.

A **Shared hub** connection goes from the cloud gateway through the hub to the
physical router. A **Direct** connection goes from the cloud gateway to a
registered remote peer. For shared connections, the hub administrator registers
the physical lab and grants the child site access. For direct connections, the
site administrator enrolls the peer and authorizes individual instructors.
[Connected Lab architecture](connected-lab-architecture.md) ·
[Instructor workflow](../guides/instructor-guide.md#build-a-wireguard-remote-lab)

## Prepare the tenant deployment

Deploy the API, Cloud Function and frontend from the same release.
**Application Installation and Updates → Update Main Application and Cloud
Functions** runs the WireGuard API and DNS preflight before deployment. For a
shared connection, also connect the tenant to the private hub controller and
grant it access to a physical lab.
[Shared hub setup](shared-server-manager.md#manage-physical-labs-from-the-hub)

The tenant needs `parent_project`, `parent_dnszone`, `parent_dns_suffix`,
`project_path`, `wireguard_dns_suffix` and `wireguard_port`. The setup account
needs API enablement and DNS-zone IAM access. The preflight enables Compute,
DNS, Secret Manager and IAM services and checks the public DNS zone and DNS
permissions for the runtime identity.

The cloud gateway boots `ubuntu-os-cloud/ubuntu-2404-lts-amd64`. Compute
metadata contains the startup script, which uses the Ubuntu repositories to
install packages and Secret Manager to read connection configuration. Verify
both services are reachable from the gateway subnet. Prepare the tenant's
TLS-enabled Guacamole image
`projects/<project>/global/images/image-guac-<project>` under **Server Images &
Build Specs → Refresh/Create guacamole image and certificate**.

The tenant runtime needs Compute, Firestore and DNS permissions, plus access to
create, read, delete and set IAM policies on its secrets and service accounts.
Restricted installations can use `roles/secretmanager.admin` and
`roles/iam.serviceAccountAdmin` for those management operations. The runtime
also needs permission to act as each dedicated VM service account.

| Resource | Identity and scope |
| --- | --- |
| Gateway | `agoge-wg-<unit ID>@<project>.iam.gserviceaccount.com` reads its WireGuard secret |
| Shared Guacamole proxy | `agoge-guac-<unit ID>@<project>.iam.gserviceaccount.com` reads its Guacamole signing key |
| Student workstation | No attached service account |

Keep private keys, Guacamole signing keys and health callback tokens in Secret
Manager. Retries reuse the dedicated identities. Successful deletion removes both
shared VMs and their secrets and accounts, revokes the lease and releases the
remote peer.

Optional direct gateway health reporting is configured in the tenant environment
with `wireguard_health_reporting_enabled: true`. It uses
`https://api.<parent_dns_suffix>/<project_path>` by default. Set
`wireguard_api_url` to the HTTPS API base URL including the tenant prefix if
the API uses another origin. Agoge considers direct reports older than 120
seconds stale. Shared hub handshake observations come from the hub controller
for the current gateway session.

## Register a remote lab and enroll its peer

For a **Shared hub** lab, use **Physical labs** in the Agoge Hub. Set its access
for the appropriate child sites and give the lab operator the assigned hub port
and hub public key. The registration uses the physical router's WireGuard public
key and RFC1918 equipment subnet. The router operator configures the WireGuard
peer locally and retains its private key. The site's WireGuard lab picker lists
the shared registrations authorized for that site.
[Agoge Hub](https://hub.agoge-labs.com/) ·
[Hub registration and router setup](shared-server-manager.md#manage-physical-labs-from-the-hub)

For a **Direct** peer, the site administrator enrolls it:

1. Run the bundled installer on the physical gateway. It prints the public key
   and retains the private key locally. [Raspberry Pi peer guide](../../build_files/server_config/wireguard_pi/README.md)
2. Open **Admins → Build Manager → Remote Labs → Add a remote lab**. Enter the
   remote peer ID, device identity, private LAN CIDR, public key and authorized
   instructor emails.
3. Choose **Register remote peer**. Copy the one-time enrollment token to the
   root-only file on the physical gateway, configure the tenant API URL, peer
   ID and LAN interface, and start its polling service.

The equipment subnet is the private network behind the physical router, such as
`192.168.50.0/24`. Keep it separate from the student and WireGuard tunnel
networks. Agoge chooses a disjoint student subnet. Ensure equipment replies use
the physical router, either through a return route or scoped source NAT. The
enrollment creates the Agoge route and leaves physical LAN addressing to the lab
operator.

### Edit registrations and saved Lab settings

Use **Physical labs** in the hub to edit a shared registration. Use **Admins →
Build Manager → Remote Labs** in the child site to edit a direct registration.
Stop an active assignment before changing its connection settings.

An instructor can select another available peer under **Edit remote lab
settings** in a stopped Lab. A direct connection allows a Lab-specific subnet
override. A shared connection uses its registered subnet. The next Workout
start applies the saved gateway configuration and keeps the Lab's connection
ID. [Instructor steps](../guides/instructor-guide.md#change-the-remote-lab-for-an-existing-lab)

### Move an existing direct connection to the hub

Coordinate with the physical lab operator and hub administrator before changing
a working connection.

1. Stop the existing Lab and its Workouts. Release the old peer assignment by
   selecting a different available peer for the stopped Lab or retiring the Lab.
2. Ask the hub administrator to register and authorize the router in **Physical
   labs**. A site-local direct record for the same router takes precedence in its
   site. Coordinate retirement of that record before selecting the shared
   registration there.
3. Configure the router for the assigned relay port, and select the shared
   physical lab for the stopped Lab or for a new build.
4. Start a test Workout, check both handshakes, and verify equipment access.
   [Shared router configuration](shared-server-manager.md#configure-the-physical-router) ·
   [Instructor route checks](../guides/instructor-guide.md#check-the-wireguard-route)

For an existing hub connection provisioned from a static site list, retain its
tenant record and Pi polling configuration until the operator has confirmed the
replacement works. The legacy tenant setting uses the exact assigned port and
hub public key. The hub catalog uses a separately configured physical router.
[Existing static assignments](shared-server-manager.md#maintain-existing-static-registrations)

## Upload a starter template with setup.py

Upload a template when instructors need to reuse a community definition with
a student image already selected. The built-in **WireGuard Remote Lab** option
also lets instructors select the image during a build.

1. Run `python setup.py` and select the target child site.
2. Open **Server Images & Build Specs → Upload WireGuard Community Lab Template**.
3. Select a checked-in Linux or Windows student image. The actual Compute image
   must be **READY** and **AMD64**, and the Agoge record must offer a displayed
   SSH, RDP or VNC connection with a username and password.
4. Enter the instructor's Agoge sign-in email and a catalog ID, or accept
   `wireguard-factory-lab`.
5. Refresh **Teachers → Lab Catalog** in the selected site. Existing
   **WireGuard Factory Lab** rows remain usable.

Setup writes to the selected child's catalog. The gateway and peer assignment
are created when an instructor builds a Lab. Repeating an identical upload
leaves the record unchanged. Choose another catalog ID if a different template
already occupies the requested ID.

### If a shared Windows image is not listed

Check the image's Agoge record under **Teachers → Manage Servers**. Setup
reports the fields that failed eligibility, such as missing name, checkout
status, disabled display access or missing connection credentials. The source
record and the deployed runtime both need access to the published Compute image.

Keep the image's source reference when sharing its catalog record. A catalog
record can point to a Compute image that stays in the source project. Select an
image that supports the saved display protocol and credentials.

### If the selected GCP image returns NotFound

Agoge checks the recorded Compute image source first. If that image is missing,
it retries the same image name in the configured shared project. On a successful
lookup, it records the resolved Compute image URL and uses that image to boot
student VMs.

If both lookups fail, choose **Choose an existing GCP image for this catalog
upload instead?**. Enter the source project and select a published READY AMD64
image, or paste its full Compute image path. This selection applies to the
template upload and keeps the existing Agoge image record intact. To repair a
record used by other labs, update its source reference while preserving the
display settings. The API and workstation runtime also need access to that image.

## Build from the uploaded template

Open **Teachers → Lab Catalog**, choose **Build** on the template's row and
select an authorized **Physical lab (Remote peer)**. Set an expiration and
capacity and choose **Build Lab**. Open the Lab details to check the route.
[Instructor build and verification steps](../guides/instructor-guide.md#use-the-uploaded-wireguard-template)

## Build directly without uploading a template

Open **Teachers → Lab Catalog → Build lab → WireGuard Remote Lab**. Select the
physical lab and a compatible student image, configure capacity and expiration,
and choose **Build Lab**.
[Instructor build and verification steps](../guides/instructor-guide.md#build-directly-without-a-catalog-upload)

## Endpoint and student behavior

The stable **Connection ID** is `<GCP project ID>:<unit ID>`. The five-digit
gateway number and endpoint hostname also appear on the Lab details page. Agoge
keeps the number and identity across stop and start and refreshes DNS when the
gateway's public address changes. For a shared connection, the device connects
to the port assigned on `wg.agoge-labs.com`. The gateway's own DNS record
remains distinct from that shared endpoint.

Each Workout uses its own student workstation. The community owns one shared
Guacamole VM and gives each student access to their own display connection.
The first active Workout starts the shared gateway and proxy. The last active
Workout to stop shuts them down. A shared connection also obtains an exclusive
session on the hub and releases it when the community stops.

The Lab lifecycle reports cloud provisioning. WireGuard observations explain
tunnel health independently. A VM can be running while the guest is still
configuring its interface or waiting for a remote handshake. An inactive or
expired Lab's remote endpoint cannot be used by the Pi poller.

## Verify and troubleshoot a connection

Start one test Workout. On the Lab details page, check the **WireGuard route**.
A shared connection's cloud and physical handshakes should both be recent.
From the test workstation, check an agreed equipment address and service. If
you operate two labs, confirm that the workstation reaches only the equipment
assigned to it. Stop the test Workout and verify shared resources stop or remain
available only for other active sessions.

### Troubleshoot a connection

| Observation | Check |
| --- | --- |
| Building, starting or stopped | Confirm the gateway VM lifecycle and start a test Workout. Read the gateway serial log for failures in package installation, startup or Secret Manager access. |
| Shared hub or telemetry unavailable | Confirm the tenant controller URL, runtime IAM grant and the hub guest report. Check the WireGuard service timer and reconciliation job. |
| Cloud handshake missing | Check the gateway startup log, endpoint, guest configuration and UDP access to the hub. |
| Physical handshake missing | Verify router power, its public key and the assigned hub address and port. Check the physical network's outbound UDP policy. For a direct Pi peer, check its poller and enrollment. |
| Handshakes present, equipment unreachable | Verify the equipment service from the physical LAN, its return route or the router's scoped NAT, and the address from the student workstation. |

For gateway logs, use `journalctl -u google-startup-scripts -u wg-quick@wg0`.
On an enrolled Pi, use `journalctl -u agoge-wireguard-pi`. Share the Connection
ID, endpoint, and status or handshake times when escalating. Keep private keys,
tokens, and full WireGuard configuration out of troubleshooting records.
[Hub guest diagnostics](../../build_files/server_config/shared_wireguard/README.md#managed-community-connections)

For automated lifecycle checks, run `python -m tools.functional_tests` from the
repository root. To test two student sessions through Compute Engine, use the
two-student lifecycle procedure.
[Functional test runner](../../tools/functional_tests/README.md) ·
[Two-student lifecycle check](local-backend-debugging.md#verify-two-students-and-automatic-gateway-startstop)

## Upgrade existing labs

Existing unmanaged gateways retain their images and addresses. Create a new
managed Lab to adopt the startup-provisioned gateway and shared Guacamole proxy.
New student claims on a legacy community without the shared proxy require
rebuilding that community. An existing managed Lab can change physical
assignments while its Workouts and gateway are stopped.
