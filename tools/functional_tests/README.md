# Functional tests

Run the offline scenarios before deploying backend changes, from the repository root
using the same virtual environment as setup:

```powershell
.\venv\Scripts\python.exe -m tools.functional_tests
```

The default runs community, solo, and Guacamole TLS scenarios. Use
`--suite community`, `--suite solo`, or `--suite guacamole-tls` to focus on one,
`--verbose` to show scenario names, or `--list` to show the selected files.

For just the certificate tests on macOS/Linux, using your setup virtualenv:

```sh
./.venv/bin/python -m tools.functional_tests --suite guacamole-tls --verbose
```

Use `./venv/bin/python` if your environment is named `venv`, or
`.\venv\Scripts\python.exe` on Windows.

Every suite also checks API readiness with Cloud Run's internal Host header,
host validation on application routes, and deployment output streaming. These
checks catch startup-probe regressions and hidden subprocess errors locally.

These scenarios execute the application lifecycle and Guacamole configuration
code with in-memory database/cloud services and a local Guacamole transport
fake. They require no account, GCP credentials, remote peer, running VM, or
deployment. A failing scenario returns a nonzero exit code.

The community checks cover one Unit-owned Guacamole proxy, two student
workouts, individual connection permissions, build parking, first-student
start, last-student stop, and resource deletion. The solo scenario covers its
private Guacamole proxy, JDBC authentication, build, stop, start, and deletion.
The community suite also checks the generated startup configuration, signing
key lifecycle, proxy service account permissions, and DHCP lease reuse after
short-lived connection permissions expire.

The Guacamole TLS suite exercises scheduled renewal, certificate/name/key
validation, publishing and reading the active Secret Manager version, lease and
retry behavior, proxy startup, tenant enrollment, migration, and image setup.
A renewal-to-proxy regression uses a generated certificate and verifies that the
proxy reads the exact renewed bundle from the active version. Cloud APIs,
Certbot/DNS issuance and Nginx operations are mocked or use local fixtures, so
no credentials or live certificate renewal are needed. The native atomic
certificate-path exchange requires Linux; that guest filesystem test is
skipped on other platforms rather than reporting a false failure.

The fake provider completes operations immediately. These tests catch
application behavior errors; guest startup scripts, IAM, firewall reachability,
and GCP operation timing require the real-cloud debug workflow. To validate the
shared community VMs against GCP, use the prompted
[`tools.debug_lab student-lifecycle`](../debug_lab/README.md) command.

## Live Guacamole TLS integration (development projects)

Run the certificate renewal code directly on your workstation against real
Cloud Storage and Secret Manager APIs. This mode does **not** require an
Agoge deployment, a running VM, or access to the shared production certificate.

From the repository root, using your Python 3.12 environment:

```sh
gcloud auth application-default print-access-token >/dev/null
./.venv312/bin/python -m tools.functional_tests --live \
  --project test-dev-787001 --suite guacamole-tls --verbose
```

Use `gcloud auth application-default login` if the first command fails.
Substitute the desired **development** project ID and your virtualenv's Python.

- The selected project must be active and have Resource Manager label
  `env=dev` (the label assigned by Agoge's development project setup).
  Production, unlabeled, inactive and mismatched projects are refused.
  Check an existing project's label with
  `gcloud projects describe PROJECT_ID --format='value(labels.env)'`.
- The operator's ADC must have permission to read the selected project's
  Resource Manager metadata and create/read/update/delete temporary
  Cloud Storage buckets and objects, and Secret Manager secrets and versions.
  Those APIs must already be enabled. The runner does not change IAM or
  enable services. The disposable bucket is in `us-central1`.
- The test creates a uniquely named private bucket and a uniquely named
  staging secret. It exercises the real issuer's lease and archive persistence,
  initial publication, subsequent rotation, active/previous aliases,
  unchanged renewal, and rejection of a mismatched certificate/key pair.
  It allows bounded time for Secret Manager alias propagation.
- It substitutes locally generated certificates for Certbot issuance, using
  a reserved test domain. It makes no ACME requests, does not modify DNS,
  and does not deploy functions, create VMs or touch existing TLS resources.
  Actual Let's Encrypt issuance and installation on running guests remain
  separate acceptance checks.
- The runner deletes only the resources created for that invocation, even
  when a test fails. It reports cleanup failures and the exact resource names;
  the selected project's storage retention/soft-delete policies still apply.
  A process kill or ambiguous creation timeout may require manual cleanup.
- The default runner stays offline; explicitly select one suite with
  `--live`. The solo and community live build modes are described below.

Live mode returns a nonzero exit code if project validation, the scenario,
or cleanup fails. No certificate material or credential tokens are printed.

## Live lab lifecycle tests (community and solo)

These are **real, potentially lengthy and billable** GCP integration tests.
They run the local API and Cloud Function workers synchronously using ADC,
rather than deploying the code or using the currently deployed application
worker. They require an initialized development project with `env=dev`,
an authorized instructor, working Agoge server images and configuration,
Compute/Firestore/Secret Manager and configured shared-resource permissions,
and sufficient quota. They do not enable APIs, modify roles, or install Agoge.

Each live build uses a separate JSON profile with an explicit project matching
`--project`, a catalog template name or ID, and instructor email. Use small, reviewed
test-only catalog templates, not a production course or a complex existing lab.
Set `template` to the exact display name from the lab catalog (case-sensitive),
for example `"template": "Test Guac"`, or keep the existing document ID.
An exact ID takes precedence; ambiguous names require the document ID.
The runner creates a new Unit marked `test: true`, not a replacement for an
existing Unit. It uses the normal application cloud operation wait limits,
prints progress and total elapsed time, and runs the stages without requesting
interactive confirmations. A build can take multiple minutes, especially
when images are large or a zone is at capacity; the full lifecycle can take
considerably longer than the offline tests. There is no additional short
test-runner timeout.

### Community

Copy and edit the existing [two-student profile](../../docs/examples/local-backend-debug/two-student-profile.example.json):

```sh
mkdir -p .local/debug-lab
cp docs/examples/local-backend-debug/two-student-profile.example.json .local/debug-lab/community-functional.json
./.venv312/bin/python -m tools.functional_tests --live --project test-dev-787001 --suite community --profile .local/debug-lab/community-functional.json --verbose
```

Set the profile's project, instructor, and remote peer to the actual test
environment. Use an enabled, authorized and unassigned **test** peer. The
template must have one shared managed WireGuard gateway and one student VM;
the application creates the shared Guacamole proxy. The peer hardware does
not need to be online: the test checks only infrastructure lifecycle, not
remote connectivity. The lab capacity and student email list must be exactly
two. It verifies the initial parked shared VMs, both student claims, first
and second student starts, first and final student stops, actual VM and
Firestore states, and deletion with lease release.

### Solo

Copy and edit the [solo profile](../../docs/examples/local-backend-debug/solo-functional-profile.example.json):

```sh
mkdir -p .local/debug-lab
cp docs/examples/local-backend-debug/solo-functional-profile.example.json .local/debug-lab/solo-functional.json
./.venv312/bin/python -m tools.functional_tests --live --project test-dev-787001 --suite solo --profile .local/debug-lab/solo-functional.json --verbose
```

Set `template` to a reviewed, simple solo catalog spec already in the selected
project: one ordinary VM, one NIC and a network. The disposable test copy
disables external NAT, direct-connect access, and any reserved public IP
on the student VM, preserving its internal address, network and subnet.
The separate Guacamole proxy remains available. Templates with multiple
NICs or IP aliases are not supported. Standard
Agoge-generated lab firewall rules are supported. On the disposable template
copy, the Guacamole proxy entry rule is narrowed to HTTPS and never targets
the student VM. The stored catalog template is unchanged. Custom rules that do
not match that standard configuration, scripts, cloud identities, nested targets,
and remote equipment are not accepted by this simple lifecycle test.
The test allocates one synthetic student by default and disables the student
VM service account on the test-only copy of the spec. It verifies the private
workout VM and its Guacamole proxy, checks Firestore and actual Compute
states for build, stop and restart, then deletes the test Unit and verifies
the captured VMs are absent. A solo Unit does not allocate shared resources
by itself; the workout claim drives provisioning.

A failed or interrupted scenario attempts cleanup only for the newly created
test Unit (never other test labs); if cleanup fails, the printed IDs identify
the retained test resources. Ordinary lab provisioning can also create
its uniquely named DNS records in the project's configured shared DNS
project. A hard process termination can interrupt cleanup.

### Full live test logs

Every live invocation automatically writes its combined terminal output
(stdout and stderr, including worker and subprocess diagnostic messages) to a
uniquely named private temporary log file. The path is printed before the run
starts and again when it finishes. The output continues streaming to the
terminal as before; the file is retained on success, failure, or interruption.
Use the printed path with `less` or `tail -f` to inspect the complete log without
depending on terminal scrollback. Logs can contain project and lab details;
review them before sharing. Offline tests and `--list` do not create logs.

Local builds may wait up to 600 seconds for an accepted Compute create operation
instead of the deployed worker's 150-second limit. The same operation is awaited;
the runner does not submit a duplicate VM creation or bypass a provider error.

The three live suites are invoked separately; `--suite all` is offline only.
The legacy interactive `tools.debug_lab` CLI is still pinned to its original
test project. Live functional build mode validates the explicitly selected
development project before loading the backend.
