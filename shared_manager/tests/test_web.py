from unittest.mock import Mock, patch

import pytest
from google.auth.exceptions import TransportError

from shared_manager import main
from shared_manager.lifecycle import LifecycleConflict

ORIGIN = "https://agoge-shared-manager-123.us-central1.run.app"
ENTRY = "https://app.example.org"
AUDIENCE = "/projects/123/locations/us-central1/services/agoge-shared-manager"
ASSERTION = {"X-Goog-IAP-JWT-Assertion": "signed"}
FORM = {**ASSERTION, "Origin": ORIGIN}
PATH = "/_shared/servers/wireguard/checkout"
SERVERS = "/_shared/servers"
CATALOG = "/_shared/catalog"


def record(key="wireguard", **overrides):
    return {
        "key": key, "name": "WireGuard hub" if key == "wireguard" else "MQTT broker",
        "instance": "test-vm", "zone": "us-central1-a", "project": "central",
        "configured": True, "vm_status": "RUNNING", "owner": "", "mine": False,
        "revision": 2, "checked_out_at": None, "last_checkin_by": "",
        **overrides,
    }


@pytest.fixture
def setup(monkeypatch):
    for key, value in {
        "AGOGE_SHARED_PROJECT": "central", "AGOGE_IAP_AUDIENCE": AUDIENCE,
        "AGOGE_PUBLIC_ORIGIN": ORIGIN, "AGOGE_APP_ORIGIN": ENTRY,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(main, "runtime_project", lambda: "central")
    manager = Mock()
    manager.list_servers.return_value = [record("mqtt"), record()]
    manager.list_site_releases.return_value = []
    monkeypatch.setattr(main.SharedServers, "from_env", lambda: manager)
    monkeypatch.setattr(main, "TenantDashboard", Mock())
    main.TenantDashboard.return_value.list_sites.return_value = []
    monkeypatch.setattr(main, "CatalogDistribution", Mock())
    main.CatalogDistribution.return_value.options.return_value = {
        "sites": [{"id": "tenant-example", "name": "Example"}],
        "images": [{"id": "shared-image", "name": "Shared image"}],
        "labs": [{"id": "shared-lab", "name": "Shared lab"}],
    }
    return manager


@pytest.fixture
def web(setup, monkeypatch):
    verifier = Mock(return_value={"sub": "id-1", "email": "user@example.org", "iss": main.IAP_ISSUER})
    monkeypatch.setattr(main.id_token, "verify_token", verifier)
    app = main.create_app()
    app.config.update(TESTING=True)
    return app.test_client(), setup, verifier


def test_manager_rejects_all_requests_to_tenant_or_unknown_hosts(web):
    client, manager, _ = web
    page = client.get("/?next=https://evil.example", base_url=ENTRY)
    assert page.status_code == 404
    assert "Location" not in page.headers
    assert client.get("/_shared/servers/wireguard/release", base_url=ENTRY, headers=ASSERTION).status_code == 404
    assert client.post(PATH, base_url=ENTRY, headers=FORM, data={"revision": 2}).status_code == 404
    assert client.get("/", base_url="https://attacker.example", headers={
        **ASSERTION, "X-Forwarded-Host": ORIGIN.split("//")[1],
    }).status_code == 404
    manager.list_servers.assert_not_called()
    manager.list_site_releases.assert_not_called()
    manager.checkout.assert_not_called()


def test_physical_lab_registration_uses_iap_and_same_origin(setup, monkeypatch):
    monkeypatch.setenv("AGOGE_HUB_TENANTS",
                       '{"tenant-example":"agoge-service@tenant-example.iam.gserviceaccount.com"}')
    monkeypatch.setattr(main.id_token, "verify_token",
                        Mock(return_value={"sub": "id-1", "email": "admin@example.org", "iss": main.IAP_ISSUER}))
    registry = Mock()
    registry.list_labs.return_value = []
    monkeypatch.setattr(main, "PhysicalLabs", Mock(return_value=registry))
    client = main.create_app().test_client()
    path = "/_shared/physical-labs"
    assert "Register a physical lab" in client.get(path, base_url=ORIGIN, headers=ASSERTION).text
    fields = {"kit_id": "remote-lab", "name": "Remote lab", "physical_key": "public-key",
              "equipment_subnet": "192.168.50.0/24", "access": "selected", "mode": "create",
              "projects": "tenant-example", "enabled": "yes", "mqtt_topic_id": "90001"}
    assert client.post(path, base_url=ORIGIN, headers=ASSERTION, data=fields).status_code == 403
    registry.save.assert_not_called()
    assert client.post(path, base_url=ORIGIN, headers=FORM, data=fields).status_code == 303
    registry.save.assert_called_once_with("remote-lab", name="Remote lab", physical_key="public-key",
                                          equipment_subnet="192.168.50.0/24", projects=["tenant-example"],
                                          enabled=True, create_only=True, mqtt_topic_id="90001")

    registry.list_labs.return_value = [{
        'kit_id': 'telemetry', 'name': 'Telemetry Lab', 'enabled': True, 'mqtt_topic_id': '90001',
        'physical_key': None, 'port': None, 'equipment_subnet': None, 'projects': None,
    }]
    page = client.get(path, base_url=ORIGIN, headers=ASSERTION)
    assert '<dt>MQTT topic ID</dt><dd>90001</dd>' in page.text
    assert 'value="90001" readonly' in page.text
    assert 'None/UDP' not in page.text


def test_dashboard_checks_signed_identity_for_exact_service_and_displays_two_targets(web):
    client, manager, verifier = web
    page = client.get(SERVERS, base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200
    for text in ("Shared servers", "MQTT broker", "WireGuard hub", "Check out WireGuard hub"):
        assert text in page.text
    assert "gcloud compute ssh" not in page.text
    manager.list_servers.assert_called_once_with("id-1")
    assert verifier.call_args.kwargs == {"audience": AUDIENCE, "certs_url": main.IAP_CERTS_URL}
    assert page.headers["Referrer-Policy"] == "same-origin"
    assert page.headers["Cache-Control"] == "no-store"


def test_plain_headers_wrong_issuer_or_failed_signature_do_not_authenticate(web):
    client, manager, verifier = web
    assert client.get("/", base_url=ORIGIN, headers={"X-Goog-Authenticated-User-Email": "admin"}).status_code == 403
    for change in ({"iss": "another-issuer"}, {"sub": ""}, {"email": ""}):
        verifier.return_value = {"sub": "id-1", "email": "ok@example.org", "iss": main.IAP_ISSUER, **change}
        assert client.get("/", base_url=ORIGIN, headers=ASSERTION).status_code == 403
    verifier.side_effect = ValueError("bad signature or audience")
    assert client.get("/", base_url=ORIGIN, headers=ASSERTION).status_code == 403
    verifier.side_effect = TransportError("key service unavailable")
    assert client.get("/", base_url=ORIGIN, headers=ASSERTION).status_code == 503
    manager.list_servers.assert_not_called()
    manager.list_site_releases.assert_not_called()


def test_own_checkout_exposes_iap_command_and_external_shell_link(web):
    client, manager, _ = web
    manager.list_servers.return_value = [record(mine=True, owner="user@example.org")]
    page = client.get(SERVERS, base_url=ORIGIN, headers=ASSERTION)
    assert "Checked out by you" in page.text
    assert "gcloud compute ssh test-vm --tunnel-through-iap --project=central --zone=us-central1-a" in page.text
    assert "Check in WireGuard hub" in page.text
    manager.list_servers.return_value = [record(owner="other@example.org")]
    assert "gcloud compute ssh" not in client.get(SERVERS, base_url=ORIGIN, headers=ASSERTION).text


def test_form_rejects_cross_origin_missing_null_and_unexpected_fields(web):
    client, manager, _ = web
    for origin in (None, "null", ENTRY, "https://evil.example"):
        headers = {**ASSERTION, **({"Origin": origin} if origin is not None else {})}
        assert client.post(PATH, base_url=ORIGIN, headers=headers, data={"revision": "2"}).status_code == 403
    for bad in ({}, {"revision": "-1"}, {"revision": "abc"}, {"revision": ["2", "3"]},
                {"revision": "2", "project": "tenant"}):
        assert client.post(PATH, base_url=ORIGIN, headers=FORM, data=bad).status_code == 400
    assert client.post(PATH, base_url=ORIGIN, headers=FORM, json={"revision": 2}).status_code == 400
    assert client.post("/_shared/servers/tenant/checkout", base_url=ORIGIN, headers=FORM).status_code == 404
    assert client.post("/_shared/servers/wireguard/delete", base_url=ORIGIN, headers=FORM).status_code == 404
    manager.checkout.assert_not_called()


def test_checkout_redirects_and_uses_only_verified_actor(web):
    client, manager, _ = web
    result = client.post(PATH, base_url=ORIGIN, data={"revision": 2}, headers={
        **FORM, "X-Goog-Authenticated-User-Email": "spoofed@example.com",
    })
    assert result.status_code == 303 and result.location == f"{SERVERS}#wireguard"
    manager.checkout.assert_called_once_with("wireguard", "id-1", "user@example.org", 2)
    manager.checkout.side_effect = LifecycleConflict("stale")
    assert client.post(PATH, base_url=ORIGIN, data={"revision": 2}, headers=FORM).status_code == 409


def test_release_confirmation_is_bound_to_revision_and_allows_stopped_owner_checkin(web):
    client, manager, _ = web
    target = "/_shared/servers/wireguard/release"
    manager.list_servers.return_value = [record(owner="old@example.org", revision=4)]
    page = client.get(target, base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200 and "old@example.org" in page.text and 'value="4"' in page.text
    manager.release.assert_not_called()
    assert client.post(target, base_url=ORIGIN, data={"revision": 4}, headers=FORM).status_code == 400
    assert client.post(target, base_url=ORIGIN, data={"revision": 4, "confirm": "release"}, headers=FORM).status_code == 303
    manager.release.assert_called_once_with("wireguard", "id-1", "user@example.org", 4)
    manager.list_servers.return_value = [record(mine=True, owner="user@example.org", vm_status="TERMINATED")]
    page = client.get(SERVERS, base_url=ORIGIN, headers=ASSERTION)
    assert "Check in WireGuard hub" in page.text and "gcloud compute ssh" not in page.text
    assert client.get(target, base_url=ORIGIN, headers=ASSERTION).status_code == 409


def test_service_fails_closed_if_project_origin_or_audience_is_wrong(setup, monkeypatch):
    with patch.object(main, "runtime_project", return_value="tenant"):
        with pytest.raises(RuntimeError, match="shared project"):
            main.create_app()
    monkeypatch.setenv("AGOGE_PUBLIC_ORIGIN", ENTRY + ":443")
    with pytest.raises(RuntimeError, match="separate origins"):
        main.create_app()
    monkeypatch.setenv("AGOGE_PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setenv("AGOGE_IAP_AUDIENCE", "")
    with pytest.raises(RuntimeError, match="audience"):
        main.create_app()


def test_child_dashboard_renders_usage_and_issues(web):
    client, manager, _ = web
    main.TenantDashboard.return_value.list_sites.return_value = [{
        "project": "tenant-example", "name": "Example", "url": ENTRY + "/example/",
        "status": "Ready", "version": "1.2.3", "deployed_labs": 4, "estimated_cost_usd": 3.25,
        "runtime_hours": 8, "priced_runtime_hours": 5, "admin_email": "tenant-admin@example.org",
        "quota_hold": True, "active_incidents": 1, "quota_incidents": 1, "incidents": [
            {"category": "Quota", "status": "Open", "occurred_at": None},
        ],
        "unavailable": [],
    }]
    page = client.get("/", base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200
    for text in ("Child sites", "Manage servers", "Distribute content", "1.2.3", "$3.25",
                 "5.0 hours", "tenant-admin@example.org", "Quota hold", "Quota · Open"):
        assert text in page.text
    manager.list_servers.assert_not_called()


def test_catalog_distribution_requires_authenticated_same_origin_selection(web):
    client, _, _ = web
    distribution = main.CatalogDistribution.return_value
    page = client.get(CATALOG, base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200 and "Shared image" in page.text and "Shared lab" in page.text
    selection = {"site": "tenant-example", "image": "shared-image", "lab": "shared-lab"}
    assert client.post(CATALOG, base_url=ORIGIN, headers=ASSERTION, data=selection).status_code == 403
    assert client.post(CATALOG, base_url=ORIGIN, headers=FORM, data={"site": "tenant-example"}).status_code == 400
    distribution.copy.assert_not_called()
    distribution.copy.return_value = {"images": 1, "labs": 1, "unchanged": 0}
    result = client.post(CATALOG, base_url=ORIGIN, headers=FORM, data=selection)
    assert result.status_code == 200 and "Distribution complete" in result.text
    distribution.copy.assert_called_once_with("tenant-example", image_ids=["shared-image"], lab_ids=["shared-lab"])


def test_agoge_favicon_loads_its_embedded_emblem(web):
    client, _, _ = web
    page = client.get("/", base_url=ORIGIN, headers=ASSERTION)
    icon_path = "/_shared/static/agoge-tab-icon.svg"
    assert f'href="{icon_path}"' in page.text
    assert "img-src 'self';" in page.headers["Content-Security-Policy"]

    icon = client.get(icon_path, base_url=ORIGIN, headers=ASSERTION)
    assert icon.status_code == 200
    assert icon.mimetype == "image/svg+xml"
    assert b"data:image/png;base64," in icon.data
    assert "img-src data:;" in icon.headers["Content-Security-Policy"]


def test_google_verifier_requires_a_signed_iap_token_for_this_service():
    import json
    import time

    from google.auth import crypt, jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private_key = ec.generate_private_key(ec.SECP256R1())
    pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    transport = Mock(return_value=Mock(status=200, data=json.dumps({"test-key": pem}).encode()))
    now = int(time.time())
    claims = {"iss": main.IAP_ISSUER, "sub": "id-1", "email": "user@example.org",
              "iat": now - 10, "exp": now + 120, "aud": AUDIENCE}

    def sign(payload, key=private_key):
        return jwt.encode(crypt.ES256Signer(key, key_id="test-key"), payload)

    assert main.signed_identity(sign(claims), AUDIENCE, transport) == ("id-1", "user@example.org")
    for token in (
        sign({**claims, "aud": "/projects/123/locations/us-central1/services/tenant"}),
        sign({**claims, "exp": now - 1}),
        sign(claims, key=ec.generate_private_key(ec.SECP256R1())),
    ):
        with pytest.raises((ValueError, main.auth_errors.GoogleAuthError)):
            main.signed_identity(token, AUDIENCE, transport)


def test_servers_displays_active_assignments_and_withholds_wireguard_maintenance(web):
    client, manager, _ = web
    hub = {'busy': True, 'connected': 1, 'public_key': 'hub-public-key', 'refreshed_at': 1700000000,
           'links': [{'project': 'campus-test', 'unit_id': 'unit-42', 'kit_id': '<physical-1>',
                      'port': 52011, 'status': 'Connected', 'expires': 1700009000,
                      'cloud_handshake': 1700000000, 'physical_handshake': 1699999900}]}
    manager.list_servers.return_value = [record('mqtt'), record(hub=hub)]
    page = client.get(SERVERS, base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200
    for label in ('1 connected · 1 assigned', 'campus-test', 'unit-42', '&lt;physical-1&gt;', 'UDP 52011',
                  '2023-11-14 22:13 UTC', 'hub-public-key', 'Check out MQTT broker', 'Maintenance checkout'):
        assert label in page.text
    assert 'Check out WireGuard hub' not in page.text
    assert '<physical-1>' not in page.text


def test_servers_explains_automatic_power_and_displays_setup_key_when_idle(web):
    client, manager, _ = web
    manager.list_servers.return_value = [record(hub={'links': [], 'connected': 0, 'public_key': 'first-key'})]
    page = client.get(SERVERS, base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200
    assert 'first-key' in page.text and 'No community labs' in page.text
    assert 'Check out WireGuard hub' in page.text


def test_all_sites_show_release_labels_with_commit_only_in_disclosure(web):
    from datetime import date, datetime, timezone

    client, manager, _ = web
    manager.list_site_releases.return_value = [
        {'site': 'Campus <test>', 'project': 'campus-1', 'release': 'Spring 2027', 'source': 'Release line',
         'commit': 'a' * 40, 'deployed_at': datetime(2026, 12, 9, 17, tzinfo=timezone.utc)},
        {'site': 'Second campus', 'project': 'campus-2', 'release': 'v2027.1.0', 'source': 'Exact Git tag',
         'commit': '', 'deployed_at': None},
        {'site': 'Third campus', 'project': 'campus-3', 'release': '', 'source': '',
         'commit': '', 'deployed_at': None},
        {'site': 'Fourth campus', 'project': 'campus-4', 'release': '', 'source': '',
         'commit': 'b' * 40, 'deployed_at': None, 'git_date': date(2026, 12, 8), 'git_date_label': 'Merged'},
    ]
    page = client.get('/', base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200
    for label in ('Site releases', '4 sites', 'Campus &lt;test&gt;', 'campus-1', 'Spring 2027', 'Release line',
                  '2026-12-09 17:00 UTC', 'Second campus', 'v2027.1.0', 'Exact Git tag', 'Third campus',
                  'Release unknown', 'Date unavailable', 'Fourth campus', 'b' * 12, 'Git revision',
                  'Merged 2026-12-08 UTC'):
        assert label in page.text
    assert page.text.count('a' * 40) == 1
    details = page.text.split('<details><summary>Git commit', 1)[1].split('</details>', 1)[0]
    assert 'a' * 40 in details
    assert '<details open' not in page.text


def test_site_release_outage_keeps_server_maintenance_and_links_available(web):
    from google.api_core.exceptions import PermissionDenied

    client, manager, _ = web
    manager.list_site_releases.side_effect = PermissionDenied('private database error')
    manager.list_servers.return_value = [record(hub={'links': [], 'connected': 0})]
    page = client.get('/', base_url=ORIGIN, headers=ASSERTION)
    assert page.status_code == 200
    assert 'Site releases are unavailable' in page.text and 'private database error' not in page.text
    servers = client.get(SERVERS, base_url=ORIGIN, headers=ASSERTION)
    assert servers.status_code == 200
    assert 'Check out WireGuard hub' in servers.text and 'Community lab connections' in servers.text
