# Shared server manager and WireGuard hub

Shared-project administrators open `https://app.agoge-labs.com/` to manage the WireGuard hub and the existing MQTT broker. The shared HTTPS load balancer redirects the exact root path to the manager's dedicated Cloud Run address, where Google Identity-Aware Proxy (IAP) handles sign-in. This keeps the management session on its own origin. Instructors and learners continue to use their normal site URLs, such as `/test-dev/`.

| Component | Role |
| --- | --- |
| Shared Cloud Run manager | Shows shared VMs and coordinates maintenance checkout. |
| WireGuard hub VM | Accepts WireGuard handshakes at `wg.agoge-labs.com:51820/UDP` on a reserved regional IPv4 address. The VM runs its own peer-management service. |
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
| `agoge-shared-management` | Server maintenance checkouts. The manager’s Firestore permissions are scoped to this database. |

To prepare without opening the environment list, run the following command. Add `--zone us-west1-b` to use a different region for new databases.

```sh
python setup.py shared-servers --prepare-only
```

### Administrator access

The manager uses Google IAP on Cloud Run for all administrator sign-ins. On the first deployment, setup grants access to the signed-in operator unless you supply `--admin user:EMAIL` or `--admin group:EMAIL`. Repeat the flag for multiple administrators. Hub setup leaves existing identity services and [tenant sign-in settings](firebase-authentication.md) alone.

### What the shared HTTPS load balancer does

Agoge reuses the existing load balancer for `app.agoge-labs.com`. The installer adds one redirect for the exact path `/`. A browser visiting that path receives an HTTP 302 redirect to the manager’s dedicated `run.app` address, where IAP checks access. Existing routes such as `/ualr/` and `/test-dev/` continue to serve the corresponding tenant sites. Setup stops if another route already owns the root.

Both deployment options check the existing URL map so administrators can use the app root. Preparation alone requires no load balancer. [IAP protects the Cloud Run service directly](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run). WireGuard clients connect directly to the hub VM’s reserved IP at `wg.agoge-labs.com` on UDP port 51820.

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

Use the [hub guest guide](../../build_files/server_config/shared_wireguard/README.md) to enroll or revoke a peer, find the hub public key, and check the last handshake. The hub keeps its identity on the retained boot disk. Automatic instructor reservations, forwarding between a cloud lab and a physical trainer, and first-on/last-off scheduling are separate work. The [community lab provisioning flow](wireguard-provisioning.md) continues to use its existing gateway configuration.
