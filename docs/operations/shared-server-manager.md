# Shared server manager and WireGuard hub

Use the [Agoge Hub](https://hub.agoge-labs.com/) to administer shared servers,
child sites and physical labs. The root of `app.agoge-labs.com` redirects to
the hub. Tenant paths on the app hostname still open their respective sites.
Hub administrators sign in through Google Identity-Aware Proxy (IAP).

| Component | Role |
| --- | --- |
| Shared Cloud Run manager | Shows child-site status and releases, manages physical lab registrations and shared VMs, and distributes shared catalog entries. |
| WireGuard hub VM | Relays each community through an isolated pair of WireGuard peers on a dedicated UDP port at `wg.agoge-labs.com`. |
| Shared Cloud Run controller | Authorizes tenant service accounts, serves each site's physical lab catalog, tracks active WireGuard connections and manages hub VM power. |
| Existing MQTT VM | Runs the shared Mosquitto broker. Register its actual instance name and zone to enable maintenance checkout. See [broker setup](digital-twin-broker.md) for TLS, Dynamic Security and tenant credentials. |

## Prepare the application hub

Start with an existing Google Cloud project with billing enabled. Setup defaults to `agoge-shared-resources`. To use a different hub, set `AGOGE_SHARED_SERVICES_PROJECT` to its project ID before launching setup. Check the project ID in the hub menu before proceeding.

1. Activate the [setup virtual environment](../../README.md#2--run-the-setup-script) and run `python setup.py`. Choose a Google account with permission to use the project for quota, enable APIs, and inspect and create Firestore databases.
2. Select **Manage the application hub** at the end of the environment list. It is the only option when Firestore is disabled, the database is missing, or no tenants are visible. The shared project itself never appears as a tenant.
3. Choose **Prepare APIs and Firestore**. Enter the planned VM zone or press Enter for `us-central1-a`. New databases use the zone’s region. Existing database locations and documents stay unchanged.

Setup checks the metadata for both Firestore databases before creating either one. It reports each existing database and its location, creates only missing databases, and stops if it cannot inspect a database or finds an incompatible mode. It never replaces a database, changes its location, or writes documents during preparation. A partial installation can be resumed by running preparation again.

| Firestore Native database | Purpose |
| --- | --- |
| `agoge-v1` | Shared tenant registry and lab catalog |
| `agoge-shared-management` | Server maintenance checkouts, physical lab registrations, WireGuard sessions and site release summaries. |

To prepare without opening the environment list, run the following command. Add `--zone us-west1-b` to use a different region for new databases.

```sh
python setup.py shared-servers --prepare-only
```

### Administrator access

The manager uses Google IAP on Cloud Run for all administrator sign-ins. On the first deployment, setup grants access to the signed-in operator unless you supply `--admin user:EMAIL` or `--admin group:EMAIL`. Repeat the flag for multiple administrators. Hub setup leaves existing identity services and [tenant sign-in settings](firebase-authentication.md) alone.

### What the shared HTTPS load balancer does

The shared HTTPS load balancer routes `hub.agoge-labs.com` to the IAP-protected
Cloud Run manager and redirects the exact `/` path on `app.agoge-labs.com` to the
hub. Tenant paths stay on their existing backends. Keep the hub on a dedicated
origin so browser scripts served by tenant sites cannot act as the signed-in
hub administrator. WireGuard peers use `wg.agoge-labs.com` on their assigned UDP
port. Port 51820 is reserved for manual handshake checks.

### Use a branded administrator hostname

For a new installation with its own dedicated hub hostname:

1. Publish the hostname in DNS at the shared HTTPS load balancer address.
   Attach a certificate for it and verify the HTTPS handshake.
2. Run setup from the repository root, substituting the hub hostname.

   ```sh
   python setup.py shared-servers --manager-only --manager-host hub.agoge-labs.com
   ```

3. Verify that the app hostname's root redirects to the hub, the hub opens
   after IAP sign-in, and tenant paths continue to serve their sites.

Setup stores the hostname for subsequent updates. Until a dedicated hostname
is configured, the app root redirects to the manager's dedicated Cloud Run
origin.
[Google Cloud load balancer setup](https://docs.cloud.google.com/load-balancing/docs/https/setup-global-ext-https-serverless)
· [Cloud Run IAP](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run)

### Add or manage tenants

An empty registry is valid. To install a first tenant, choose **Create and install a new tenant project** from the hub menu. This starts the normal project creation and full tenant installation flow, which requires folder and billing permissions. Use **Back to environments** to reload the registry. **Manage shared labs and server images** prompts for a tenant to synchronize with the hub.

The web hub opens **Child sites**. It shows the last recorded release version, frontend and API Cloud Run readiness, configured administrator, deployed labs, and recent Agoge build issues such as quota holds. Month-to-date estimates multiply recorded Workout runtime by each lab's configured hourly rate and show coverage when rates are missing. Google Cloud billing includes other charges, such as disks and network usage. Missing permissions appear as unavailable data.

Choose **Distribute content** to publish selected images and copy lab templates into a child site. Images reference the checked-in Compute Engine images in their source project. Required shared image entries travel with selected lab templates. The child runtime needs permission to use each source image. Distribution keeps identical entries and stops the entire transaction if a destination ID contains different data.

To populate an empty shared lab catalog from an existing site, select that site in setup under **Manage shared labs and server images**, then choose **Copy lab(s) from child to parent**. Those templates become available in the hub's **Distribute content** menu.

To enable distribution or grant access after registering new sites, run:

```sh
python setup.py shared-servers --manager-only --enable-catalog-distribution
```

Setup grants read access to the hub catalog, verifies each child's project and parent settings, and grants reads on the child's application database and Agoge Cloud Run services. Enabling distribution grants the hub runtime write access to each verified child's `agoge-v1` database. Firestore IAM scopes these grants by database. The web operation writes only to the image and lab catalog collections. The setup operator needs permission to update those child IAM policies.

## Deploy from central setup

Choose **Deploy the shared manager and WireGuard hub** in the hub menu. Deployment includes API and database preparation. Use this option when upgrading an existing hub to publish MQTT topic IDs to sites, then deploy the matching tenant API and frontend. For web-only changes or maintenance registration of a broker VM, choose **Update the manager or register an existing MQTT server**. The standalone commands remain available via `python setup.py shared-servers --help`.

Deployment needs a VPC and subnet in the VM region, a public managed DNS zone for the hub hostname and a shared HTTPS load balancer with a matching app host rule. The operator needs permission to build and deploy Cloud Run, configure IAP and IAM, and manage Compute Engine, Firestore, the shared HTTPS URL map and Cloud DNS. If your administrators use Google accounts outside the project's organization, configure an [external OAuth client for IAP](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run#configure_a_custom_oauth_client).

To register the broker during initial deployment, substitute your managed zone name, existing MQTT VM and zone, and administrator group in this example.

```sh
python setup.py shared-servers --zone us-central1-a --dns-zone YOUR_MANAGED_ZONE --mqtt-instance YOUR_BROKER_VM --mqtt-zone YOUR_BROKER_ZONE --admin group:YOUR_ADMIN_GROUP
```

The broker VM must be in the central project. Supply `--network` and `--subnet` for a custom VPC, and `--url-map` if more than one URL map serves the shared app hostname.

Setup creates a source-build service account (`agoge-shared-build`) and a runtime service account (`agoge-shared-manager`). The operator must be able to act as both. The build account receives the Cloud Run Builder role. The running manager reads the registered VMs and stores checkout records in the `agoge-shared-management` Firestore database. [Google Cloud source deployment roles](https://docs.cloud.google.com/run/docs/deploying-source-code)

Omit the MQTT flags to bring up just the hub and manager on a new installation. Supply the flags later to register the broker. Use `--manager-only` to update the web service independently of hub provisioning. An optional `--first-start-script PATH` supplies a local Bash script for the hub's initial configuration. Treat it as VM startup metadata: keep private keys, broker passwords and enrollment tokens out of the file.

If you move MQTT to a different VM, check the old VM in, rerun setup with the new instance and zone, and verify its status on the dashboard. If the old VM still exists, remove the manager's inspection grant from it. Replace `PROJECT`, `OLD_MQTT` and `OLD_ZONE` in the command below.

```sh
gcloud compute instances remove-iam-policy-binding OLD_MQTT --zone=OLD_ZONE --project=PROJECT --member=serviceAccount:agoge-shared-manager@PROJECT.iam.gserviceaccount.com --role=projects/PROJECT/roles/agogeSharedServerReader --condition=None
```

## Manage physical labs from the hub

A hub administrator registers a physical lab once and grants access to the
appropriate child sites. For a WireGuard connection, Agoge assigns the router a
stable relay port and gives one community at a time an active connection. For
Digital Twin, the administrator assigns the lab a fixed MQTT topic ID.

### Enable a child site

The deployment operator configures the private controller once, then connects
each child site to it. The controller supplies access to both WireGuard and
MQTT physical lab registrations. An MQTT-only lab needs no local WireGuard
router, cloud gateway or active relay.

1. Save a JSON object mapping registered child project IDs to their Agoge
   runtime service accounts.

   ```json
   {
     "example-child-project": "agoge-service@example-child-project.iam.gserviceaccount.com"
   }
   ```

2. On an existing hub, read its public key over the maintenance SSH connection
   with `sudo wg show wg-agoge-hub public-key`. Deploy the controller and hub
   guest configuration. For a new hub, provision the VM first so its guest
   generates the key.

   ```sh
   python setup.py shared-servers --hub-tenants hub-tenants.json --hub-public-key HUB_PUBLIC_KEY
   ```

   Setup verifies the child registrations, authorizes their service accounts,
   configures UDP relay ingress and deploys the private controller and
   reconciliation job. Keep the controller URL printed by setup.

3. On an idle existing VM, apply the staged startup metadata with
   `sudo google_metadata_script_runner startup`, or stop and start the VM.
   Verify `agoge-wireguard-hub.timer` is active. The VM retains its boot disk
   and WireGuard identity.
   [Hub guest operation](../../build_files/server_config/shared_wireguard/README.md)

4. Configure each approved child with the controller URL, then deploy that
   child's API, frontend and Cloud Function from the same release.

   ```sh
   python setup.py wireguard-hub-client --project CHILD_PROJECT --controller-url CONTROLLER_URL
   ```

### Register or edit a physical lab

1. Sign in to the Agoge Hub with an authorized account and open **Physical labs**.
2. Under **Register a physical lab**, enter the lab ID and name. For a WireGuard
   connection, enter the router's public key and private equipment subnet, such
   as `192.168.50.0/24`. Keep the private key on the router. For an MQTT-only
   physical lab, leave both WireGuard fields blank.
3. For Digital Twin, enter an **MQTT topic ID (optional)** from `90000` through
   `99999`. The number must be unique across the hub, including unavailable
   labs. Before saving, choose a number that participating sites are not using
   for an existing WireGuard gateway or digital twin session. It stays assigned
   to the lab once saved. Instructors use it as the headset **Lab Connection ID**.
4. Choose **All approved sites** or **Selected sites**, leave **Available to
   child sites** selected, and choose **Register lab**.
5. For WireGuard, give the physical lab operator the assigned relay port and hub
   public key. For Digital Twin, provision the lab's publisher on the shared
   broker and have the operator install its static configuration. Tell the
   instructor the registered lab name so they can select it on their site.
   See [Configure a physical lab publisher](digital-twin-broker.md#configure-a-physical-lab-publisher).

For an existing registration, use **Edit lab**. You can add an MQTT topic ID
to an existing WireGuard lab. Changes to active WireGuard connections require
stopping the affected community first. An instructor who cannot see the
registration should confirm its name, availability, and their child site's
access with the hub administrator. To close an existing viewer session, end
it in the tenant's **Connected Labs**.

### Configure the physical router

Configure its local WireGuard profile with the router's private key and
tunnel address `10.254.254.2/32`. Set the peer to the hub public key and
`wg.agoge-labs.com` on the registration's assigned UDP port. Set
`PersistentKeepalive = 25` behind NAT. Route `10.254.254.1/32` and the Lab's
student subnet or subnets through the hub peer. Ensure equipment replies return
through the physical router using a return route or source NAT. The equipment,
student and tunnel networks must be disjoint within each community.
[WireGuard router and guest details](../../build_files/server_config/shared_wireguard/README.md#managed-community-connections)

### Maintain existing static registrations

Existing deployments using `--hub-sites FILE` and tenant Pi enrollments can
keep their configuration. The list contains each child project, runtime
service account, lab ID, stable UDP port, public key and equipment subnet. The
tenant record must use matching values and the hub public key. Supplying a
list replaces the static authorizations. Drain affected communities before
changing or removing one. Prefer the hub catalog for new registrations.
[Move an existing direct lab to the hub](wireguard-provisioning.md#move-an-existing-direct-connection-to-the-hub)

## Maintenance checkout

Give maintainers IAP tunnel access to the VM and OS Login access to the hub. Administrators who edit the hub's root-owned peer configuration need the OS Admin Login role. The broker uses its existing SSH configuration and needs to accept IAP SSH connections for the displayed command to work. [IAP tunnel access](https://docs.cloud.google.com/iap/docs/using-tcp-forwarding) · [OS Login roles](https://docs.cloud.google.com/compute/docs/oslogin/set-up-oslogin#configure_users)

1. Sign in to the Agoge Hub with a shared administrator account.
2. Open **Manage servers** and select **Check out** on the MQTT or WireGuard VM. The screen identifies the maintenance owner so administrators can coordinate work.
3. Use the SSH instructions shown during checkout. Google Cloud checks the operator’s own IAP and SSH permissions. Changes made on these persistent VMs affect the running service immediately.
4. End your SSH session and select **Check in**. This releases the maintenance reservation and records who checked the server in. The service continues to run on its existing disk and address.

For an abandoned checkout, another shared administrator can use **Release checkout** after reviewing the current owner. Releasing coordinates maintenance in Agoge. Existing SSH sessions and Google IAM access are managed separately.

## Verify a new installation

- Open the app hostname’s root as a shared administrator. Verify that the existing tenant URL opens the usual Agoge application and a user without shared administrator access cannot open the manager.
- Compare the hub's reserved external IPv4 address with the public A record for `wg.agoge-labs.com`. Connect to the checked-out VM and run `sudo wg show` to inspect the interface, listen port and public key. An empty peer list is expected before enrollment.
- For a registered MQTT VM, check its status in the manager and verify an existing TLS client can still connect after a checkout and check-in.

Use the [hub guest guide](../../build_files/server_config/shared_wireguard/README.md) to enroll or revoke a peer, find the hub public key, and check the last handshake. The hub keeps its identity on the retained boot disk.

## Connect community labs

Each community has its own cloud gateway. Both that gateway and the physical router initiate WireGuard to the same fixed hostname and a UDP port assigned to the physical lab. The hub isolates each pair in its own Linux network namespace. Different pairs can reuse their student and equipment addresses. Within a pair, the student networks, equipment network and tunnel network `10.254.254.0/30` must be disjoint.

After a hub administrator registers the router, the instructor chooses
**Physical lab (Remote peer)** while building the community or opens
**Edit remote lab settings** on a stopped Lab. Students start Workouts through
their Agoge site.
[Instructor build and verification steps](../guides/instructor-guide.md#build-a-wireguard-remote-lab)

### Check startup, isolation and shutdown

When a cloud lab requests a shared connection for its current Unit and boot session, the controller starts the hub if needed and waits for the guest to apply the pairing. The tenant releases its pairing after its own gateway stops. A delayed release cannot remove a newer session.

The controller checks for activity every five minutes. If the hub receives no WireGuard traffic from either side of any managed connection for 30 minutes, the controller shuts down the VM. Authenticated keepalives count as activity, as do handshakes. A gap in guest reports delays shutdown until the controller can verify inactivity. The next explicit lab connection request wakes the hub. Scheduled lease maintenance does not wake it. Manual test peers on UDP 51820 do not count toward the managed inactivity timer.

- Open **Manage servers → Community lab connections**. An assignment identifies the project, Unit, physical lab, port and expiration. **Connected** requires a current guest report and handshakes from both peers within three minutes. Verify equipment reachability from a student workstation separately.
- Start another community with a different physical lab, even if it uses the same subnets. Confirm each student can reach only the assigned equipment. Stop the first community and check the other still works. Stop the second and verify the connection list empties. After 30 minutes without traffic and the next scheduler check, verify the hub VM is stopped. Start a lab again and verify the hub wakes.
- Check that tenant maintenance and the shared reconciliation scheduler are enabled. Tenant maintenance renews active sessions up to the Unit expiry. The guest drops an unrenewed link within three hours plus its refresh interval. The shared job retries failed transitions and retires expired assignments every five minutes. If a lease lapses during a prolonged outage, restore maintenance and restart the affected community to establish a new session.
- For maintenance, wait for the list to empty and any power transition to finish. Start the VM in Compute Engine if needed and check it out. Check it back in before admitting students. A maintenance checkout blocks new managed connections.

## Track child site releases

**Child sites** shows the latest known deployment information. **Site releases**
records each visible tenant's last full deployment. Expand **Git commit** for the
exact source revision. Use the component details in the child-site inventory
when a component was updated separately.

Use an immutable release tag for each named release. For example, tag a tested
baseline `v2027.1.0` and a maintenance release `v2027.1.1`. A designated or exact
version tag identifies the deployed commit. For an untagged revision Agoge
shows its short Git SHA with **Merged** for a merge commit or **Committed** for
a single-parent commit. That Git date is separate from the deployment date.
A local-changes indicator means the reported SHA and date identify the base
revision.

When the manager imports earlier deployments, it can recover a matching tag or
Git date if the recorded commit exists in the checkout. Fetch the relevant
history and tags before refreshing older records.

```sh
git fetch --tags origin
python setup.py shared-servers --manager-only
```

[Deploy a tenant from GitHub](tenant-github-deployment.md)
