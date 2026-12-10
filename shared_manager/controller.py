"""Machine API deployed separately from the IAP administrator site."""
import json
import logging
import os

import cachecontrol
import google.auth
import google_auth_httplib2
import httplib2
import requests
from flask import Flask, request
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from googleapiclient.discovery import build

from .hub_config import validate_sites
from .hub_control import Busy, Conflict, Hub, Machine, Registry
from .lifecycle import Target
from .mqtt_control import BrokerController, BrokerMachine
from .physical_labs import parse_tenants

app = Flask(__name__, static_folder=None)
app.config['MAX_CONTENT_LENGTH'] = 16384
log = logging.getLogger(__name__)


def _compute_api():
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    transport = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=15))
    return build('compute', 'v1', http=transport, cache_discovery=False)


def controller():
    project = os.environ['AGOGE_SHARED_PROJECT']
    target = Target('wireguard', project, os.environ['AGOGE_WIREGUARD_ZONE'], os.environ['AGOGE_WIREGUARD_INSTANCE'])
    sites = validate_sites(json.loads(os.environ.get('AGOGE_HUB_SITES', '[]')))
    tenants = parse_tenants(os.environ.get('AGOGE_HUB_TENANTS'))
    return Hub(sites, Registry(project), Machine(target, _compute_api()), tenants=tenants,
               hub_public_key=os.environ.get('AGOGE_HUB_PUBLIC_KEY') or None)


def mqtt_controller():
    tenants = parse_tenants(os.environ.get('AGOGE_MQTT_TENANTS'))
    if not tenants:
        return None
    project = os.environ['AGOGE_SHARED_PROJECT']
    target = Target('mqtt', project, os.environ['AGOGE_MQTT_ZONE'], os.environ['AGOGE_MQTT_INSTANCE'])
    machine = BrokerMachine(target, os.environ['AGOGE_MQTT_INSTANCE_ID'], _compute_api())
    return BrokerController(tenants, Registry(project, 'mqtt'), machine)


def identity():
    # Cloud Run IAM checks invocation. Verify the Google-signed original again
    # before using its email to choose a tenant. Never trust a project header.
    token = request.headers.get('X-Agoge-Identity') or request.headers.get('Authorization', '').removeprefix('Bearer ')
    if not token:
        raise PermissionError()
    try:
        with requests.Session() as session:
            claims = id_token.verify_oauth2_token(token, Request(cachecontrol.CacheControl(session)),
                                                  audience=os.environ['AGOGE_HUB_AUDIENCE'])
    except (ValueError, GoogleAuthError) as exc:
        raise PermissionError() from exc
    if claims.get('email_verified') is not True or not claims.get('email'):
        raise PermissionError()
    return claims['email']


def _reconcile(email):
    if email != os.environ['AGOGE_HUB_SCHEDULER']:
        raise PermissionError()

    def mqtt():
        broker = mqtt_controller()
        if broker is not None:
            broker.reconcile()

    failures = []
    for operation in (lambda: controller().run('reconcile', email, {}), mqtt):
        try:
            operation()
        except Exception as exc:
            failures.append(exc)
    if failures:
        # Both VMs keep their independent schedule even if one is unavailable.
        for error in failures[1:]:
            log.warning('Additional hub reconciliation failure (%s)', type(error).__name__)
        raise failures[0]


def _failure(exc):
    if isinstance(exc, PermissionError):
        return {'error': 'Unauthorized hub caller or lab.'}, 403
    if isinstance(exc, Busy):
        return {'error': 'Hub transition in progress.'}, 423, {'Retry-After': '3'}
    if isinstance(exc, Conflict):
        return {'error': str(exc)}, 409
    if isinstance(exc, (ValueError, TypeError, KeyError, OverflowError)):
        return {'error': 'Invalid hub registration or session.'}, 400
    # Provider exception bodies may contain instance metadata or headers.
    log.error('Hub request did not finish (%s)', type(exc).__name__)
    return {'error': 'Hub synchronization did not finish.'}, 503


@app.post('/<action>')
def handle(action):
    if action not in ('acquire', 'release', 'refresh', 'reconcile', 'labs', 'digital-twin-labs', 'route-status'):
        return {}, 404
    try:
        email = identity()
        if action == 'reconcile':
            _reconcile(email)
            return {'ok': True}
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return {}, 400
        hub = controller()
        if action in ('labs', 'digital-twin-labs'):
            if set(data) != {'project'} or not isinstance(data['project'], str):
                return {}, 400
            list_labs = hub.list_labs if action == 'labs' else hub.list_digital_twin_labs
            return {'ok': True, 'labs': list_labs(email, data['project'])}
        if action == 'route-status':
            if set(data) != {'project', 'kit_id', 'unit_id', 'session'}:
                return {}, 400
            return {'ok': True, 'route': hub.route_status(email, data)}
        hub.run(action, email, data)
        return {'ok': True}
    except Exception as exc:
        return _failure(exc)


@app.post('/mqtt/<action>')
def mqtt_action(action):
    if action not in ('acquire', 'status'):
        return {}, 404
    try:
        email = identity()
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return {}, 400
        fields = set(data)
        if action == 'acquire' and fields != {'project', 'session_id', 'expires_at'}:
            return {}, 400
        if action == 'status' and fields not in ({'project'}, {'project', 'session_id'}):
            return {}, 400
        broker = mqtt_controller()
        if broker is None:
            return {'error': 'Shared MQTT power management is unavailable.'}, 503
        status = broker.acquire(email, data) if action == 'acquire' else broker.status(email, data)
        return {'ok': True, 'status': status}
    except Exception as exc:
        return _failure(exc)
