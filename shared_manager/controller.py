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

app = Flask(__name__, static_folder=None)
app.config['MAX_CONTENT_LENGTH'] = 16384
log = logging.getLogger(__name__)


def controller():
    project = os.environ['AGOGE_SHARED_PROJECT']
    target = Target('wireguard', project, os.environ['AGOGE_WIREGUARD_ZONE'], os.environ['AGOGE_WIREGUARD_INSTANCE'])
    sites = validate_sites(json.loads(os.environ.get('AGOGE_HUB_SITES', '[]')))
    tenants = json.loads(os.environ.get('AGOGE_HUB_TENANTS', '{}'))
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    transport = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=15))
    compute = build('compute', 'v1', http=transport, cache_discovery=False)
    return Hub(sites, Registry(project), Machine(target, compute), tenants=tenants,
               hub_public_key=os.environ.get('AGOGE_HUB_PUBLIC_KEY') or None)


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


@app.post('/<action>')
def handle(action):
    if action not in ('acquire', 'release', 'refresh', 'reconcile', 'labs', 'digital-twin-labs', 'route-status'):
        return {}, 404
    try:
        email = identity()
        if action == 'reconcile':
            if email != os.environ['AGOGE_HUB_SCHEDULER']:
                raise PermissionError()
            data = {}
        else:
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
    except PermissionError:
        return {'error': 'Unauthorized hub caller or physical lab.'}, 403
    except Busy:
        return {'error': 'Hub transition in progress.'}, 423, {'Retry-After': '3'}
    except Conflict as exc:
        return {'error': str(exc)}, 409
    except (ValueError, TypeError, KeyError, OverflowError):
        return {'error': 'Invalid hub registration or lease.'}, 400
    except Exception as exc:
        # Provider exception bodies may contain instance metadata or headers.
        log.error('Hub %s did not finish (%s)', action, type(exc).__name__)
        return {'error': 'Hub synchronization did not finish.'}, 503
