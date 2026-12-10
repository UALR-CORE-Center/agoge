"""Read the hub registry and summarize each tenant's deployment and lab activity."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
import math
import re

import google.auth
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.cloud import firestore
from google.cloud.firestore_v1 import FieldFilter, Or
from requests.exceptions import RequestException

from .site_releases import release_details


DATABASE = 'agoge-v1'
TIMEOUT = 5
PROJECT_ID = re.compile(r'[a-z][a-z0-9-]{4,28}[a-z0-9]')
REGION = re.compile(r'[a-z]+(?:-[a-z]+)+[0-9]+')
SERVICE = re.compile(r'[a-z][a-z0-9-]{0,62}')
DEPLOYED_STATES = [50, 51, 52, 53]  # Running, stopping, starting, ready.
COMPONENT_LABELS = {'react': 'Frontend', 'api': 'API', 'function': 'Cloud Function'}
QUOTA_REASONS = {
    'QUOTA_EXCEEDED', 'PROJECT_QUOTA_HOLD', 'RATE_LIMIT_EXCEEDED',
    'USER_RATE_LIMIT_EXCEEDED', 'CONCURRENT_OPERATIONS_QUOTA_EXCEEDED', 'RESOURCE_EXHAUSTED',
}
CLOUD_ERRORS = (GoogleAPIError, GoogleAuthError, RequestException)
logger = logging.getLogger(__name__)


def _database(project):
    return firestore.Client(project=project, database=DATABASE)


def _run_session():
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    return AuthorizedSession(credentials, refresh_timeout=TIMEOUT)


def _time(value):
    # Build incidents use ISO strings and runtime records use Firestore timestamps.
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=value.tzinfo or timezone.utc).astimezone(timezone.utc)
    return None


def _count(query):
    return query.count().get(retry=None, timeout=TIMEOUT)[0][0].value


def _site_path(value):
    path = value.strip('/') if isinstance(value, str) else ''
    if re.fullmatch(r'[A-Za-z0-9._~-]+', path) and path not in {'.', '..'}:
        return path
    return None


def _versions(record):
    release = release_details(record)
    baseline = release['release'] or release['commit'][:12] or None
    components = record.get('component_versions') or {}
    versions = {}
    for key, label in COMPONENT_LABELS.items():
        version = components.get(key, {}).get('version')
        versions[label] = version or baseline
    recorded = set(versions.values())
    if len(recorded) > 1:
        return 'Mixed versions', versions
    return versions['Frontend'], {}


def _runtime_by_unit(records, first, now):
    hours = defaultdict(float)
    for record in records:
        kind = record.get('kind')
        if kind not in ('run', 'live'):
            continue
        opened = _time(record.get('started_at'))
        closed = now if kind == 'live' else _time(record.get('ended_at'))
        if opened is None or closed is None:
            continue
        seconds = (min(closed, now) - max(opened, first)).total_seconds()
        if seconds > 0:
            unit = record.get('unit_id')
            if not isinstance(unit, str) or not unit or '/' in unit:
                unit = None
            hours[unit] += seconds / 3600
    return hours


def _estimate_cost(hours, rates):
    priced = 0.0
    cost = 0.0
    for unit, runtime in hours.items():
        rate = rates.get(unit)
        if type(rate) in (int, float) and math.isfinite(rate) and rate >= 0:
            priced += runtime
            cost += runtime * rate
    return {
        'runtime_hours': sum(hours.values()),
        'priced_runtime_hours': priced,
        'estimated_cost_usd': cost if priced or not hours else None,
    }


def _incident(record):
    kind = record.get('kind')
    at = _time(record.get('occurred_at'))
    if not at or kind not in {'build_error', 'build_failure', 'build_blocked', 'cleanup_failed'}:
        return None
    if kind == 'cleanup_failed':
        category = 'Cleanup failure'
    elif record.get('reason') in QUOTA_REASONS or kind == 'build_blocked':
        category = 'Quota'
    else:
        category = 'Build failure'
    status = {'open': 'Open', 'resolved': 'Resolved'}.get(record.get('status'), 'Recorded')
    return {'category': category, 'occurred_at': at, 'status': status}


def _cloud_run_status(service):
    if service.get('reconciling'):
        return 'Updating'
    if (service.get('terminalCondition') or {}).get('state') != 'CONDITION_SUCCEEDED':
        return 'Degraded'
    latest = (service.get('latestReadyRevision') or '').rsplit('/', 1)[-1]
    created = (service.get('latestCreatedRevision') or '').rsplit('/', 1)[-1]
    generation = service.get('generation')
    if not latest or latest != created or generation is None or generation != service.get('observedGeneration'):
        return 'Degraded'
    observed = sum(
        target.get('percent', 0)
        for target in service.get('trafficStatuses', [])
        if (target.get('revision') or '').rsplit('/', 1)[-1] == latest
        or (not target.get('revision') and target.get('type') == 'TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST')
    )
    return 'Ready' if observed == 100 else 'Degraded'


class TenantDashboard:
    def __init__(self, project, app_origin, *, database=_database, run_session=_run_session):
        self.project = project
        self.app_origin = app_origin
        self.database = database
        self.run_session = run_session

    def list_sites(self, *, now=None):
        now = _time(now) or datetime.now(timezone.utc)
        fields = ('project_name', 'tenant_name', 'setup_menu_name', 'deployed_version', 'git_commit',
                  'release_source', 'git_committed_at', 'git_merge_commit', 'component_versions')
        registry = self.database(self.project).collection('project-info').select(fields)
        entries = []
        for snapshot in registry.stream(retry=None, timeout=TIMEOUT):
            record = snapshot.to_dict()
            project = record.get('project_name')
            if (project == snapshot.id and project not in {self.project, 'agoge-shared-resources'}
                    and PROJECT_ID.fullmatch(project)):
                entries.append(record)
        with ThreadPoolExecutor(max_workers=6) as executor:
            rows = list(executor.map(lambda record: self._site(record, now), entries))
        return sorted(rows, key=lambda row: (row['name'].casefold(), row['project']))

    def _site(self, record, now):
        project = record['project_name']
        name = record.get('setup_menu_name') or record.get('tenant_name')
        unavailable = []
        version, component_versions = _versions(record)
        row = {
            'project': project,
            'name': name if isinstance(name, str) else project,
            'version': version,
            'component_versions': component_versions,
            'release_details': release_details(record),
            'url': None,
            'status': 'Unavailable',
            'admin_email': None,
            'deployed_labs': None,
            'estimated_cost_usd': None,
            'runtime_hours': None,
            'priced_runtime_hours': None,
            'incidents': [],
            'active_incidents': None,
            'quota_incidents': None,
            'quota_hold': None,
            'unavailable': unavailable,
        }

        def read(label, operation, fallback=None):
            try:
                return operation()
            except CLOUD_ERRORS as error:
                logger.warning('Tenant dashboard %s unavailable for %s (%s).',
                               label, project, type(error).__name__)
                unavailable.append(label)
                return fallback

        db = self.database(project)
        admin = read('Site configuration', lambda: self._admin(db), {})
        path = _site_path(admin.get('project_path'))
        if path:
            row['url'] = f'{self.app_origin}/{path}/'
        row['admin_email'] = admin.get('admin_email')
        row['status'] = read('Cloud Run status', lambda: self._status(project, admin), 'Unavailable')
        row['deployed_labs'] = read('Deployed labs', lambda: _count(
            db.collection('unit').where(filter=FieldFilter('state', 'in', DEPLOYED_STATES)),
        ))
        row.update(read('Runtime and cost', lambda: self._monthly_usage(db, now), {}))
        row.update(read('Build log', lambda: self._incidents(db), {}))
        row['quota_hold'] = read('Quota hold', lambda: bool(list(
            db.collection('build-quota-hold').where(filter=FieldFilter('active', '==', True))
            .select(('active',)).limit(1).stream(retry=None, timeout=TIMEOUT),
        )))
        return row

    @staticmethod
    def _admin(db):
        fields = ('admin_email', 'project_path', 'region', 'shared_load_balancer.react_service',
                  'shared_load_balancer.api_service')
        return db.collection('admin-info').document('project').get(
            field_paths=fields, retry=None, timeout=TIMEOUT,
        ).to_dict() or {}

    def _status(self, project, admin):
        region = admin.get('region') or ''
        if not isinstance(region, str) or not REGION.fullmatch(region):
            return 'Unavailable'
        routing = admin.get('shared_load_balancer') or {}
        services = (routing.get('react_service') or 'agoge-react', routing.get('api_service') or 'agoge-api')
        if not all(isinstance(name, str) and SERVICE.fullmatch(name) for name in services):
            return 'Unavailable'
        fields = ('generation,observedGeneration,latestReadyRevision,latestCreatedRevision,'
                  'reconciling,terminalCondition(state),trafficStatuses(percent,type,revision)')
        states = []
        with self.run_session() as session:
            for service in services:
                response = session.get(
                    f'https://run.googleapis.com/v2/projects/{project}/locations/{region}/services/{service}',
                    params={'fields': fields}, timeout=TIMEOUT, allow_redirects=False,
                )
                if response.status_code == 404:
                    states.append('Missing deployment')
                else:
                    response.raise_for_status()
                    states.append(_cloud_run_status(response.json()))
        return next((state for state in ('Missing deployment', 'Degraded', 'Updating') if state in states), 'Ready')

    @staticmethod
    def _monthly_usage(db, now):
        first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        month = first.strftime('%Y-%m')
        query = db.collection('workout-runtime').where(filter=Or([
            FieldFilter('month', '==', month), FieldFilter('kind', '==', 'live'),
        ]))
        snapshots = query.select(('kind', 'unit_id', 'started_at', 'ended_at')).stream(
            retry=None, timeout=TIMEOUT,
        )
        hours = _runtime_by_unit((snapshot.to_dict() for snapshot in snapshots), first, now)
        units = db.collection('unit')
        refs = [units.document(unit) for unit in hours if unit]
        rates = {}
        if refs:
            rates = {snapshot.id: ((snapshot.to_dict() or {}).get('summary') or {}).get('hourly_cost')
                     for snapshot in db.get_all(refs, field_paths=('summary.hourly_cost',),
                                                retry=None, timeout=TIMEOUT)}
        return _estimate_cost(hours, rates)

    @staticmethod
    def _incidents(db):
        incidents = db.collection('build-incident')
        active = _count(incidents.where(filter=FieldFilter('status', '==', 'open')))
        recent = []
        for collection in (incidents, db.collection('build-event')):
            rows = (collection.order_by('occurred_at', direction='DESCENDING').limit(50)
                    .select(('kind', 'occurred_at', 'reason', 'status'))
                    .stream(retry=None, timeout=TIMEOUT))
            recent.extend(item for snapshot in rows if (item := _incident(snapshot.to_dict())))
        latest = sorted(recent, key=lambda item: item['occurred_at'], reverse=True)[:5]
        return {
            'incidents': latest,
            'active_incidents': active,
            'quota_incidents': sum(item['category'] == 'Quota' for item in latest),
        }
