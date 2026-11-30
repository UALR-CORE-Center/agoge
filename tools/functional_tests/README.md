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
