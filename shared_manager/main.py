"""Agoge shared-server administration, behind Cloud Run Identity-Aware Proxy."""

import os
import json
import re
import shlex
from datetime import datetime, timezone
from urllib.parse import urlsplit

import cachecontrol
import requests
from flask import Flask, abort, g, redirect, render_template, request, url_for
from google.api_core.exceptions import GoogleAPIError
from google.auth import exceptions as auth_errors
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from googleapiclient.errors import HttpError

from .distribution import CatalogDistribution, DistributionError
from .lifecycle import LifecycleConflict, SERVER_NAMES, SharedServers
from .hub_config import validate_sites
from .physical_labs import LabConflict, PhysicalLabs, parse_tenants
from .tenant_dashboard import TenantDashboard

IAP_CERTS_URL = "https://www.gstatic.com/iap/verify/public_key"
IAP_ISSUER = "https://cloud.google.com/iap"
ACTIONS = ("checkout", "checkin", "release")
VM_STATUS = {
    "RUNNING": "Running",
    "TERMINATED": "Stopped",
    "MISSING": "VM missing",
    "UNAVAILABLE": "Status unavailable",
    "UNVERIFIED": "Unverified hub",
    "NOT_CONFIGURED": "Setup required",
    "REPLACED": "Instance replaced",
}


def runtime_project():
    # Cloud Run's metadata server supplies the actual resource project.
    # Never select the project from request headers or browser fields.
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(
            "http://metadata.google.internal/computeMetadata/v1/project/project-id",
            headers={"Metadata-Flavor": "Google"}, timeout=4, allow_redirects=False,
        )
        response.raise_for_status()
        if response.status_code != 200 or response.headers.get("Metadata-Flavor") != "Google":
            raise RuntimeError("Cannot verify the Cloud Run project.")
        return response.text.strip()


def signed_identity(assertion, audience, transport):
    claims = id_token.verify_token(assertion, transport, audience=audience, certs_url=IAP_CERTS_URL)
    if claims.get("iss") != IAP_ISSUER:
        raise ValueError("Invalid IAP issuer.")
    subject, email = claims.get("sub"), claims.get("email")
    if not all(isinstance(value, str) and value.strip() for value in (subject, email)):
        raise ValueError("Missing IAP administrator identity.")
    return subject, email


def configured_origin(name):
    origin = os.environ.get(name, "").strip().rstrip("/")
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or
            parsed.query or parsed.fragment or parsed.path):
        raise RuntimeError(f"Configure a dedicated HTTPS origin for {name}.")
    # Browsers serialize HTTPS without its default port in the Origin header.
    if parsed.port == 443:
        return "https://" + parsed.netloc.lower().rsplit(":", 1)[0]
    return "https://" + parsed.netloc.lower()


def create_app():
    project = os.environ.get("AGOGE_SHARED_PROJECT", "").strip()
    audience = os.environ.get("AGOGE_IAP_AUDIENCE", "").strip()
    origin = configured_origin("AGOGE_PUBLIC_ORIGIN")
    app_origin = configured_origin("AGOGE_APP_ORIGIN")
    if origin == app_origin:
        raise RuntimeError("Use separate origins for shared administration and the tenant application.")
    if not project or runtime_project() != project:
        raise RuntimeError("The shared manager must run in the configured shared project.")
    if not re.fullmatch(r"/projects/[0-9]+/locations/[a-z0-9-]+/services/agoge-shared-manager", audience):
        raise RuntimeError("Configure the signed IAP audience for the shared manager.")

    app = Flask(__name__, static_url_path="/_shared/static")
    app.config["MAX_CONTENT_LENGTH"] = 16384
    # Cache public signing keys according to Google's HTTP cache headers.
    transport = Request(cachecontrol.CacheControl(requests.Session()))
    manager = SharedServers.from_env()
    tenants = TenantDashboard(project, app_origin)
    distribution = CatalogDistribution(
        project, allowed_sites=frozenset(os.environ.get("AGOGE_CATALOG_CHILDREN", "").split()),
    )
    lab_tenants = parse_tenants(os.environ.get("AGOGE_HUB_TENANTS"))
    legacy_labs = validate_sites(json.loads(os.environ.get("AGOGE_HUB_SITES") or "[]"))

    @app.before_request
    def authorize():
        # The manager accepts its dedicated origin, which may be a branded
        # hostname. Tenant JavaScript must stay outside that origin.
        if request.host.lower() != urlsplit(origin).netloc:
            abort(404)
        assertion = request.headers.get("X-Goog-IAP-JWT-Assertion")
        if not assertion:
            abort(403)
        try:
            g.subject, g.email = signed_identity(assertion, audience, transport)
        except auth_errors.TransportError:
            abort(503)
        except (auth_errors.GoogleAuthError, ValueError, KeyError, TypeError):
            abort(403)
        # Require the browser-set Origin on every mutation. Reject missing/null
        # origins and never infer the trusted origin from the incoming Host.
        if request.method == "POST" and request.headers.get("Origin") != origin:
            abort(403)

    @app.after_request
    def response_headers(response):
        response.headers["Cache-Control"] = "no-store"
        # The Agoge favicon embeds its emblem as a PNG data URI.
        image_sources = "data:" if request.endpoint == "static" and request.view_args == {
            "filename": "agoge-tab-icon.svg",
        } else "'self'"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'none'; style-src 'self'; img-src {image_sources}; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.template_filter("utc_time")
    def format_time(value):
        if not value:
            return ""
        if isinstance(value, (int, float)):
            try:
                value = datetime.fromtimestamp(value, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                return "Invalid timestamp"
        return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    @app.template_global()
    def ssh_command(server):
        return shlex.join([
            "gcloud", "compute", "ssh", server["instance"], "--tunnel-through-iap",
            f"--project={server['project']}", f"--zone={server['zone']}",
        ])

    @app.get("/")
    def dashboard():
        try:
            sites = tenants.list_sites()
        except (HttpError, GoogleAPIError, auth_errors.GoogleAuthError, requests.RequestException) as exc:
            app.logger.warning("Child site inventory unavailable (%s).", type(exc).__name__)
            sites = None
        try:
            site_releases = manager.list_site_releases()
        except (GoogleAPIError, auth_errors.GoogleAuthError, OSError, requests.RequestException) as exc:
            app.logger.warning("Site releases unavailable (%s).", type(exc).__name__)
            site_releases = None
        return render_template(
            "dashboard.html", sites=sites, site_releases=site_releases, project=project,
            releases_by_project={release["project"]: release for release in (site_releases or [])},
        )

    @app.get("/_shared/servers")
    def servers():
        servers = manager.list_servers(g.subject)
        hub = next((server.get("hub") for server in servers if server["key"] == "wireguard"), None)
        return render_template(
            "servers.html", servers=servers, hub=hub,
            project=project, vm_status=VM_STATUS,
        )

    @app.get("/_shared/catalog")
    def catalog():
        return render_template("catalog.html", **distribution.options())

    @app.get("/_shared/physical-labs")
    def physical_labs():
        records = PhysicalLabs(project, lab_tenants, legacy_labs).list_labs() if lab_tenants else []
        return render_template("physical_labs.html", labs=records, tenants=lab_tenants)

    @app.post("/_shared/physical-labs")
    def save_physical_lab():
        if not lab_tenants or request.mimetype != "application/x-www-form-urlencoded":
            abort(400)
        required = {"kit_id", "name", "physical_key", "equipment_subnet", "access", "mode"}
        if (set(request.form) - (required | {"projects", "enabled", "mqtt_topic_id"})
                or any(len(request.form.getlist(key)) != 1 for key in required)
                or request.form["mode"] not in {"create", "edit"}
                or request.form["access"] not in {"all", "selected"}
                or len(request.form.getlist("mqtt_topic_id")) > 1
                or request.form.getlist("enabled") not in ([], ["yes"])):
            abort(400)
        try:
            PhysicalLabs(project, lab_tenants, legacy_labs).save(
                request.form["kit_id"], name=request.form["name"],
                physical_key=request.form["physical_key"].strip() or None,
                equipment_subnet=request.form["equipment_subnet"].strip() or None,
                projects=None if request.form["access"] == "all" else request.form.getlist("projects"),
                enabled="enabled" in request.form,
                create_only=request.form["mode"] == "create",
                mqtt_topic_id=request.form.get("mqtt_topic_id"),
            )
        except ValueError as error:
            return render_template("error.html", title="Lab registration could not be saved",
                                   detail=str(error), back=url_for("physical_labs")), (
                                       409 if isinstance(error, LabConflict) else 400
                                   )
        return redirect(url_for("physical_labs", _anchor=request.form["kit_id"]), code=303)

    @app.post("/_shared/catalog")
    def distribute():
        if request.mimetype != "application/x-www-form-urlencoded":
            abort(400)
        projects = request.form.getlist("site")
        images = request.form.getlist("image")
        labs = request.form.getlist("lab")
        if (
            set(request.form) - {"site", "image", "lab"}
            or len(projects) != 1 or not (images or labs)
            or len(images) + len(labs) > 100
        ):
            abort(400)
        try:
            copied = distribution.copy(projects[0], image_ids=images, lab_ids=labs)
        except DistributionError as exc:
            return render_template(
                "error.html", title="Catalog distribution did not complete",
                detail=str(exc), back=url_for("catalog"),
            ), 409
        return render_template("catalog_result.html", result=copied, site=projects[0])

    @app.errorhandler(DistributionError)
    def distribution_unavailable(error):
        return render_template(
            "error.html", title="Shared catalog unavailable", detail=str(error),
        ), 503

    @app.get("/_shared/servers/<key>/release")
    def confirm_release(key):
        if key not in SERVER_NAMES:
            abort(404)
        server = next(s for s in manager.list_servers(g.subject) if s["key"] == key)
        if server["mine"] or not server["owner"]:
            abort(409)
        return render_template("confirm_release.html", server=server, project=project)

    @app.post("/_shared/servers/<key>/<action>")
    def update(key, action):
        if key not in SERVER_NAMES or action not in ACTIONS:
            abort(404)
        if request.mimetype != "application/x-www-form-urlencoded":
            abort(400)
        revisions = request.form.getlist("revision")
        if len(revisions) != 1 or not re.fullmatch(r"[0-9]{1,18}", revisions[0]):
            abort(400)
        expected = {"revision"}
        if action == "release":
            expected.add("confirm")
            if request.form.getlist("confirm") != ["release"]:
                abort(400)
        if set(request.form) != expected:
            abort(400)
        operation = {"checkout": manager.checkout, "checkin": manager.checkin, "release": manager.release}[action]
        operation(key, g.subject, g.email, int(revisions[0]))
        return redirect(url_for("servers", _anchor=key), code=303)

    @app.errorhandler(LifecycleConflict)
    def conflict(_error):
        return render_template("error.html", title="Checkout has changed",
                               detail="Refresh the server list to check the owner, VM status and active lab connections."), 409

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template("error.html", title="Shared administrator access required",
                               detail="Open the shared application with your authorized Google account."), 403

    @app.errorhandler(409)
    def stale(_error):
        return conflict(_error)

    @app.errorhandler(503)
    @app.errorhandler(HttpError)
    @app.errorhandler(GoogleAPIError)
    @app.errorhandler(auth_errors.GoogleAuthError)
    @app.errorhandler(requests.RequestException)
    def cloud_error(error):
        # Cloud errors may contain resource metadata or credentials; keep them
        # out of the response and log the error class for operators.
        app.logger.warning("Shared manager dependency unavailable (%s).", type(error).__name__)
        return render_template("error.html", title="Shared services unavailable",
                               detail="Refresh before retrying. If this persists, check the shared manager logs and permissions."), 503

    return app
