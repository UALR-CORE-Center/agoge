# Shared server manager and WireGuard hub

Shared-project administrators open `https://app.agoge-labs.com/` to manage the WireGuard hub and the existing MQTT broker. The shared HTTPS load balancer redirects the exact root path to the manager's dedicated Cloud Run address, where Google Identity-Aware Proxy (IAP) handles sign-in. This keeps the management session on its own origin. Instructors and learners continue to use their normal site URLs, such as `/test-dev/`.

| Component | Role |
| --- | --- |
| Shared Cloud Run manager | Shows shared VMs, community connections and child site releases. Coordinates maintenance checkout. |
| WireGuard hub VM | Relays each community through an isolated pair of WireGuard peers on a dedicated UDP port at `wg.agoge-labs.com`. |
| Shared Cloud Run controller | Authorizes tenant service accounts, tracks active lab sessions and manages hub VM power. |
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
| `agoge-shared-management` | Server maintenance checkouts, WireGuard sessions and site release summaries. The manager’s Firestore permissions are scoped to this database. |

To prepare without opening the environment list, run the following command. Add `--zone us-west1-b` to use a different region for new databases.

```sh
python setup.py shared-servers --prepare-only
```

### Administrator access

The manager uses Google IAP on Cloud Run for all administrator sign-ins. On the first deployment, setup grants access to the signed-in operator unless you supply `--admin user:EMAIL` or `--admin group:EMAIL`. Repeat the flag for multiple administrators. Hub setup leaves existing identity services and [tenant sign-in settings](firebase-authentication.md) alone.

### What the shared HTTPS load balancer does

Agoge reuses the existing load balancer for `app.agoge-labs.com`. The installer adds one redirect for the exact path `/`. A browser visiting that path receives an HTTP 302 redirect to the manager’s dedicated `run.app` address, where IAP checks access. Existing routes such as `/ualr/` and `/test-dev/` continue to serve the corresponding tenant sites. Setup stops if another route already owns the root.

Both deployment options check the existing URL map so administrators can use the app root. Preparation alone requires no load balancer. [IAP protects the Cloud Run service directly](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run). WireGuard clients connect directly to the hub VM’s reserved IP at `wg.agoge-labs.com` on their assigned UDP port. Port 51820 remains available for manual peers.

### Add or manage tenants

An empty registry is valid. To install a first tenant, choose **Create and install a new tenant project** from the hub menu. This starts the normal project creation and full tenant installation flow, which requires folder and billing permissions. Use **Back to environments** to reload the registry. **Manage shared labs and server images** prompts for a tenant to synchronize with the hub.

## Deploy from central setup

Choose **Deploy the shared manager and WireGuard hub** in the hub menu. Deployment includes API and database preparation. For later changes, choose **Update the manager or register an existing MQTT server**. The standalone commands remain available via `python setup.py shared-servers --help`.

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

## Maintenance checkout

Give maintainers IAP tunnel access to the VM and OS Login access to the hub. Administrators who edit the hub's root-owned peer configuration need the OS Admin Login role. The broker uses its existing SSH configuration and needs to accept IAP SSH connections for the displayed command to work. [IAP tunnel access](https://docs.cloud.google.com/iap/docs/using-tcp-forwarding) · [OS Login roles](https://docs.cloud.google.com/compute/docs/oslogin/set-up-oslogin#configure_users)

1. Open the bare app hostname with a shared administrator account.
2. Select **Check out** on the MQTT or WireGuard VM. The screen identifies the maintenance owner so administrators can coordinate work.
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

### Enroll a physical lab and upgrade the existing hub

1. Pick one stable UDP port from 52000–52999 per physical router. Record the router's **public** key, the private IPv4 equipment subnet and the tenant's remote peer ID. The tenant service account must be the runtime identity used by the Agoge Cloud Function and API.
2. Save the complete authorization list as `hub-sites.json`. Replace the example values, including the key placeholder. The file contains only public enrollment data. Keep private keys and enrollment tokens out of it.

```json
[
  {
    "project": "test-dev-787001",
    "service_account": "agoge-service@test-dev-787001.iam.gserviceaccount.com",
    "kit_id": "water-lab",
    "port": 52001,
    "physical_key": "REPLACE_WITH_ROUTER_PUBLIC_KEY",
    "equipment_subnet": "192.168.1.0/24"
  }
]
```

3. Choose **Manage the application hub → Deploy or update hub-connected physical labs from a site list** or run the following command from the repository root.

```sh
python setup.py shared-servers --hub-sites hub-sites.json
```

The command upgrades the existing hub metadata, enables guest reports, configures the UDP firewall and deploys the IAP manager, a separate IAM-protected Cloud Run controller and a five-minute reconciliation job. Save the controller URL printed by setup. Supplying a list replaces the existing authorizations. Omitting the flag on subsequent full deployments preserves the list. To authorize several projects for the same physical router, repeat its port, key and equipment subnet for each tenant. Only one community can use that router at a time. Stop affected communities before removing or changing registrations.

4. On an **idle** existing hub, apply the staged startup script with `sudo google_metadata_script_runner startup` over SSH or stop and start the VM once. Setup preserves its disk, private key and original first-start hook. It does not force a restart. Verify the service and compare the public key with **Hub public key** on the manager.

```sh
sudo systemctl status agoge-wireguard-hub.timer
sudo wg show wg-agoge-hub public-key
```

5. Configure each participating tenant using the controller URL printed by setup. Replace the project ID and URL below. The command merges the URL into `agoge-v1/admin-info/wireguard-hub` in the selected tenant. It refuses to silently switch an existing tenant to another controller.

```sh
python setup.py wireguard-hub-client --project test-dev-787001 \
  --controller-url https://agoge-hub-controller-123456789.us-central1.run.app
```

6. From the same revision run **Application Installation and Updates → Update Main Application and Cloud Functions → All** in each tenant. In the [remote peer inventory](wireguard-provisioning.md#edit-registrations-and-saved-lab-settings), enable **Connect through the shared WireGuard hub**. Use the same peer ID, equipment subnet, router public key and assigned port as the authorization list. Enter the separately verified **hub** public key and authorize the instructor. [Existing direct connections](wireguard-provisioning.md#move-an-existing-direct-connection-to-the-hub) stay direct until migrated.
7. A managed Pi obtains the endpoint during its normal authenticated poll. For a manually configured router, use `wg.agoge-labs.com:52001` with the assigned port, the hub public key, tunnel address `10.254.254.2/32` and `PersistentKeepalive = 25`. Route `10.254.254.1/32` and the student subnets through this peer. Ensure equipment replies return through the physical router, using a return route or source NAT on its equipment interface. See the [hub guest guide](../../build_files/server_config/shared_wireguard/README.md) for diagnostics.
8. The instructor chooses **Physical lab (Remote peer)** while building the community or opens **Edit remote lab settings** on a stopped lab. Students start their normal Workouts. They need no WireGuard configuration.

### Check startup, isolation and shutdown

The first student starts the community gateway. That gateway's tenant requests a shared connection for the current Unit and boot session. The controller starts the hub if needed and waits for the guest to apply the pairing. The last student leaving that community stops its gateway. After shutdown is confirmed, the tenant releases only that session. A delayed stop cannot remove a newer session. The hub stops after the final managed community disconnects across all projects. Manual test peers on port 51820 do not hold it open.

- Open **Community lab connections** on the hub dashboard. An assignment identifies the project, Unit, physical lab, port and expiration. **Connected** requires a current guest report and handshakes from both peers within three minutes. Verify equipment reachability from a student workstation separately.
- Start another community with a different physical lab, even if it uses the same subnets. Confirm each student can reach only the assigned equipment. Stop the first community and check the other still works. Stop the second and verify both the empty list and the stopped hub VM.
- Check that tenant maintenance and the shared reconciliation scheduler are enabled. Tenant maintenance renews active sessions up to the Unit expiry. The guest drops an unrenewed link within three hours plus its refresh interval. The shared job retries failed transitions and retires expired assignments every five minutes. If a lease lapses during a prolonged outage, restore maintenance and restart the affected community to establish a new session.
- For maintenance, wait for the list to empty and any power transition to finish. Start the VM in Compute Engine if needed and check it out. Check it back in before admitting students. A maintenance checkout blocks new managed connections.

## Track child site releases

**Site releases** shows each visible tenant's last full deployment, including sites without a WireGuard connection. Expand **Git commit** for the exact revision. A component-only update leaves the last full release in place.

Keep the `release/2027-spring` branch. For reproducible releases, give each tested commit an immutable version tag. One convention is `v2027.1.0` for the spring baseline, `v2027.1.1` for a fix and `v2027.2.0` for the next minor feature release. Two-part tags such as `v2026.09` also work. Fetch the tags in the deployment checkout, select the intended commit and run the full update with a clean application source tree.

Setup uses an exact version tag on the deployed commit. Untagged or locally modified builds on this branch display **Spring 2027** with **Release line**. When branching for another term, update `CURRENT_VERSION` in `common/constants/project_constants.py` once for that release line. A release tag on an earlier commit never identifies a newer build.

Deploying the manager imports existing shared project records. For the historical fixed value `v2025.07` or missing versions, setup tries to match the recorded commit to an exact local tag. Otherwise the dashboard shows **Release unknown** until the next full deployment. Run `git fetch --tags origin` and `python setup.py shared-servers --manager-only` to refresh this view, including changes to hidden sites. Setup publishes only site identity, visibility and deployment fields to `agoge-shared-management/site-releases`. The web service needs no access to tenant databases or the shared tenant registry.
