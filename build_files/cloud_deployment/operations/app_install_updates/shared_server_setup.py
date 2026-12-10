"""Deploy the shared servers independently of an Agoge tenant installation."""

import argparse
import json
import tempfile
import re
import shutil
import subprocess
import time
from pathlib import Path

from google.api_core.exceptions import GoogleAPIError
from googleapiclient import discovery
from googleapiclient.errors import HttpError

from common.exceptions import AgogeValidationError
from cloud_deployment.operations.env_and_quotas.gcloud_environment_manager import GcloudEnvironmentManager
from cloud_deployment.operations.env_and_quotas.project_menu import ProjectMenu, configured_shared_project
from cloud_deployment.operations.guacamole_image_management.shared_tls_setup import _ensure_service_account
from cloud_deployment.operations.lab_management.shared_lab_manager import SharedLabManager
from cloud_deployment.operations.project_manager import ProjectManager
from cloud_deployment.utilities.menu_options import get_user_selection
from cloud_deployment.utilities import console as ui
from .hub_firestore import MANAGEMENT_DATABASE, ensure_hub_databases
from .shared_load_balancer import SharedLoadBalancer
from .site_releases import sync_releases
from .shared_root_routing import MANAGER_SERVICE, SharedRootRouting
from .shared_wireguard_hub import HUB_NAME as INSTANCE


SOURCE = Path(__file__).resolve().parents[4] / 'shared_manager'
DEFAULT_ZONE = 'us-central1-a'
HUB_APIS = (
    'cloudresourcemanager.googleapis.com', 'cloudbilling.googleapis.com', 'iam.googleapis.com',
    'firestore.googleapis.com',
    'compute.googleapis.com', 'dns.googleapis.com', 'run.googleapis.com', 'iap.googleapis.com',
    'cloudbuild.googleapis.com', 'artifactregistry.googleapis.com', 'storage.googleapis.com',
)
CONTROLLER = 'agoge-hub-controller'
SCHEDULER = 'agoge-hub-reconcile'
SCHEDULER_DESCRIPTION = 'Agoge managed WireGuard hub reconciliation'
READ_ROLE = 'agogeSharedServerReader'
RESOURCE = r'[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?'
DNS_HOST = r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}'


def _gcloud(*args):
    executable = shutil.which('gcloud') or shutil.which('gcloud.cmd')
    if not executable:
        raise AgogeValidationError('Install Google Cloud CLI and add gcloud to PATH.')
    result = subprocess.run([executable, '--quiet', *args], capture_output=True, text=True)
    if result.returncode:
        raise AgogeValidationError(result.stderr.strip() or f'gcloud {args[0]} failed.')
    return result.stdout.strip()


def _maybe(request):
    try:
        return request.execute()
    except HttpError as exc:
        if exc.resp.status != 404:
            raise
    return None


def _bind_after_iam_propagation(*args, missing):
    for attempt in range(6):
        try:
            return _gcloud(*args)
        except AgogeValidationError as exc:
            if attempt == 5 or missing not in ' '.join(str(exc).split()):
                raise
            time.sleep(5)


def _parser():
    parser = argparse.ArgumentParser(
        prog='python setup.py shared-servers',
        description='Prepare the application hub or deploy the IAP-protected manager at the app root '
                    'and install the WireGuard hub. '
                    'This operation runs in the central project independently of the tenant menu.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('--project', default=configured_shared_project(),
                        help='Must match the configured shared project (AGOGE_SHARED_SERVICES_PROJECT).')
    parser.add_argument('--zone', help='Zone for the WireGuard VM and region for new databases (initially us-central1-a).')
    parser.add_argument('--prepare-only', action='store_true',
                        help='Enable hub APIs and initialize Firestore without deploying servers, DNS or routing.')
    parser.add_argument('--app-host', help='Existing shared app hostname (initial default app.agoge-labs.com).')
    parser.add_argument('--manager-host', help='Dedicated administrator hostname with DNS and HTTPS already configured.')
    parser.add_argument('--hostname', help='Public WireGuard hostname (initial default wg.agoge-labs.com).')
    parser.add_argument('--dns-zone', help='Public Cloud DNS zone in the shared project; normally discovered.')
    parser.add_argument('--url-map', help='Shared HTTPS load balancer URL map; normally discovered.')
    parser.add_argument('--network', help='WireGuard VM network in the shared project (initially default).')
    parser.add_argument('--subnet', help='VM subnet in the selected zone’s region.')
    parser.add_argument('--first-start-script', type=Path, help='Optional local UTF-8 Bash hook for a new hub.')
    parser.add_argument('--hub-sites', type=Path, metavar='FILE',
                        help='Enable managed physical labs or replace the controller allowlist from a JSON file. '
                             'Full deployments reuse the installed controller settings when omitted.')
    parser.add_argument('--hub-tenants', type=Path, metavar='FILE',
                        help='Add child project IDs and their controller service accounts from a JSON object.')
    parser.add_argument('--hub-public-key', help='WireGuard hub public key for discovery before the first lab starts.')
    parser.add_argument('--admin', action='append', help='Grant IAP access to user:EMAIL or group:EMAIL; repeatable.')
    parser.add_argument('--mqtt-instance', help='Name of an existing shared MQTT VM to manage.')
    parser.add_argument('--mqtt-zone', help='Zone of the existing MQTT VM.')
    parser.add_argument('--mqtt-tenants', type=Path, metavar='FILE',
                        help='Set the child projects and API service accounts authorized to start the broker from a JSON object.')
    parser.add_argument('--manager-only', action='store_true',
                        help='Deploy the web manager for an already provisioned hub. Skip VM and DNS setup.')
    parser.add_argument('--enable-catalog-distribution', action='store_true',
                        help='Grant the hub catalog write access to verified registered child databases.')
    return parser


def _public_zone(project, hostname):
    dns = discovery.build('dns', 'v1', cache_discovery=False)
    zones = dns.managedZones()
    request = zones.list(project=project)
    candidates = []
    while request is not None:
        page = request.execute()
        for zone in page.get('managedZones', []):
            suffix = zone['dnsName'].rstrip('.').lower()
            if zone.get('visibility', 'public') == 'public' and (
                    hostname == suffix or hostname.endswith('.' + suffix)):
                candidates.append((len(suffix), zone['name']))
        request = zones.list_next(request, page)
    if candidates:
        longest = max(length for length, _ in candidates)
        names = [name for length, name in candidates if length == longest]
        if len(names) == 1:
            return names[0]
    raise AgogeValidationError(f'Cannot select a unique public DNS zone for {hostname}. Supply --dns-zone.')


def _service_settings(project, region, name, role):
    api = discovery.build('run', 'v2', cache_discovery=False)
    resource = f'projects/{project}/locations/{region}/services/{name}'
    service = _maybe(api.projects().locations().services().get(name=resource))
    if service is None:
        return {}
    if service.get('labels', {}).get('agoge-role') != role:
        raise AgogeValidationError(f'{resource} already exists without the {role} ownership label.')
    if service.get('defaultUriDisabled'):
        raise AgogeValidationError(f'Enable the dedicated run.app URL before publishing {name}.')
    env = service['template']['containers'][0].get('env', [])
    settings = {item['name']: item.get('value') for item in env}
    if service['labels'].get('agoge-initial-access') == 'pending':
        settings['_initial_access_pending'] = True
    return settings


def _prior_settings(project, region):
    return _service_settings(project, region, MANAGER_SERVICE, 'shared-manager')


def _instance_rights(project, vms, member, role_id, title, permissions):
    iam = discovery.build('iam', 'v1', cache_discovery=False)
    resource = f'projects/{project}/roles/{role_id}'
    role = _maybe(iam.projects().roles().get(name=resource))
    if role is None:
        _gcloud('iam', 'roles', 'create', role_id, '--project', project,
                '--title', title, '--permissions', ','.join(sorted(permissions)), '--stage', 'GA')
    elif role.get('deleted') or set(role.get('includedPermissions', [])) != permissions:
        raise AgogeValidationError(f'{resource} has unexpected permissions or was deleted.')
    for name, zone in vms:
        _bind_after_iam_propagation(
            'compute', 'instances', 'add-iam-policy-binding', name, '--project', project,
            '--zone', zone, '--role', resource, '--member', member,
            missing=f'Role ({resource}) does not exist',
        )


def _database_rights(project, member):
    account = member.removeprefix('serviceAccount:')
    _bind_after_iam_propagation(
        'projects', 'add-iam-policy-binding', project, '--role', 'roles/datastore.user', '--member', member,
        '--condition', f"title={MANAGEMENT_DATABASE},expression=resource.name == "
                       f"'projects/{project}/databases/{MANAGEMENT_DATABASE}'",
        missing=f'Service account {account} does not exist',
    )


def _ensure_runtime_rights(project, vms):
    account = _ensure_service_account(project, MANAGER_SERVICE, 'Agoge shared server manager')
    member = 'serviceAccount:' + account
    _instance_rights(project, vms, member, READ_ROLE, 'Inspect Agoge shared server', {'compute.instances.get'})
    _database_rights(project, member)
    return account


def _sites(data):
    from shared_manager.hub_config import validate_sites

    sites = validate_sites(json.loads(data))
    if len(json.dumps(sites, separators=(',', ':')).encode()) > 32768:
        raise AgogeValidationError('The WireGuard site list exceeds the Cloud Run environment variable limit.')
    return sites


def _controller_sites(prior, supplied):
    if supplied is not None:
        return supplied
    if not prior:
        return None
    if not prior.get('AGOGE_HUB_SITES'):
        raise AgogeValidationError('Supply --hub-sites to restore the controller site list.')
    return _sites(prior['AGOGE_HUB_SITES'])


def _check_controller_tenants(project, tenants):
    documents = discovery.build('firestore', 'v1', cache_discovery=False).projects().databases().documents()
    for tenant in tenants:
        record = _maybe(documents.get(
            name=f'projects/{project}/databases/agoge-v1/documents/project-info/{tenant}',
            mask_fieldPaths=['project_name'],
        )) or {}
        if tenant == project or record.get('fields', {}).get('project_name', {}).get('stringValue') != tenant:
            raise AgogeValidationError(f'{tenant} must be registered as a child site in {project}.')


def _controller_invokers(services, resource, sites, scheduler, tenants=None, mqtt_tenants=None):
    # The controller is dedicated to these service identities. Replace the
    # invoker binding on each deploy so removed sites lose their direct grant.
    policy = services.getIamPolicy(resource=resource, options_requestedPolicyVersion=3).execute()
    members = {'serviceAccount:' + site['service_account'] for site in sites}
    members.update('serviceAccount:' + account for account in (tenants or {}).values())
    members.update('serviceAccount:' + account for account in (mqtt_tenants or {}).values())
    members.add('serviceAccount:' + scheduler)
    bindings = [item for item in policy.get('bindings', []) if item['role'] != 'roles/run.invoker']
    bindings.append({'role': 'roles/run.invoker', 'members': sorted(members)})
    if policy.get('bindings') != bindings:
        services.setIamPolicy(resource=resource, body={'policy': {**policy, 'bindings': bindings}}).execute()


def _schedule_controller(parent, audience, scheduler):
    jobs = discovery.build('cloudscheduler', 'v1', cache_discovery=False).projects().locations().jobs()
    name = f'{parent}/jobs/{SCHEDULER}'
    job = {
        'name': name, 'description': SCHEDULER_DESCRIPTION, 'schedule': '*/5 * * * *',
        'timeZone': 'Etc/UTC', 'attemptDeadline': '300s',
        'httpTarget': {
            'uri': audience + '/reconcile', 'httpMethod': 'POST',
            'oidcToken': {'serviceAccountEmail': scheduler, 'audience': audience},
        },
    }
    current = _maybe(jobs.get(name=name))
    if current is None:
        jobs.create(parent=parent, body=job).execute()
    elif current.get('description') != SCHEDULER_DESCRIPTION:
        raise AgogeValidationError(f'{name} already exists without the Agoge ownership marker.')
    else:
        jobs.patch(name=name, body=job, updateMask='schedule,timeZone,attemptDeadline,httpTarget').execute()
        if current.get('state') == 'PAUSED':
            ui.warning(f'{name} is paused. Resume it to reconcile expired lab connections.')


def _deploy_controller(project, number, region, zone, sites, builder, manager, *, tenants=None, hub_key=None,
                       mqtt_target=None, mqtt_tenants=None):
    ui.info('Deploying the private shared-server controller.')
    _gcloud('services', 'enable', 'cloudscheduler.googleapis.com', '--project', project)
    account = _ensure_service_account(project, CONTROLLER, 'Agoge WireGuard lab controller')
    scheduler = _ensure_service_account(project, SCHEDULER, 'Agoge WireGuard reconciliation trigger')
    member = 'serviceAccount:' + account
    _instance_rights(project, [(INSTANCE, zone)], member, 'agogeHubController', 'Control the Agoge WireGuard hub',
                     {'compute.instances.' + action for action in
                      ('get', 'getGuestAttributes', 'setMetadata', 'start', 'stop')})
    _instance_rights(project, [(INSTANCE, zone)], 'serviceAccount:' + manager, 'agogeHubGuestReader',
                     'Inspect WireGuard hub status', {'compute.instances.getGuestAttributes'})
    _database_rights(project, member)
    audience = f'https://{CONTROLLER}-{number}.{region}.run.app'
    env = {
        'AGOGE_SHARED_PROJECT': project, 'AGOGE_WIREGUARD_INSTANCE': INSTANCE, 'AGOGE_WIREGUARD_ZONE': zone,
        'AGOGE_HUB_AUDIENCE': audience, 'AGOGE_HUB_SCHEDULER': scheduler,
        'AGOGE_HUB_SITES': json.dumps(sites, separators=(',', ':')),
    }
    if tenants:
        env['AGOGE_HUB_TENANTS'] = json.dumps(tenants, separators=(',', ':'))
    if hub_key:
        env['AGOGE_HUB_PUBLIC_KEY'] = hub_key
    if mqtt_target and mqtt_tenants:
        mqtt, mqtt_zone, mqtt_id = mqtt_target
        _instance_rights(project, [(mqtt, mqtt_zone)], member, 'agogeMqttController', 'Control the Agoge MQTT broker',
                         {'compute.instances.' + action for action in ('get', 'getGuestAttributes', 'start', 'stop')})
        env.update(AGOGE_MQTT_INSTANCE=mqtt, AGOGE_MQTT_ZONE=mqtt_zone, AGOGE_MQTT_INSTANCE_ID=mqtt_id,
                   AGOGE_MQTT_TENANTS=json.dumps(mqtt_tenants, separators=(',', ':')))
    # JSON is valid YAML. A file avoids delimiter escaping and platform argv
    # size limits, and keeps site identities out of process arguments.
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / 'controller-env.json'
        path.write_text(json.dumps(env), encoding='utf-8')
        _gcloud('run', 'deploy', CONTROLLER, '--project', project, '--region', region, '--source', str(SOURCE),
                '--build-service-account', f'projects/{project}/serviceAccounts/{builder}',
                '--service-account', account, '--no-allow-unauthenticated', '--invoker-iam-check', '--no-iap',
                '--ingress', 'all', '--port=8080', '--timeout=300s', '--concurrency=8',
                '--command=gunicorn', '--args=--bind,:8080,--workers,2,--threads,4,--timeout,240,shared_manager.controller:app',
                '--update-labels=agoge-role=hub-controller', '--env-vars-file', str(path))
    _gcloud('run', 'services', 'update-traffic', CONTROLLER, '--to-latest', '--region', region, '--project', project)
    parent = f'projects/{project}/locations/{region}'
    resource = f'{parent}/services/{CONTROLLER}'
    services = discovery.build('run', 'v2', cache_discovery=False).projects().locations().services()
    service = services.get(name=resource).execute()
    if (service.get('invokerIamDisabled') or service.get('iapEnabled') or service.get('defaultUriDisabled')
            or not SharedLoadBalancer._run_service_ready(service)):
        raise AgogeValidationError('Check controller readiness, IAM authentication and the run.app URL.')
    _controller_invokers(services, resource, sites, scheduler, tenants, mqtt_tenants)
    _schedule_controller(parent, audience, scheduler)
    ui.success(f'Private hub controller URL for tenant setup: {audience}')
    ui.info('Verify the upgraded guest is running before starting students. Configure the controller URL '
            'in each tenant and register its physical labs using the hub public key and assigned UDP port.')


def _ensure_child_rights(project, account, *, distribution_enabled):
    database = 'agoge-v1'
    member = f'serviceAccount:{account}'

    def grant_database(site, role):
        _bind_after_iam_propagation(
            'projects', 'add-iam-policy-binding', site, '--role', role, '--member', member,
            '--condition', f"title=agoge-hub-catalog,expression=resource.name == "
                           f"'projects/{site}/databases/{database}'",
            missing=f'Service account {account} does not exist',
        )

    grant_database(project, 'roles/datastore.viewer')
    # Use REST because this setup process also spawns gcloud, which can block
    # when forking after the Firestore gRPC client has started its threads.
    documents = discovery.build('firestore', 'v1', cache_discovery=False).projects().databases().documents()
    request = documents.listDocuments(parent=f'projects/{project}/databases/{database}/documents',
                                      collectionId='project-info', mask_fieldPaths=['project_name'])
    registrations = []
    while request is not None:
        page = request.execute()
        registrations.extend(page.get('documents', []))
        request = documents.listDocuments_next(request, page)
    writable = []
    for registration in registrations:
        site = registration['name'].rsplit('/', 1)[-1]
        if (site == project or not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', site)
                or registration.get('fields', {}).get('project_name', {}).get('stringValue') != site):
            continue
        try:
            child_settings = documents.get(
                name=f'projects/{site}/databases/{database}/documents/admin-info/project',
                mask_fieldPaths=['project', 'parent_project', 'region', 'shared_load_balancer.react_service',
                                 'shared_load_balancer.api_service'],
            ).execute().get('fields', {})
            settings = {key: value.get('stringValue') for key, value in child_settings.items()}
            if settings.get('project') != site or settings.get('parent_project') != project:
                ui.info(f'Skipping hub permission grants for {site}: its environment does not confirm this hub.')
                continue
            grant_database(site, 'roles/datastore.user' if distribution_enabled else 'roles/datastore.viewer')
            if distribution_enabled:
                writable.append(site)
        except (HttpError, AgogeValidationError):
            ui.info(f'Could not configure hub database access for {site}. Check setup operator permissions.')
            continue
        region = settings.get('region')
        if not isinstance(region, str) or not re.fullmatch(r'[a-z]+-[a-z]+[0-9]+', region):
            continue
        routes = child_settings.get('shared_load_balancer', {}).get('mapValue', {}).get('fields', {})
        for key, default in (('react_service', 'agoge-react'), ('api_service', 'agoge-api')):
            service = routes.get(key, {}).get('stringValue') or default
            if not isinstance(service, str) or not re.fullmatch(RESOURCE, service):
                continue
            try:
                _gcloud('run', 'services', 'add-iam-policy-binding', service, '--project', site,
                        '--region', region, '--member', member, '--role', 'roles/run.viewer',
                        '--condition=None')
            except AgogeValidationError:
                ui.info(f'Could not grant hub status access to {site}/{service}. Check deployment and IAM.')
    return sorted(writable)


def _validate(args):
    if (args.project != configured_shared_project() or
            not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', args.project)):
        raise AgogeValidationError('Choose the central project using AGOGE_SHARED_SERVICES_PROJECT; '
                                   '--project must match it. Tenant project selection is not used.')
    if args.prepare_only and any((args.manager_only, args.app_host, args.manager_host, args.hostname, args.dns_zone,
                                  args.url_map, args.network, args.subnet, args.first_start_script,
                                  args.admin, args.mqtt_instance, args.mqtt_zone, args.hub_sites,
                                  args.enable_catalog_distribution, args.hub_tenants, args.hub_public_key,
                                  args.mqtt_tenants)):
        raise AgogeValidationError('--prepare-only accepts only --project and --zone.')
    for host in (args.app_host, args.manager_host, args.hostname):
        if host and not re.fullmatch(DNS_HOST, host):
            raise AgogeValidationError('Specify lowercase DNS hostnames without scheme, port or path.')
    for value in (args.network, args.subnet, args.dns_zone, args.url_map, args.mqtt_instance):
        if value and not re.fullmatch(RESOURCE, value):
            raise AgogeValidationError(f'Invalid GCP resource name: {value!r}')
    for zone in (args.zone, args.mqtt_zone):
        if zone and not re.fullmatch(r'[a-z]+-[a-z]+[0-9]+-[a-z]', zone):
            raise AgogeValidationError(f'Invalid GCP zone: {zone!r}')
    if bool(args.mqtt_instance) != bool(args.mqtt_zone):
        raise AgogeValidationError('Supply --mqtt-instance and --mqtt-zone together.')
    if args.mqtt_instance == INSTANCE:
        raise AgogeValidationError('The MQTT server and WireGuard hub must be separate instances.')
    if args.manager_only and (args.hub_sites or args.hub_tenants or args.hub_public_key):
        raise AgogeValidationError('Use a full deployment to change the private WireGuard controller.')
    if args.manager_only and args.mqtt_tenants:
        raise AgogeValidationError('Use a full deployment to change the MQTT controller allowlist.')
    if args.manager_only and args.first_start_script:
        raise AgogeValidationError('--first-start-script applies only when provisioning the WireGuard hub.')
    for admin in args.admin or []:
        if not re.fullmatch(r'(user|group):[^\s,@:]+@[^\s,@:]+\.[^\s,@:]+', admin):
            raise AgogeValidationError('--admin requires user:EMAIL or group:EMAIL.')


def _deployment_zone(args):
    project = args.project
    # A zone cannot be changed in place. Resolve the existing instance before choosing the Run region.
    saved_zones = _gcloud('compute', 'instances', 'list', '--project', project, '--filter',
                          f'name=({INSTANCE})', '--format=value(zone.basename())').splitlines()
    if len(saved_zones) > 1 or (saved_zones and args.zone and saved_zones[0] != args.zone):
        raise AgogeValidationError(f'{INSTANCE} already exists in {", ".join(saved_zones)}. '
                                   'Use its current zone or migrate the shared server separately.')
    return args.zone or (saved_zones[0] if saved_zones else DEFAULT_ZONE)


def deploy(args, account_email):
    from .shared_wireguard_hub import provision_shared_wireguard_hub
    from shared_manager.hub_config import public_key
    from shared_manager.physical_labs import parse_tenants

    _validate(args)
    supplied = _sites(args.hub_sites.read_text(encoding='utf-8')) if args.hub_sites else None
    supplied_mqtt = parse_tenants(args.mqtt_tenants.read_text(encoding='utf-8')) if args.mqtt_tenants else None
    hook = args.first_start_script.read_text(encoding='utf-8') if args.first_start_script else None
    project = args.project
    ui.section(f'Prepare the application hub in {project}')
    _gcloud('services', 'enable', *HUB_APIS, '--project', project)
    # Preparation also works before there is a VM, a DNS zone or a shared HTTPS load balancer.
    zone = (args.zone or DEFAULT_ZONE) if args.prepare_only else _deployment_zone(args)
    region = zone.rsplit('-', 1)[0]
    ui.info(f'Checking Firestore databases in {project}. New databases will use {region}.')
    ensure_hub_databases(project, region)
    ui.success(f'Application hub prerequisites are ready in {project}.')
    if args.prepare_only:
        return

    ui.section(f'Deploy shared servers in {project}')
    prior = _prior_settings(project, region)
    controller = _service_settings(project, region, CONTROLLER, 'hub-controller')
    tenants = parse_tenants(controller.get('AGOGE_HUB_TENANTS'))
    if args.hub_tenants:
        added = parse_tenants(args.hub_tenants.read_text(encoding='utf-8'))
        if any(tenant in tenants and tenants[tenant] != account for tenant, account in added.items()):
            raise AgogeValidationError('Drain physical labs before changing an approved site’s service account.')
        _check_controller_tenants(project, added.keys() - tenants.keys())
        tenants.update(added)
    hub_key = args.hub_public_key or controller.get('AGOGE_HUB_PUBLIC_KEY')
    if hub_key:
        public_key(hub_key)
    if tenants and not hub_key:
        raise AgogeValidationError('Supply --hub-public-key with the VM’s WireGuard public key.')
    if args.hub_public_key and controller.get('AGOGE_HUB_PUBLIC_KEY', hub_key) != hub_key:
        raise AgogeValidationError('Drain the physical labs before rotating the hub public key.')
    if len(json.dumps(tenants, separators=(',', ':')).encode()) > 32768:
        raise AgogeValidationError('The WireGuard tenant list exceeds the Cloud Run environment variable limit.')
    legacy_sites = _controller_sites(controller, supplied)
    sites = None if args.manager_only else (legacy_sites if legacy_sites is not None else ([] if tenants else None))
    app_host = args.app_host or prior.get('AGOGE_APP_ORIGIN', '').removeprefix('https://') or 'app.agoge-labs.com'
    hostname = args.hostname or prior.get('AGOGE_WIREGUARD_HOSTNAME') or 'wg.agoge-labs.com'
    if sites is not None and hostname != 'wg.agoge-labs.com':
        raise AgogeValidationError('Managed physical labs require the fixed wg.agoge-labs.com endpoint.')
    network = args.network or prior.get('AGOGE_WIREGUARD_NETWORK') or 'default'
    subnet = args.subnet or prior.get('AGOGE_WIREGUARD_SUBNET') or None
    dns_zone = args.dns_zone or prior.get('AGOGE_WIREGUARD_DNS_ZONE') or None
    if not re.fullmatch(DNS_HOST, app_host) or not re.fullmatch(DNS_HOST, hostname):
        raise AgogeValidationError('The configured shared hostnames are invalid.')
    mqtt = args.mqtt_instance or prior.get('AGOGE_MQTT_INSTANCE')
    mqtt_zone = args.mqtt_zone or prior.get('AGOGE_MQTT_ZONE')
    mqtt_tenants = parse_tenants(controller.get('AGOGE_MQTT_TENANTS')) if supplied_mqtt is None else supplied_mqtt
    if supplied_mqtt is not None:
        _check_controller_tenants(project, supplied_mqtt)
        if len(json.dumps(supplied_mqtt, separators=(',', ':')).encode()) > 32768:
            raise AgogeValidationError('The MQTT tenant list exceeds the Cloud Run environment variable limit.')
    if mqtt_tenants and not (mqtt and mqtt_zone):
        raise AgogeValidationError('Register the MQTT broker VM and its zone before authorizing MQTT tenants.')
    if (args.manager_only and mqtt_tenants and args.mqtt_instance
            and (mqtt, mqtt_zone) != (controller.get('AGOGE_MQTT_INSTANCE'), controller.get('AGOGE_MQTT_ZONE'))):
        raise AgogeValidationError('Use a full deployment to move the managed MQTT broker.')
    initial_access = not prior or prior.get('_initial_access_pending', False)
    admins = args.admin or []
    if initial_access and not admins:
        if prior:
            admins = (prior.get('AGOGE_INITIAL_ADMINS') or '').split()
        elif account_email and '@' in account_email and not account_email.endswith('gserviceaccount.com'):
            admins = [f'user:{account_email}']
        if not admins:
            raise AgogeValidationError('Set --admin user:EMAIL or --admin group:EMAIL for initial IAP access.')
    number = _gcloud('projects', 'describe', project, '--format=value(projectNumber)')
    if not number.isdigit():
        raise AgogeValidationError('Cannot resolve the shared project number for IAP.')
    manager_host = f'{MANAGER_SERVICE}-{number}.{region}.run.app'
    saved_alias = prior.get('AGOGE_MANAGER_HOST')
    if saved_alias and args.manager_host and args.manager_host != saved_alias:
        raise AgogeValidationError('Move the existing manager hostname separately before assigning another alias.')
    alias_host = args.manager_host or saved_alias
    if alias_host and (not re.fullmatch(DNS_HOST, alias_host) or alias_host in {app_host, manager_host}):
        raise AgogeValidationError('The manager alias must be a dedicated hostname separate from the app and run.app hosts.')
    routing = SharedRootRouting(project, app_host, manager_host, args.url_map or prior.get('AGOGE_SHARED_URL_MAP'),
                                region=region, alias_host=alias_host)
    routing.preflight()
    mqtt_target = None
    if mqtt:
        if not mqtt_zone:
            raise AgogeValidationError('Supply the MQTT instance and zone to repair its saved configuration.')
        field = 'id' if mqtt_tenants and not args.manager_only else 'name'
        instance = _gcloud('compute', 'instances', 'describe', mqtt, '--zone', mqtt_zone, '--project', project,
                           f'--format=value({field})')
        if field == 'id':
            if not re.fullmatch(r'[1-9][0-9]{0,19}', instance):
                raise AgogeValidationError('Could not resolve the MQTT broker VM’s numeric instance ID.')
            saved_id = controller.get('AGOGE_MQTT_INSTANCE_ID')
            if saved_id and saved_id != instance and not args.mqtt_instance:
                raise AgogeValidationError('The broker VM changed. Explicitly register its instance and zone.')
            mqtt_target = (mqtt, mqtt_zone, instance)
    if args.manager_only:
        role = _gcloud('compute', 'instances', 'describe', INSTANCE, '--zone', zone, '--project', project,
                       '--format=value(labels.agoge-role)')
        if role != 'wireguard-hub':
            raise AgogeValidationError(f'{INSTANCE} is missing the shared WireGuard ownership label.')
    else:
        dns_zone = dns_zone or _public_zone(project, hostname)
        ui.info(f'Provisioning {INSTANCE} and {hostname} in {project}.')
        provision_shared_wireguard_hub(project=project, zone=zone, dns_zone=dns_zone, network=network,
                                      subnet=subnet, hostname=hostname, first_start_script=hook,
                                      managed_links=sites is not None)

    vms = [(INSTANCE, zone)]
    if mqtt:
        vms.append((mqtt, mqtt_zone))
    runtime = _ensure_runtime_rights(project, vms)
    distribution_enabled = (args.enable_catalog_distribution
                            or prior.get('AGOGE_CATALOG_DISTRIBUTION') == 'enabled')
    writable_children = _ensure_child_rights(project, runtime, distribution_enabled=distribution_enabled)
    env = {
        'AGOGE_SHARED_PROJECT': project,
        'AGOGE_PUBLIC_ORIGIN': 'https://' + (alias_host or manager_host),
        'AGOGE_APP_ORIGIN': 'https://' + app_host,
        'AGOGE_MANAGER_HOST': alias_host or '',
        'AGOGE_SHARED_URL_MAP': routing.url_map,
        'AGOGE_WIREGUARD_HOSTNAME': hostname,
        'AGOGE_WIREGUARD_DNS_ZONE': dns_zone or '',
        'AGOGE_WIREGUARD_NETWORK': network,
        'AGOGE_WIREGUARD_SUBNET': subnet or '',
        'AGOGE_IAP_AUDIENCE': f'/projects/{number}/locations/{region}/services/{MANAGER_SERVICE}',
        'AGOGE_WIREGUARD_INSTANCE': INSTANCE,
        'AGOGE_WIREGUARD_ZONE': zone,
        'AGOGE_MQTT_INSTANCE': mqtt or '',
        'AGOGE_MQTT_ZONE': mqtt_zone or '',
        'AGOGE_CATALOG_DISTRIBUTION': 'enabled' if distribution_enabled else 'disabled',
        'AGOGE_CATALOG_CHILDREN': ' '.join(writable_children),
    }
    if tenants:
        env['AGOGE_HUB_TENANTS'] = json.dumps(tenants, separators=(',', ':'))
        env['AGOGE_HUB_SITES'] = json.dumps(legacy_sites or [], separators=(',', ':'))
    labels = 'agoge-role=shared-manager'
    if initial_access:
        # Persist the intended first administrators until all their grants succeed.
        labels += ',agoge-initial-access=pending'
        env['AGOGE_INITIAL_ADMINS'] = ' '.join(admins)
    ui.info('Building the shared manager and enabling Identity-Aware Proxy.')
    builder = _ensure_service_account(project, 'agoge-shared-build', 'Agoge shared manager source builds')
    _bind_after_iam_propagation(
        'projects', 'add-iam-policy-binding', project, '--role', 'roles/run.builder',
        '--member', 'serviceAccount:' + builder, '--condition=None',
        missing=f'Service account {builder} does not exist',
    )
    if not args.manager_only and (sites is not None or mqtt_target or supplied_mqtt is not None):
        controller_options = {'tenants': tenants, 'hub_key': hub_key} if tenants or hub_key else {}
        if mqtt_target:
            controller_options.update(mqtt_target=mqtt_target, mqtt_tenants=mqtt_tenants)
        _deploy_controller(project, number, region, zone, sites or [], builder, runtime, **controller_options)
    _gcloud('beta', 'services', 'identity', 'create', '--service=iap.googleapis.com', '--project', project)
    ingress = 'internal-and-cloud-load-balancing' if alias_host else 'all'
    values = [f'{key}={value}' for key, value in env.items()]
    delimiter = ','
    if any(delimiter in value for value in values):
        delimiter = '|'
        while any(delimiter in value for value in values):
            delimiter += '|'
    encoded_env = delimiter.join(values)
    if delimiter != ',':
        encoded_env = f'^{delimiter}^{encoded_env}'
    _gcloud('run', 'deploy', MANAGER_SERVICE, '--project', project, '--region', region, '--source', str(SOURCE),
            '--build-service-account', f'projects/{project}/serviceAccounts/{builder}',
            '--service-account', runtime, '--no-allow-unauthenticated', '--iap', '--ingress', ingress,
            f'--update-labels={labels}',
            '--update-env-vars', encoded_env)
    _gcloud('run', 'services', 'add-iam-policy-binding', MANAGER_SERVICE, '--project', project, '--region', region,
            '--member', f'serviceAccount:service-{number}@gcp-sa-iap.iam.gserviceaccount.com',
            '--role', 'roles/run.invoker')
    for admin in admins:
        _gcloud('iap', 'web', 'add-iam-policy-binding', '--resource-type=cloud-run', '--service', MANAGER_SERVICE,
                '--region', region, '--project', project, '--role=roles/iap.httpsResourceAccessor', '--member', admin)
    if initial_access:
        _gcloud('run', 'services', 'update', MANAGER_SERVICE, '--project', project, '--region', region,
                '--remove-labels=agoge-initial-access', '--remove-env-vars=AGOGE_INITIAL_ADMINS')
    # Source deployment waits for readiness but an existing traffic split can leave an older revision serving.
    _gcloud('run', 'services', 'update-traffic', MANAGER_SERVICE, '--to-latest', '--region', region, '--project', project)
    service = discovery.build('run', 'v2', cache_discovery=False).projects().locations().services().get(
        name=f'projects/{project}/locations/{region}/services/{MANAGER_SERVICE}').execute()
    if not service.get('iapEnabled') or not SharedLoadBalancer._run_service_ready(service):
        raise AgogeValidationError('Shared manager has not reached IAP-protected readiness. Rerun setup after checking Cloud Run.')
    sync_releases(project)
    routing.publish()
    ui.success(f'Open https://{app_host}/ to manage the shared servers.')


def cli(argv=None):
    args = _parser().parse_args(argv)
    _validate(args)
    auth = GcloudEnvironmentManager(load_configurations=False)
    auth.ensure_credentials(quota_project=args.project)
    _run(args, auth.get_current_account())


def _run(args, account_email):
    try:
        deploy(args, account_email)
    except (HttpError, GoogleAPIError, ValueError, OSError, RuntimeError, TimeoutError) as exc:
        raise AgogeValidationError(f'Application hub setup did not finish: {exc}') from exc


def _prompt_options(action):
    if action == 1:
        argv = ['--prepare-only']
        zone = ui.prompt(f'Planned VM zone [{DEFAULT_ZONE}]. New databases use its region:').strip()
        if zone:
            argv.extend(['--zone', zone])
        return argv

    argv = ['--manager-only'] if action == 3 else []
    ui.info('Use setup.py shared-servers --help for custom DNS and network settings.')
    zone = ui.prompt(f'WireGuard zone [Enter keeps current zone, initially {DEFAULT_ZONE}]:').strip()
    if zone:
        argv.extend(['--zone', zone])
    admin = ui.prompt('IAP administrator email [current account on first install]:').strip()
    if admin:
        argv.extend(['--admin', admin if ':' in admin else 'user:' + admin])
    mqtt = ui.prompt('Existing shared MQTT instance [Enter keeps current setting]:').strip()
    if mqtt:
        argv.extend(['--mqtt-instance', mqtt, '--mqtt-zone', ui.prompt('MQTT zone:').strip()])
    if action == 6:
        path = ui.prompt('Physical lab allowlist JSON file (replaces existing list):').strip()
        if not path:
            raise AgogeValidationError('Supply a site list, or select the normal deployment to retain existing sites.')
        argv.extend(['--hub-sites', path])
    if action in (2, 6):
        hook = ui.prompt('Optional WireGuard first-start Bash file [Enter for built-in bootstrap only]:').strip()
        if hook:
            argv.extend(['--first-start-script', hook])
    return argv


def interactive(account_email, *, standalone=False):
    """Run hub operations with the authenticated operator. Return True to reload the tenant picker."""
    project = configured_shared_project()
    options = {
        1: 'Prepare APIs and Firestore',
        2: 'Deploy the shared manager and WireGuard hub',
        3: 'Update the manager or register an existing MQTT server',
        4: 'Manage shared labs and server images',
        5: 'Create and install a new tenant project',
        6: 'Deploy or update hub-connected physical labs from a site list',
    }
    if not standalone:
        options[0] = 'Back to environments'
    options[99] = 'Exit'
    while True:
        ui.menu(f'Manage the application hub · {project}', options.items())
        action = get_user_selection(valid_choices=list(options))
        if action in (0, 99):
            return action == 0
        try:
            if action == 4:
                SharedLabManager(parent_project_id=project).run()
            elif action == 5:
                # Check the registry before creating a billable tenant project.
                ProjectMenu().configurations()
                ProjectManager(db_project=project).create()
            else:
                _run(_parser().parse_args(_prompt_options(action)), account_email)
        except AgogeValidationError as exc:
            ui.error(exc)
        except (GoogleAPIError, RuntimeError, subprocess.CalledProcessError) as exc:
            ui.error(f'Hub operation failed in {project}. {exc}')
