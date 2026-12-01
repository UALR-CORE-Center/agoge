# Offline functional tests

Run these scenarios before deploying backend changes, from the repository root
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
- Only `--suite guacamole-tls` supports `--live` today. The default runner and
  solo/community suites remain offline; `tools.debug_lab` is still available
  for real community VM lifecycle testing in its dedicated test project.

Live mode returns a nonzero exit code if project validation, the scenario,
or cleanup fails. No certificate material or credential tokens are printed.
