# Shared project setup and API secrets

For the shared project, run `python setup.py` and choose **Manage the application hub** at the end of the environment list. Start with [Prepare the application hub](shared-server-manager.md#prepare-the-application-hub) to initialize a new project. The same menu manages shared labs and the WireGuard and MQTT servers.

For a tenant, select its project in `python setup.py` and open **Environment & Quotas → Synchronize Environment Variables**. Choose **All** for a new installation or **Specific** to change one setting.

To deploy the administrator interface at the app hostname’s root and provision the central WireGuard VM, follow [Shared server manager and WireGuard hub](shared-server-manager.md).

## Shared hosting settings

The normal setup flow asks for `parent_project`, `parent_dnszone`, `parent_dns_suffix`, and `project_path`. It no longer asks for `dns_suffix`, `dnszone` (sometimes called `dns_zone`), `app_sub_domain`, `main_app_url`, or `firebase_auth_domain`. The old `firebase_auth_subdomain` name is not used by the application.

For example, these settings describe a tenant served at `https://app.example.edu/class-a`:

```json
{
  "project": "tenant-project",
  "parent_project": "parent-project",
  "parent_dnszone": "shared-zone",
  "parent_dns_suffix": ".example.edu",
  "project_path": "class-a"
}
```

This example shows the hosting fields; setup still collects region, zone, admin email, and the other operational settings. The shared load balancer must already exist. Setup adds the tenant's app and API routes after the applications are deployed and ready, as described below.

| Runtime value | Default when the legacy override is absent |
| --- | --- |
| App URL | `https://app.<parent_dns_suffix>/<project_path>` |
| Frontend API origin | `https://api.<parent_dns_suffix>/` |
| Legacy DNS suffix/zone attributes | Parent DNS suffix/zone |
| Firebase auth domain | `<tenant-project>.firebaseapp.com` |

Leading/trailing dots in DNS suffixes and slashes in `project_path` are normalized. Firebase's API key and project ID remain tenant-specific. Authorize the shared app hostname in the tenant's Firebase Authentication settings. The default Firebase domain needs no tenant DNS records. Agoge uses popup sign-in, one of [Firebase's supported options for apps hosted outside Firebase Hosting](https://firebase.google.com/docs/auth/web/redirect-best-practices).

Existing legacy DNS and app URL overrides are preserved and remain editable through **Specific**. Remove an obsolete override from the tenant's `admin-info` environment document when you want the derived default to take effect. Do this after deploying the updated API and cloud functions, because older code requires those fields. Routine upgrades do not delete settings or change secret sources. Firebase domain selection is handled before React builds as described below.

## Firebase configuration during deployment

Use the [Firebase authentication setup guide](firebase-authentication.md) for the console checklist, where to obtain the child project's `api_key`, exact `test-dev` URLs, and login troubleshooting. Firebase settings belong to the child project even though the parent serves the shared app hostname. Provider, authorized-domain, and OAuth-client configuration remains manual.

Full installations and every main-application deployment that includes React resolve Firebase settings before submitting the build. With no override, setup saves `<tenant-project>.firebaseapp.com` in the tenant's `admin-info/project` document. If an older custom domain is present, setup displays it and offers:

- **Enter:** Save and use the child's default Firebase domain.
- **K:** Keep a working custom Firebase authentication domain.
- **C:** Cancel before building applications.

Before saving the domain or building, setup verifies that the Firebase API key selects the same project as the deployment target. It reads the target's actual project number through Resource Manager using setup's Application Default Credentials, then reads the public Firebase project configuration with the selected `api_key`. It does not trust the stored `project_number`, which might also have been copied from another tenant. Missing keys, mismatched projects, unavailable metadata, and failed Firebase requests stop the build. The account running setup needs `resourcemanager.projects.get` on the child project. The key is sent in an HTTP header and is not printed in the validation output.

The selected domain, child Firebase API key, project ID, shared API origin, and project path are written into `frontend/.env.production` before Cloud Build uploads the frontend. Cloud upload and Docker ignore rules exclude local environment overrides and backups while including this generated file. The Docker build requires the file. Setup restores existing local files afterward and removes generated files that did not exist before deployment, including when a build fails. It also stops if the selected project differs from the environment document's project, preventing a copied configuration from deploying to another tenant.

For an existing deployment, follow [Repair an existing deployment](firebase-authentication.md#repair-an-existing-deployment): save the correct child key and rebuild through **Application Installation and Updates → Update Main Application Only → Specific → React**. Changing Cloud Run runtime variables alone does not update an existing frontend image. API-only and cloud-function-only deployments do not change the Firebase domain.

## Public OS image catalog

The server creation page combines custom Agoge images with a public OS catalog stored in the **selected child project's** `agoge-v1` database, collection `google-images`. **Copy Over Default Server Images** handles custom Agoge templates; public Ubuntu and other Google publisher images need their own catalog synchronization.

Full installations synchronize this catalog after application deployment and shared routing. For an existing installation or a failed background sync:

1. Pull the updated setup code and select the child project, such as `test-dev-787001`.
2. Open **Server Images & Build Specs → Synchronize Public OS Images**. This runs directly with setup's Python GCP credentials and prints the destination project, publisher counts, and any errors. It reads publisher image metadata and updates the child's catalog; it does not copy image disks or rebuild applications.
3. Reload **Machine Configuration → Server Image** on the creation page. Newly discovered Ubuntu, Debian, and Windows families are enabled by default. Previously saved enable/disable choices are preserved.
4. For other OS families, open **Admin → Image Manager** in the same child site, select the desired rows under **Public Images**, choose **Enable**, then **Refresh**. Clear any project filter in the creation selector.

The catalog contains the latest available image per supported family in the child's configured zone, rather than every historical image version or Marketplace product. Publishers include Ubuntu, Ubuntu Pro, Debian, Windows, Windows SQL, RHEL, Rocky Linux, SUSE, Fedora CoreOS, and Container-Optimized OS. A successful sync can therefore include disabled families that an administrator must enable before instructors can select them. See Google's [image-family behavior](https://docs.cloud.google.com/compute/docs/images/image-families-best-practices).

If a publisher fails, setup saves the available publishers, retains the failed publisher's cached records, and reports an incomplete sync. Resolve the printed error and rerun the operation. If credentials are expired, use **Environment & Quotas → Refresh gcloud and Python GCP Credentials**. The web **Sync** button still uses the child's Pub/Sub Cloud Function; check that function's `GoogleImageSyncManager` logs if the web operation does not finish.

When adopting this repair, deploy the updated **API and Cloud Function**, so the web controls and scheduled syncs use the corrected image model too. The repair stores Compute image IDs as strings: Google defines these IDs as [unsigned 64-bit values](https://docs.cloud.google.com/compute/docs/reference/rest/v1/images), while [Firestore integers are signed 64-bit](https://firebase.google.com/docs/firestore/manage-data/data-types). The old numeric model could fail a catalog write with `Value out of range`. Existing numeric records are accepted and converted during refresh; existing family selection IDs and administrator choices are retained.

## Rename or remove setup menu entries

The picker excludes the shared project by project ID, even if its record has a custom label. It leaves that record intact. The menu reads `project-info` documents in the shared project's `agoge-v1` Firestore database. The legacy `environments.json` file does not control this menu. Use the following commands with your normal setup credentials:

```shell
python setup.py --hide-environment "Old Test" --rename-environment tenant-project test-dev
python setup.py --show-environment old-test-project
```

Selectors can be exact project IDs or unique names. Prefer project IDs when names are duplicated. These commands authenticate, update the menu, display the resulting entries, and exit without deploying anything. Changes are saved as `setup_menu_name` and `setup_menu_hidden` on the shared registry records. They apply to everyone using this setup branch. Hiding is reversible and does not delete the GCP project, tenant records, resources, or routing. Renaming changes only the menu label; the project ID, tenant name, and `project_path` remain unchanged. Repeating the same command is safe. Duplicate visible names include their project IDs so both entries remain selectable.

## Configure shared load-balancer routing

Full installation and application/function updates configure shared routing after successful deployment. Updating just the main application or cloud function also checks routing once that deployment succeeds. Setup verifies that both Cloud Run services have their latest revisions ready and receiving 100% of traffic, and that the Pub/Sub Cloud Function is active, before publishing a tenant route. The function handles Pub/Sub events and is a readiness prerequisite; it does not receive a public load-balancer route.

For applications deployed manually, or to resume a deferred routing step, run `python setup.py`, select the tenant project, and choose **Application Installation and Updates → Configure Shared Load Balancer Routing**. This operation does not rebuild the applications. The default resource names are `agoge-react`, `agoge-api`, and `agoge` for the Gen 2 Pub/Sub function. If a required deployment is missing or not ready, setup prints commands to inspect the selected tenant and region. Choose **R** to retry after deploying it, **N** to enter different resource names, or **Enter** to defer. Enter service/function names, not URLs. The function must consume the tenant's `agoge` Pub/Sub topic. An incomplete deployment or routing step stops the full install/update before a successful update record is written.

The Cloud Run readiness check accepts observed traffic assigned to `LATEST` or to the latest ready revision by name. It checks the observed `trafficStatuses`, not just the desired `traffic` configuration, and still waits for successful reconciliation. If routing is deferred, the output identifies the failing readiness condition, generation, revision, or traffic allocation. The printed `gcloud run services describe` commands show deployment status without dumping container environment variables. See [Cloud Run's traffic allocation types and reconciliation behavior](https://cloud.google.com/run/docs/reference/rest/v2/projects.locations.services#TrafficTargetAllocationType).

Setup finds the existing global URL map in `parent_project` from the exact host rules for `app.<parent_dns_suffix>` and `api.<parent_dns_suffix>`. It selects a map automatically only when one map has both exact hosts. Otherwise, it prompts for the map name; entering a name confirms that both hosts use that map, and missing exact host rules will be added. This workflow supports one shared URL map for both hosts; configure routing manually if the app and API use separate maps. The URL map's resource name is distinct from a path matcher name such as `app-matcher`; setup reads and updates the complete map instead of importing a path-matcher fragment as a replacement. After successful routing, setup remembers `url_map`, `react_service`, `api_service`, and `function` in the `shared_load_balancer` object of the tenant's Firestore `admin-info/project` document. Update that saved configuration if you later rename resources or change the shared load-balancer topology.

For each Cloud Run service, setup creates or reuses a regional serverless network endpoint group (NEG) and a global `EXTERNAL_MANAGED` backend service in the tenant project. The NEG and Cloud Run service share a region. The parent URL map references these tenant backend services, following [Google Cloud's cross-project backend-service configuration](https://docs.cloud.google.com/load-balancing/docs/https/setup-cross-project-backend-service-backend-bucket) and [serverless load-balancer setup](https://docs.cloud.google.com/load-balancing/docs/https/setup-global-ext-https-serverless).

For `project_path: test-dev`, the routes are:

| Shared host | Paths | Tenant destination | Rewrite |
| --- | --- | --- | --- |
| `app.agoge-labs.com` | `/test-dev`, `/test-dev/*` | React Cloud Run backend | Strip the tenant prefix to `/` |
| `api.agoge-labs.com` | `/test-dev`, `/test-dev/*` | API Cloud Run backend | Strip the tenant prefix to `/` |

Existing tenants, custom backend names, default services, and other routing settings are preserved. Repeating setup reuses compatible resources and routes. Conflicting path ownership or unsupported routing configurations stop the change for manual review; setup does not silently redirect another tenant's traffic. The shared load balancer, HTTPS certificates, public DNS records, and Firebase authorized domains still need to be configured separately.

Before updating the shared URL map, setup validates the backend selection and rewritten paths for both hosts. Its temporary tests use path-only expected outputs because these rules set `pathPrefixRewrite` without `hostRewrite`. A validation failure leaves the shared map unchanged and retains any tenant backends and NEGs already created. Retry the routing menu after resolving the error. Compatible resources are reused without rebuilding the applications.

The account running setup needs permission to read Cloud Run services and Cloud Functions in the tenant, create/read/use its serverless NEGs and backend services, and list/read/validate/update URL maps in the parent, including reading regional/global operation status. Example roles are `roles/run.viewer` and `roles/cloudfunctions.viewer` for readiness checks, `roles/compute.networkAdmin` for tenant Compute resources, and `roles/compute.loadBalancerAdmin` for parent URL-map management; equivalent narrower permissions or existing grants are sufficient. Cross-project references also require `compute.backendServices.use` on the tenant backends, which can be granted to the setup account with `roles/compute.loadBalancerServiceUser` on each backend. Setup does not grant these routing permissions automatically. See [Google Cloud's cross-project IAM requirements](https://docs.cloud.google.com/load-balancing/docs/https/setup-cross-project-backend-service-backend-bucket).

## Choose how each API key is stored

Choose **Specific**, enter `shared_api_secrets`, and select a source for each of `sendgrid_api_key`, `openai_api_key`, and `shodan_api_key`. You can also enter one of those secret names to configure only that key. The same choices appear during **All** setup.

| Choice | Behavior |
| --- | --- |
| Enter — Keep | Leave the current source and value unchanged; the default for existing projects is local. |
| P — Parent reference | Read the same-named secret's `latest` version in `parent_project` at runtime. An old local copy is ignored. |
| C — Copy parent | Read the parent's `latest` version once, add a version to the tenant's same-named secret, and select local storage. Future parent rotations are not copied. |
| L — Local | Enter a tenant key without displaying it, or decline replacement to select an existing enabled local key. Empty input cancels the change. |

Only the three API credentials above can be shared or copied through this flow. Firebase's `api_key`, JWT keys, Guacamole passwords, and the DNS service-account credential remain local. Setting an OpenAI key leaves `rubric_support` unchanged.

Parent reference selection stores only secret names in the tenant environment document:

```json
{
  "shared_api_secrets": [
    "sendgrid_api_key",
    "openai_api_key",
    "shodan_api_key"
  ]
}
```

An absent or empty list means all secrets use local storage. Each selected secret must exist in the parent project with an enabled `latest` version. Missing, disabled, or inaccessible shared secrets fail explicitly; they never fall back to stale local credentials. Running processes may cache a key until their `CloudEnv` instance is recreated, so allow for that when rotating keys. Sharing or copying the same provider key also shares that provider account's usage and quota.

## Configure AI Integration

On the tenant site, open **Admin → Project Settings → AI Integration**. Select
**Enable AI integration**, enter an **OpenAI model ID**, and choose **Save
settings**. OpenAI is the supported provider. AI features that use the
integration share the tenant's configured model and credentials. The
integration can use the existing `openai_api_key` secret, including a
configured parent reference. Leave the key field blank to keep using the
configured key.

To provide a dedicated key, enter it in **OpenAI API key** and save. Agoge
saves a version of `agoge-openai-api-key` in the tenant project and displays
only the key's configuration status. On first save, Agoge creates the secret
if the API service account already has permission to create secrets in that
project. Existing versions stored in `agoge-assessment-openai-api-key` remain
valid, and any replacement saved in Project Settings uses the new secret.

Instructors can use the integration to draft assessment checks. Deploy the
updated frontend and API for generation. Deploy the updated cloud function
to run checks on fresh instructor assessment test Workouts.
[HTTP response check walkthrough](../guides/instructor-guide.md#draft-and-test-an-http-response-check)

### Prepare the dedicated secret for a restricted API service account

If Agoge reports a missing secret or a permissions error, have a Google
Cloud administrator check `agoge-openai-api-key` in the tenant project. Create
it if it is missing and grant the API service account **Secret Accessor**
and **Secret Version Adder** on that secret. Standard Agoge deployments use
`agoge-service@<tenant-project>.iam.gserviceaccount.com` for `agoge-api`. Use
the account assigned to `agoge-api` if your deployment uses a different one.
[Secret Manager roles and permissions](https://cloud.google.com/iam/docs/roles-permissions/secretmanager)

In Cloud Shell or another Bash shell, set the tenant project ID and API
service account. Run the create command once if the secret is missing.

```bash
AGOGE_PROJECT=YOUR_TENANT_PROJECT_ID
AGOGE_API_ACCOUNT="agoge-service@${AGOGE_PROJECT}.iam.gserviceaccount.com"

gcloud secrets create agoge-openai-api-key \
  --project="$AGOGE_PROJECT" --replication-policy=automatic
```

Apply both bindings to the secret, then retry saving the key in Agoge.

```bash
gcloud secrets add-iam-policy-binding agoge-openai-api-key \
  --project="$AGOGE_PROJECT" --member="serviceAccount:$AGOGE_API_ACCOUNT" \
  --role=roles/secretmanager.secretAccessor --condition=None

gcloud secrets add-iam-policy-binding agoge-openai-api-key \
  --project="$AGOGE_PROJECT" --member="serviceAccount:$AGOGE_API_ACCOUNT" \
  --role=roles/secretmanager.secretVersionAdder --condition=None
```

### Review AI usage

Administrators can open **Admin → Project Settings → AI Integration → AI
usage** to review the tenant's assessment draft generation, rubric generation,
and competency chat activity. Set **Report period** to the last 7, 30, or 90
days and choose **Refresh usage** for the latest totals. The default is 30
days. Date ranges include the current UTC day.

The report counts succeeded, refused, and failed requests, with a breakdown by
feature and model. Input, output, and total tokens come from the provider.
Requests without reported token counts still appear in the request totals and
have a separate count. Agoge stores these usage totals without prompts,
responses, user identities, or API keys.

Tracking starts after deployment. The provider's billing totals can differ
if the same API key is used by multiple tenants or outside Agoge.

## Permissions and deployment

The account running setup needs metadata access (`secretmanager.versions.get`) on the selected parent secrets. **Copy** additionally requires `secretmanager.versions.access` in the parent and permission to create secrets/add versions in the tenant. **Parent reference** setup checks metadata without reading secret values.

Before API or cloud-function deployment, the build operation checks the selected parent secrets and grants `roles/secretmanager.secretAccessor` on each one to:

```text
agoge-service@<tenant-project>.iam.gserviceaccount.com
```

The deployment account needs `secretmanager.secrets.getIamPolicy` and `secretmanager.secrets.setIamPolicy` on those secrets when a grant is required, plus metadata access for the version check. A secret-level `roles/secretmanager.admin` grant includes these permissions; a custom deployment role can be narrower. The runtime receives only secret-level read access. Existing IAM conditions, other bindings, and policy etags are preserved. See [Google Cloud's secret access guidance](https://cloud.google.com/secret-manager/docs/manage-access-to-secrets) and [Secret Manager roles](https://cloud.google.com/secret-manager/docs/access-control).

These checks run for full installs, updates, API-only deployments, and cloud-function-only deployments. Permission or version failures stop that deployment before the build starts. Frontend-only deployments and projects using only local keys do not require parent-secret IAM access. API provider keys are never written to frontend build files.

Deploy both the API and cloud functions when adopting this change. To return a shared key to local storage, choose **L** or **C**. Old local versions are not deleted by selecting **P**, and switching back to local does not automatically revoke previously granted IAM access; a parent-project administrator can revoke the no-longer-needed secret binding after all consumers have moved.

## Lab files storage

The **Lab files** tab in **Teachers → Manage Servers** uses one private bucket, `PARENT_PROJECT-shared-lab-files`, and one Firestore Native database, `agoge-lab-files`, in the shared project. Cloud Storage holds the file versions. Firestore tracks the catalog, current versions, and checkouts. Each site uses the `parent_project` set in [Shared hosting settings](#shared-hosting-settings), or its own project for a standalone installation.

Open **Admins → Project Settings → Shared Lab files** to see the shared project, bucket, and database for the current site. Select **Check connection** to test access from the site's deployed API. The message “Ask an Agoge administrator to configure the shared Lab files library for this site” appears when the API cannot read a valid `settings/storage` record in the shared catalog. This can happen if the database or record is missing or the site's API service account lacks access.

### Configure Lab files for a site

Use `setup.py` with a Google Cloud account authorized to provision the shared resources and grant access to the site. The Agoge Project settings card checks runtime access after enrollment.

1. Ensure the Cloud Firestore and Cloud Resource Manager APIs are enabled in the shared project. Enable the IAM Service Account Credentials API in each site project if needed.

   ```sh
   gcloud services enable firestore.googleapis.com cloudresourcemanager.googleapis.com --project=PARENT_PROJECT
   gcloud services enable iamcredentials.googleapis.com --project=SITE_PROJECT
   ```

2. Run `python setup.py`, select a site project, and choose **Server Images & Build Specs → Configure Lab Files Bucket**. The first run creates any missing shared resources in the selected site's configured region. An existing bucket must belong to the shared project and have uniform bucket-level access and public access prevention enabled.
3. Repeat **Configure Lab Files Bucket** for each site that should use the catalog. Setup adds the site's API service account and application origin while retaining access for previously connected sites.
4. Return to **Shared Lab files** and select **Check connection**. If the card is missing on a site running an older release, choose **Application Installation and Updates → Update Main Application Only** and deploy the frontend and API.
5. Check in a small file, then download the published version. For shared installations, verify the download and version history from a second connected site.

Setup grants `roles/storage.bucketViewer`, `roles/storage.objectCreator`, and `roles/storage.objectViewer` to `agoge-service@SITE_PROJECT.iam.gserviceaccount.com` on the shared bucket. It grants `roles/datastore.user` with an IAM condition scoped to the `agoge-lab-files` database. It also grants `roles/iam.serviceAccountTokenCreator` on the site service account to itself so the API can sign short-lived download URLs. The operator needs access to manage the shared project's bucket, catalog database and IAM bindings, and the site's service account IAM policy. [Firestore database permissions](https://cloud.google.com/firestore/native/docs/manage-databases#configure_per-database_access_permissions) · [Cloud Storage signed URLs](https://cloud.google.com/storage/docs/access-control/signed-urls)

Instructors at connected sites can download published files. The site that uploads a file manages its checkouts, check-ins, and restores. Other sites can make a separate catalog copy in the same shared bucket, with their site managing that copy. Keep published objects and their exact generations available for version history.

If you uploaded files during the per-site bucket preview, download the published versions you want to bring forward from `SITE_PROJECT-lab-files` and upload them through **Lab files** after connecting the site. Each upload starts a new shared version history. The setup operation preserves earlier preview objects and records in their original project.

### Troubleshoot stalled browser uploads

Select **Check connection** under **Admins → Project Settings → Shared Lab files** and review **Browser upload origin**. This checks the configured site origin against the bucket's upload policy. The browser sends the file directly to Cloud Storage over the uploader's network, so check that connection separately. If the origin check fails, run **Configure Lab Files Bucket** for the affected site.

For a repeated stall, use the browser's Network panel to check the Cloud Storage `OPTIONS` and `PUT` requests. An HTTP `308` indicates that the upload is incomplete. When Cloud Storage has saved bytes, its `Range` response header identifies the confirmed offset. A browser unable to read that header cannot determine where to resume. Share only the request method, status, whether the browser could read `Range`, and the error shown in Agoge. Keep the session URL private because it authorizes uploads. [Cloud Storage resumable uploads](https://cloud.google.com/storage/docs/performing-resumable-uploads)

### Optional administrator-published files

A shared-project administrator can also publish files by placing a `catalog.json` manifest in the shared bucket. Instructors at connected sites can download or copy these entries. Agoge reads this manifest automatically when available.

1. Upload each version at `files/<file-id>/versions/<version-id>`. Use a new version ID for each revision and keep every referenced object generation available.
2. Upload `catalog.json` at the root of the bucket after the referenced objects are available. The manifest can be up to 1 MiB. The file and version IDs use 32 lowercase hexadecimal characters. Fill in `size`, `crc32c`, and `generation` from the uploaded object's metadata. The size is in bytes, the CRC32C is a base64 string, and the generation is a decimal string. `current_version_id` selects the published version instructors see first. Accepted file types are `raspberry_pi_image`, `configuration`, and `other`. A Raspberry Pi image requires `board_model` and `architecture`.

   ```json
   {
     "files": [
       {
         "id": "e4bb3806d3644c01a39bd9b7de94eb89",
         "name": "Raspberry Pi trainer",
         "description": "SD card image for the telemetry trainer",
         "kind": "raspberry_pi_image",
         "board_model": "Raspberry Pi 5",
         "architecture": "arm64",
         "current_version_id": "ba9aebfc04a94933aa2357d1d8a35501",
         "versions": [
           {
             "id": "ba9aebfc04a94933aa2357d1d8a35501",
             "number": 1,
             "filename": "telemetry-pi5.img.xz",
             "size": 1004965888,
             "crc32c": "VuA4tg==",
             "change_note": "First release",
             "created_at": "2026-12-03T18:00:00Z",
             "object_name": "files/e4bb3806d3644c01a39bd9b7de94eb89/versions/ba9aebfc04a94933aa2357d1d8a35501",
             "generation": "1796320800000000"
           }
         ]
       }
     ]
   }
   ```

To disconnect a site from Lab files, remove its API account from the shared bucket IAM policy and the `agoge-lab-files` conditional Firestore IAM binding.
