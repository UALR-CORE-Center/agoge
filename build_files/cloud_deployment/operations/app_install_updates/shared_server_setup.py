"""Deploy the shared servers independently of an Agoge tenant installation."""

import argparse
import re
import shutil
import subprocess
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
from .hub_firebase import ensure_hub_firebase
from .hub_firestore import MANAGEMENT_DATABASE, ensure_hub_databases
from .shared_load_balancer import SharedLoadBalancer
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
FIREBASE_APIS = ('firebase.googleapis.com', 'identitytoolkit.googleapis.com')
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


def _parser():
    parser = argparse.ArgumentParser(
        prog='python setup.py shared-servers',
        description='Prepare the application hub or deploy the shared server manager at the app root '
                    'and install the WireGuard hub. '
                    'This operation runs in the central project independently of the tenant menu.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('--project', default=configured_shared_project(),
                        help='Must match the configured shared project (AGOGE_SHARED_SERVICES_PROJECT).')
    parser.add_argument('--zone', help='Zone for the WireGuard VM and region for new databases (initially us-central1-a).')
    parser.add_argument('--prepare-only', action='store_true',
                        help='Enable hub APIs and initialize Firestore without deploying servers, DNS or routing.')
    parser.add_argument('--initialize-firebase', action='store_true',
                        help='Add Firebase and initialize missing Auth with Identity Platform (requires billing). '
                             'The manager uses IAP and does not require Firebase.')
    parser.add_argument('--app-host', help='Existing shared app hostname (initial default app.agoge-labs.com).')
    parser.add_argument('--hostname', help='Public WireGuard hostname (initial default wg.agoge-labs.com).')
    parser.add_argument('--dns-zone', help='Public Cloud DNS zone in the shared project; normally discovered.')
    parser.add_argument('--url-map', help='Shared HTTPS load balancer URL map; normally discovered.')
    parser.add_argument('--network', help='WireGuard VM network in the shared project (initially default).')
    parser.add_argument('--subnet', help='VM subnet in the selected zone’s region.')
    parser.add_argument('--first-start-script', type=Path, help='Optional local UTF-8 Bash hook for a new hub.')
    parser.add_argument('--admin', action='append', help='Grant IAP access to user:EMAIL or group:EMAIL; repeatable.')
    parser.add_argument('--mqtt-instance', help='Name of an existing shared MQTT VM to manage.')
    parser.add_argument('--mqtt-zone', help='Zone of the existing MQTT VM.')
    parser.add_argument('--manager-only', action='store_true',
                        help='Deploy the web manager for an already provisioned hub. Skip VM and DNS setup.')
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


def _prior_settings(project, region):
    api = discovery.build('run', 'v2', cache_discovery=False)
    resource = f'projects/{project}/locations/{region}/services/{MANAGER_SERVICE}'
    service = _maybe(api.projects().locations().services().get(name=resource))
    if service is None:
        return {}
    if service.get('labels', {}).get('agoge-role') != 'shared-manager':
        raise AgogeValidationError(f'{resource} already exists without the shared-manager ownership label.')
    if service.get('defaultUriDisabled'):
        raise AgogeValidationError('Enable the dedicated run.app URL before publishing the manager.')
    env = service['template']['containers'][0].get('env', [])
    settings = {item['name']: item.get('value') for item in env}
    if service['labels'].get('agoge-initial-access') == 'pending':
        settings['_initial_access_pending'] = True
    return settings


def _ensure_runtime_rights(project, vms):
    account = _ensure_service_account(project, MANAGER_SERVICE, 'Agoge shared server manager')
    member = 'serviceAccount:' + account
    iam = discovery.build('iam', 'v1', cache_discovery=False)
    resource = f'projects/{project}/roles/{READ_ROLE}'
    role = _maybe(iam.projects().roles().get(name=resource))
    if role is None:
        _gcloud('iam', 'roles', 'create', READ_ROLE, '--project', project,
                '--title', 'Inspect Agoge shared server', '--permissions', 'compute.instances.get',
                '--stage', 'GA')
    elif role.get('deleted') or role.get('includedPermissions') != ['compute.instances.get']:
        raise AgogeValidationError(f'{resource} has unexpected permissions or was deleted.')
    for name, zone in vms:
        _gcloud('compute', 'instances', 'add-iam-policy-binding', name, '--project', project,
                '--zone', zone, '--role', resource, '--member', member)
    _gcloud('projects', 'add-iam-policy-binding', project, '--role', 'roles/datastore.user', '--member', member,
            '--condition', f"title={MANAGEMENT_DATABASE},expression=resource.name == "
                           f"'projects/{project}/databases/{MANAGEMENT_DATABASE}'")
    return account


def _validate(args):
    if (args.project != configured_shared_project() or
            not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', args.project)):
        raise AgogeValidationError('Choose the central project using AGOGE_SHARED_SERVICES_PROJECT; '
                                   '--project must match it. Tenant project selection is not used.')
    if args.prepare_only and any((args.manager_only, args.app_host, args.hostname, args.dns_zone,
                                  args.url_map, args.network, args.subnet, args.first_start_script,
                                  args.admin, args.mqtt_instance, args.mqtt_zone)):
        raise AgogeValidationError('--prepare-only accepts only --project, --zone and --initialize-firebase.')
    for host in (args.app_host, args.hostname):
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

    _validate(args)
    hook = args.first_start_script.read_text(encoding='utf-8') if args.first_start_script else None
    project = args.project
    ui.section(f'Prepare the application hub in {project}')
    apis = HUB_APIS + (FIREBASE_APIS if args.initialize_firebase else ())
    _gcloud('services', 'enable', *apis, '--project', project)
    # Preparation also works before there is a VM, a DNS zone or a shared HTTPS load balancer.
    zone = (args.zone or DEFAULT_ZONE) if args.prepare_only else _deployment_zone(args)
    region = zone.rsplit('-', 1)[0]
    ui.info(f'Checking Firestore databases in {project}. New databases will use {region}.')
    ensure_hub_databases(project, region)
    if args.initialize_firebase:
        ensure_hub_firebase(project)
    ui.success(f'Application hub prerequisites are ready in {project}.')
    if args.prepare_only:
        return

    ui.section(f'Deploy shared servers in {project}')
    prior = _prior_settings(project, region)
    app_host = args.app_host or prior.get('AGOGE_APP_ORIGIN', '').removeprefix('https://') or 'app.agoge-labs.com'
    hostname = args.hostname or prior.get('AGOGE_WIREGUARD_HOSTNAME') or 'wg.agoge-labs.com'
    network = args.network or prior.get('AGOGE_WIREGUARD_NETWORK') or 'default'
    subnet = args.subnet or prior.get('AGOGE_WIREGUARD_SUBNET') or None
    dns_zone = args.dns_zone or prior.get('AGOGE_WIREGUARD_DNS_ZONE') or None
    if not re.fullmatch(DNS_HOST, app_host) or not re.fullmatch(DNS_HOST, hostname):
        raise AgogeValidationError('The configured shared hostnames are invalid.')
    mqtt = args.mqtt_instance or prior.get('AGOGE_MQTT_INSTANCE')
    mqtt_zone = args.mqtt_zone or prior.get('AGOGE_MQTT_ZONE')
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
    routing = SharedRootRouting(project, app_host, manager_host, args.url_map or prior.get('AGOGE_SHARED_URL_MAP'))
    routing.preflight()
    if mqtt:
        if not mqtt_zone:
            raise AgogeValidationError('Supply the MQTT instance and zone to repair its saved configuration.')
        _gcloud('compute', 'instances', 'describe', mqtt, '--zone', mqtt_zone, '--project', project,
                '--format=value(name)')
    if args.manager_only:
        role = _gcloud('compute', 'instances', 'describe', INSTANCE, '--zone', zone, '--project', project,
                       '--format=value(labels.agoge-role)')
        if role != 'wireguard-hub':
            raise AgogeValidationError(f'{INSTANCE} is missing the shared WireGuard ownership label.')
    else:
        dns_zone = dns_zone or _public_zone(project, hostname)
        ui.info(f'Provisioning {INSTANCE} and {hostname} in {project}.')
        provision_shared_wireguard_hub(project=project, zone=zone, dns_zone=dns_zone, network=network,
                                      subnet=subnet, hostname=hostname, first_start_script=hook)

    vms = [(INSTANCE, zone)]
    if mqtt:
        vms.append((mqtt, mqtt_zone))
    runtime = _ensure_runtime_rights(project, vms)
    env = {
        'AGOGE_SHARED_PROJECT': project,
        'AGOGE_PUBLIC_ORIGIN': 'https://' + manager_host,
        'AGOGE_APP_ORIGIN': 'https://' + app_host,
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
    }
    labels = 'agoge-role=shared-manager'
    if initial_access:
        # Persist the intended first administrators until all their grants succeed.
        labels += ',agoge-initial-access=pending'
        env['AGOGE_INITIAL_ADMINS'] = ' '.join(admins)
    ui.info('Building the shared manager and enabling Identity-Aware Proxy.')
    builder = _ensure_service_account(project, 'agoge-shared-build', 'Agoge shared manager source builds')
    _gcloud('projects', 'add-iam-policy-binding', project, '--role', 'roles/run.builder',
            '--member', 'serviceAccount:' + builder, '--condition=None')
    _gcloud('beta', 'services', 'identity', 'create', '--service=iap.googleapis.com', '--project', project)
    _gcloud('run', 'deploy', MANAGER_SERVICE, '--project', project, '--region', region, '--source', str(SOURCE),
            '--build-service-account', f'projects/{project}/serviceAccounts/{builder}',
            '--service-account', runtime, '--no-allow-unauthenticated', '--iap', '--ingress', 'all',
            f'--update-labels={labels}',
            '--update-env-vars', ','.join(f'{key}={value}' for key, value in env.items()))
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
        ui.info('The manager uses IAP. Optional Firebase setup adds Firebase and initializes missing '
                'Authentication with Identity Platform, which requires billing.')
        if ui.prompt('Initialize Firebase Authentication too? [y/N]').strip().lower() in ('y', 'yes'):
            argv.append('--initialize-firebase')
        return argv

    argv = ['--manager-only'] if action == 3 else []
    ui.info('Use setup.py shared-servers --help for custom DNS and network settings.')
    zone = ui.prompt(f'WireGuard zone [Enter keeps current zone, initially {DEFAULT_ZONE}]:').strip()
    if zone:
        argv.extend(['--zone', zone])
    admin = ui.prompt('Manager administrator email [current account on first install]:').strip()
    if admin:
        argv.extend(['--admin', admin if ':' in admin else 'user:' + admin])
    mqtt = ui.prompt('Existing shared MQTT instance [Enter keeps current setting]:').strip()
    if mqtt:
        argv.extend(['--mqtt-instance', mqtt, '--mqtt-zone', ui.prompt('MQTT zone:').strip()])
    if action == 2:
        hook = ui.prompt('Optional WireGuard first-start Bash file [Enter for built-in bootstrap only]:').strip()
        if hook:
            argv.extend(['--first-start-script', hook])
    return argv


def interactive(account_email, *, standalone=False):
    """Run hub operations with the authenticated operator. Return True to reload the tenant picker."""
    project = configured_shared_project()
    options = {
        1: 'Prepare APIs and Firestore, with optional Firebase Authentication',
        2: 'Deploy the shared manager and WireGuard hub',
        3: 'Update the manager or register an existing MQTT server',
        4: 'Manage shared labs and server images',
        5: 'Create and install a new tenant project',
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
