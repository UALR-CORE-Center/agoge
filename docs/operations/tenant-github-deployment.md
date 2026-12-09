# Deploy an Agoge tenant from GitHub

Use **Actions → Deploy tenant → Run workflow** for an existing tenant. Choose the GitHub environment that identifies the destination project and select the ref to deploy. The workflow checks out the exact commit GitHub selected for the run so the GitHub deployment and Agoge records identify the same commit. [GitHub manual workflow runs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)

To deploy a published release, dispatch the workflow on its tag. The workflow uses the tag as the release designation when the optional `release_tag` input is blank. For example, replace `RELEASE_TAG` with the published tag and `GITHUB_ENVIRONMENT` with the target environment name.

```sh
gh workflow run deploy-tenant.yml --ref RELEASE_TAG -f environment=GITHUB_ENVIRONMENT
```

To designate a release from a branch dispatch, set the `release_tag` input to a published release pointing to the exact selected commit. Release tags must contain the workflow and the `deploy-tenant` setup command. Use the original deployment procedure for earlier releases.

Setup updates the API, frontend, and Pub/Sub function, checks shared routing,
and records the deployment version and Git commit in the child project and the
hub registry. For an untagged commit, the hub shows its short Git SHA and the
Git commit date. **Merged** identifies a merge commit. **Committed** identifies
a single-parent commit. The deployment date records when setup ran.
[Review deployed versions](shared-server-manager.md#track-child-site-releases)

## Configure a GitHub environment

Create one protected GitHub environment per tenant and set these environment variables. Restrict deployment refs and configure required reviewers for production projects as appropriate. [GitHub deployment environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)

| Variable | Value |
| --- | --- |
| `AGOGE_TENANT_PROJECT` | Existing child GCP project ID |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | Full Google Cloud Workload Identity Federation provider resource name |
| `GCP_SERVICE_ACCOUNT` | Email of the deployment service account the workflow impersonates |
| `AGOGE_SHARED_SERVICES_PROJECT` | Optional hub project ID for deployments using a hub other than `agoge-shared-resources` |

Configure Workload Identity Federation to trust this GitHub repository and its deployment environment. Grant the federated principal permission to impersonate the deployment service account. Use the repository and environment in the provider's attribute condition so workflows from unrelated repositories or environments cannot assume the identity. [Google Cloud deployment federation](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines)

Give the service account the permissions required by the existing tenant update. It needs access to the child's deployment and Firestore resources, including Cloud Build, Cloud Run, Cloud Functions, Scheduler, and the relevant service account and project IAM policies. It also needs access to the shared project's tenant registry, shared routing, and any parent-hosted API secret policies the update configures. Configure the child's Firebase settings and shared routing in setup before the first GitHub deployment. [Shared project setup](shared-project-setup.md)

GitHub makes manual deployment available after the workflow reaches the default branch. Each run updates one tenant and serializes deployment runs for that GitHub environment.
