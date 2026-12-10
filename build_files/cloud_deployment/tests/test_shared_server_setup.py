import importlib.util
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from google.api_core.exceptions import NotFound

from cloud_deployment.operations.app_install_updates import shared_server_setup as setup
from cloud_deployment.operations.app_install_updates import shared_wireguard_hub
from cloud_deployment.operations.app_install_updates.shared_root_routing import SharedRootRouting
from common.exceptions import AgogeValidationError


HOST = 'app.agoge-labs.com'
MANAGER = 'agoge-shared-manager-12345.us-central1.run.app'
TENANT = 'projects/other-project/global/backendServices/tenant'
ALIAS = 'hub.agoge-labs.com'
HUB_BACKEND = 'projects/shared-project/global/backendServices/agoge-shared-manager'


def root_routing(alias=None):
    routing = object.__new__(SharedRootRouting)
    routing.project = 'shared-project'
    routing.host = HOST
    routing.manager_host = MANAGER
    routing.alias_host = alias
    return routing


def test_app_root_merge_only_adds_exact_entry_and_retains_other_routes():
    routing = root_routing()
    current = {'defaultService': 'fallback', 'hostRules': [
        {'hosts': [HOST], 'pathMatcher': 'app'},
        {'hosts': ['api.agoge-labs.com'], 'pathMatcher': 'api'}],
        'pathMatchers': [{'name': 'app', 'defaultService': 'fallback',
                          'pathRules': [{'paths': ['/test', '/test/*'], 'service': TENANT}]},
                         {'name': 'api', 'defaultService': 'api-fallback'}]}
    result = routing._merge_routes(current, {HOST: MANAGER})
    expected = deepcopy(current)
    expected['pathMatchers'][0]['pathRules'].append({'paths': ['/'], 'urlRedirect': {
        'hostRedirect': MANAGER, 'pathRedirect': '/', 'redirectResponseCode': 'FOUND', 'stripQuery': True}})
    assert result == expected
    assert routing._merge_routes(result, {HOST: MANAGER}) == expected
    assert len(current['pathMatchers'][0]['pathRules']) == 1
    for rules in ([{'hosts': [HOST, 'api.agoge-labs.com'], 'pathMatcher': 'app'}],
                  [{'hosts': [HOST], 'pathMatcher': 'app'}, {'hosts': ['*'], 'pathMatcher': 'app'}]):
        with pytest.raises(ValueError, match='shared with other hosts'):
            routing._merge_routes(dict(current, hostRules=rules), {HOST: MANAGER})
    current['pathMatchers'][0]['pathRules'].append({'paths': ['/'], 'service': TENANT})
    with pytest.raises(ValueError, match='owns /'):
        routing._merge_routes(current, {HOST: MANAGER})


def test_redirect_probe_uses_absolute_location_and_no_service():
    routing = root_routing()
    routing._validate_probes = Mock()
    routing._validate({}, {HOST: MANAGER})
    probe = routing._validate_probes.call_args.args[1][0]
    assert probe['expectedOutputUrl'] == 'http://' + MANAGER + '/'
    assert probe['expectedRedirectResponseCode'] == 302
    assert probe['host'] == HOST and probe['path'] == '/'
    assert 'service' not in probe


def test_manager_alias_migrates_the_owned_root_and_only_takes_its_own_host():
    routing = root_routing(ALIAS)
    current = {
        'hostRules': [{'hosts': [HOST], 'pathMatcher': 'app'}],
        'pathMatchers': [{'name': 'app', 'defaultService': 'fallback', 'pathRules': [
            {'paths': ['/test-dev', '/test-dev/*'], 'service': TENANT},
            {'paths': ['/'], 'urlRedirect': {'hostRedirect': MANAGER, 'pathRedirect': '/',
                                           'redirectResponseCode': 'FOUND', 'stripQuery': True}},
        ]}],
    }
    targets = routing._targets()
    merged = routing._merge_routes(current, targets)
    assert merged['pathMatchers'][0]['pathRules'][0] == current['pathMatchers'][0]['pathRules'][0]
    assert merged['pathMatchers'][0]['pathRules'][1]['urlRedirect']['hostRedirect'] == ALIAS
    assert current['pathMatchers'][0]['pathRules'][1]['urlRedirect']['hostRedirect'] == MANAGER
    alias_matcher = merged['pathMatchers'][1]
    assert merged['hostRules'][1] == {'hosts': [ALIAS], 'pathMatcher': alias_matcher['name']}
    assert alias_matcher['defaultService'] == HUB_BACKEND
    assert routing._merge_routes(merged, targets) == merged
    alias_matcher['defaultService'] = TENANT
    with pytest.raises(ValueError, match=f'owns {ALIAS}'):
        routing._merge_routes(merged, targets)


def test_alias_uses_load_balancer_ingress_with_direct_cloud_run_iap(cloud):
    routing, prior, gcloud, _, _ = cloud
    prior.return_value = {'AGOGE_MANAGER_HOST': ALIAS, 'AGOGE_APP_ORIGIN': 'https://' + HOST}
    setup.deploy(setup._parser().parse_args(['--manager-only']), 'operator@example.edu')
    run = next(entry.args for entry in gcloud.call_args_list if entry.args[:2] == ('run', 'deploy'))
    assert run[run.index('--ingress') + 1] == 'internal-and-cloud-load-balancing'
    assert '--iap' in run and '--no-allow-unauthenticated' in run
    env = dict(x.split('=', 1) for x in run[run.index('--update-env-vars') + 1].split(','))
    assert env['AGOGE_PUBLIC_ORIGIN'] == 'https://' + ALIAS
    assert env['AGOGE_MANAGER_HOST'] == ALIAS
    assert env['AGOGE_APP_ORIGIN'] == 'https://' + HOST
    routing.preflight.assert_called_once()
    routing.publish.assert_called_once()


def test_refuses_tenant_origin_for_manager_alias(cloud):
    args = setup._parser().parse_args(['--manager-only', '--manager-host', HOST])
    with pytest.raises(AgogeValidationError, match='dedicated hostname'):
        setup.deploy(args, 'operator@example.edu')
    cloud[0].preflight.assert_not_called()


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setenv('AGOGE_SHARED_SERVICES_PROJECT', 'shared-project')
    routing = Mock(url_map='shared-map')
    monkeypatch.setattr(setup, 'SharedRootRouting', Mock(return_value=routing))
    prior = Mock(return_value={})
    monkeypatch.setattr(setup, '_prior_settings', prior)
    monkeypatch.setattr(setup, '_service_settings', Mock(return_value={}))
    def result(*args):
        if args[:2] == ('projects', 'describe'):
            return '12345'
        if args[-1] == '--format=value(labels.agoge-role)':
            return 'wireguard-hub'
        return ''

    gcloud = Mock(side_effect=result)
    monkeypatch.setattr(setup, '_gcloud', gcloud)
    monkeypatch.setattr(setup, 'ensure_hub_databases', Mock())
    monkeypatch.setattr(setup, 'sync_releases', Mock())
    provision = Mock()
    monkeypatch.setattr(shared_wireguard_hub, 'provision_shared_wireguard_hub', provision)
    monkeypatch.setattr(setup, '_ensure_runtime_rights', Mock(return_value='runtime@example.com'))
    monkeypatch.setattr(setup, '_ensure_child_rights', Mock(return_value=[]))
    monkeypatch.setattr(setup, '_ensure_service_account', Mock(return_value='builder@example.com'))
    monkeypatch.setattr(setup, '_public_zone', Mock(return_value='managed-zone'))
    api = Mock()
    api.projects().locations().services().get().execute.return_value = {
        'iapEnabled': True, 'terminalCondition': {'state': 'CONDITION_SUCCEEDED'}, 'generation': 1,
        'observedGeneration': 1, 'latestReadyRevision': 'current', 'latestCreatedRevision': 'current',
        'trafficStatuses': [{'type': 'TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST', 'percent': 100}]}
    monkeypatch.setattr(setup.discovery, 'build', Mock(return_value=api))
    return routing, prior, gcloud, provision, api


def test_wrong_project_or_partial_mqtt_stops_before_mutations(cloud):
    for argv in (['--project', 'tenant-project'], ['--mqtt-zone', 'us-central1-a'],
                 ['--admin', 'allUsers'], ['--mqtt-instance', 'agoge-wireguard-hub', '--mqtt-zone', 'us-central1-a']):
        with pytest.raises(AgogeValidationError):
            setup.deploy(setup._parser().parse_args(argv), 'admin@example.edu')
    cloud[2].assert_not_called()
    setup.ensure_hub_databases.assert_not_called()


def test_catalog_access_requires_matching_registered_child_environment(monkeypatch):
    hub = 'shared-project'
    account = 'manager@shared-project.iam.gserviceaccount.com'
    api = Mock()
    documents = api.projects().databases().documents()
    documents.listDocuments().execute.return_value = {'documents': [
        {'name': f'projects/{hub}/databases/agoge-v1/documents/project-info/{project}',
         'fields': {'project_name': {'stringValue': project}}}
        for project in (hub, 'real-child', 'unrelated-child')
    ]}
    documents.listDocuments_next.return_value = None
    configs = []
    for project, parent in (('real-child', hub), ('unrelated-child', 'another-hub')):
        fields = {key: {'stringValue': value} for key, value in {
            'project': project, 'parent_project': parent, 'region': 'us-central1',
        }.items()}
        fields['shared_load_balancer'] = {'mapValue': {'fields': {'react_service': {'stringValue': 'custom-react'}}}}
        configs.append({'fields': fields})
    documents.get().execute.side_effect = configs
    monkeypatch.setattr(setup.discovery, 'build', Mock(return_value=api))
    iam = Mock()
    run = Mock()
    monkeypatch.setattr(setup, '_bind_after_iam_propagation', iam)
    monkeypatch.setattr(setup, '_gcloud', run)

    assert setup._ensure_child_rights(hub, account, distribution_enabled=True) == ['real-child']
    assert [(entry.args[2], entry.args[4]) for entry in iam.call_args_list] == [
        (hub, 'roles/datastore.viewer'), ('real-child', 'roles/datastore.user'),
    ]
    assert "projects/real-child/databases/agoge-v1" in iam.call_args.args[-1]
    assert [entry.args[3] for entry in run.call_args_list] == ['custom-react', 'agoge-api']


def test_first_install_builds_scoped_service_after_validating_route(cloud, tmp_path):
    routing, prior, gcloud, provision, api = cloud
    hook = tmp_path / 'on-first-start.sh'
    hook.write_text('echo test\n')
    args = setup._parser().parse_args(['--first-start-script', str(hook), '--admin', 'group:admins@example.edu',
                                      '--mqtt-instance', 'existing-broker', '--mqtt-zone', 'us-central1-b'])
    setup.deploy(args, 'operator@example.edu')
    setup.sync_releases.assert_called_once_with('shared-project')
    provision.assert_called_once_with(project='shared-project', zone='us-central1-a', hostname='wg.agoge-labs.com',
                                      dns_zone='managed-zone', subnet=None, network='default', first_start_script='echo test\n', managed_links=False)
    calls = [call.args for call in gcloud.call_args_list]
    run = next(call for call in calls if call[:2] == ('run', 'deploy'))
    assert '--iap' in run and '--no-allow-unauthenticated' in run
    assert 'all' == run[run.index('--ingress') + 1]
    assert run[run.index('--build-service-account') + 1] == 'projects/shared-project/serviceAccounts/builder@example.com'
    assert any('roles/run.builder' in call and 'serviceAccount:builder@example.com' in call for call in calls)
    env = dict(x.split('=', 1) for x in run[run.index('--update-env-vars') + 1].split(','))
    assert env['AGOGE_SHARED_PROJECT'] == 'shared-project'
    assert env['AGOGE_PUBLIC_ORIGIN'] == 'https://agoge-shared-manager-12345.us-central1.run.app'
    assert env['AGOGE_APP_ORIGIN'] == 'https://app.agoge-labs.com'
    assert env['AGOGE_IAP_AUDIENCE'] == '/projects/12345/locations/us-central1/services/agoge-shared-manager'
    assert env['AGOGE_MQTT_INSTANCE'] == 'existing-broker'
    assert any('group:admins@example.edu' in call for call in calls)
    assert all('echo test' not in arg for call in calls for arg in call)
    routing.preflight.assert_called_once()
    routing.publish.assert_called_once()


def test_manager_only_update_preserves_broker_and_never_provisions_hub(cloud):
    routing, prior, gcloud, provision, api = cloud
    prior.return_value = {'AGOGE_MQTT_INSTANCE': 'existing-broker', 'AGOGE_MQTT_ZONE': 'us-central1-c',
                          'AGOGE_APP_ORIGIN': 'https://app.example.edu'}
    setup.deploy(setup._parser().parse_args(['--manager-only']), 'operator@example.edu')
    args = next(call.args for call in gcloud.call_args_list if call.args[:2] == ('run', 'deploy'))
    env = args[args.index('--update-env-vars') + 1]
    assert 'AGOGE_MQTT_INSTANCE=existing-broker' in env and 'AGOGE_MQTT_ZONE=us-central1-c' in env
    assert 'AGOGE_APP_ORIGIN=https://app.example.edu' in env
    assert all(call.args[:2] != ('iap', 'web') for call in gcloud.call_args_list)
    provision.assert_not_called()


def test_unprotected_run_service_never_publishes_root(cloud):
    routing, _, _, _, api = cloud
    api.projects().locations().services().get().execute.return_value['iapEnabled'] = False
    with pytest.raises(AgogeValidationError, match='IAP-protected'):
        setup.deploy(setup._parser().parse_args(['--manager-only']), 'operator@example.edu')
    routing.publish.assert_not_called()

def test_existing_zone_is_reused_and_conflict_aborts(cloud):
    routing, prior, gcloud, provision, _ = cloud
    default_result = gcloud.side_effect
    gcloud.side_effect = lambda *args: ('us-west1-b' if args[:3] == ('compute', 'instances', 'list')
                                        else default_result(*args))
    setup.deploy(setup._parser().parse_args([]), 'operator@example.edu')
    prior.assert_called_once_with('shared-project', 'us-west1')
    setup.ensure_hub_databases.assert_called_once_with('shared-project', 'us-west1')
    assert provision.call_args.kwargs['zone'] == 'us-west1-b'
    provision.reset_mock()
    with pytest.raises(AgogeValidationError, match='already exists in us-west1-b'):
        setup.deploy(setup._parser().parse_args(['--zone', 'us-central1-a']), 'operator@example.edu')
    provision.assert_not_called()


def test_manager_only_checks_ownership_before_registration(cloud):
    routing, _, gcloud, provision, _ = cloud
    gcloud.side_effect = lambda *args: '12345' if args[:2] == ('projects', 'describe') else ''
    with pytest.raises(AgogeValidationError, match='ownership label'):
        setup.deploy(setup._parser().parse_args(['--manager-only']), 'operator@example.edu')
    provision.assert_not_called()
    routing.publish.assert_not_called()


def test_default_admin_uses_active_account_after_interactive_login(monkeypatch):
    monkeypatch.setenv('AGOGE_SHARED_SERVICES_PROJECT', 'shared-project')
    auth = Mock()
    auth.ensure_credentials.side_effect = lambda **kwargs: setattr(auth.get_current_account, 'return_value', 'new@example.edu')
    monkeypatch.setattr(setup, 'GcloudEnvironmentManager', Mock(return_value=auth))
    deploy = Mock()
    monkeypatch.setattr(setup, 'deploy', deploy)
    setup.cli([])
    assert deploy.call_args.args[1] == 'new@example.edu'


def test_interrupted_initial_deploy_preserves_intended_group_and_resumes_grant(cloud):
    _, prior, gcloud, _, _ = cloud
    prior.return_value = {'_initial_access_pending': True, 'AGOGE_INITIAL_ADMINS': 'group:admins@example.edu'}
    setup.deploy(setup._parser().parse_args(['--manager-only']), 'different-operator@example.edu')
    grants = [call.args for call in gcloud.call_args_list if call.args[:2] == ('iap', 'web')]
    assert len(grants) == 1
    assert 'group:admins@example.edu' in grants[0]
    assert any('--remove-labels=agoge-initial-access' in call.args for call in gcloud.call_args_list)


def test_firebase_setup_flag_is_rejected_before_auth_or_mutations(cloud, monkeypatch):
    monkeypatch.setattr(setup, 'GcloudEnvironmentManager', Mock())
    assert 'firebase' not in setup._parser().format_help().lower()
    with pytest.raises(SystemExit) as error:
        setup.cli(['--prepare-only', '--initialize-firebase'])
    assert error.value.code == 2
    setup.GcloudEnvironmentManager.assert_not_called()
    cloud[2].assert_not_called()
    setup.ensure_hub_databases.assert_not_called()


def test_prepare_only_works_before_a_tenant_network_or_server_exists(cloud, monkeypatch):
    routing, prior, gcloud, provision, _ = cloud
    auth = Mock()
    monkeypatch.setattr(setup, 'GcloudEnvironmentManager', Mock(return_value=auth))
    events = Mock()
    events.attach_mock(gcloud, 'gcloud')
    events.attach_mock(setup.ensure_hub_databases, 'firestore')
    setup.cli(['--prepare-only', '--zone', 'us-west1-b'])

    setup.GcloudEnvironmentManager.assert_called_once_with(load_configurations=False)
    auth.ensure_credentials.assert_called_once_with(quota_project='shared-project')
    services = gcloud.call_args.args
    assert services[:2] == ('services', 'enable')
    assert services[-2:] == ('--project', 'shared-project')
    assert {'firestore.googleapis.com', 'run.googleapis.com', 'iap.googleapis.com',
            'cloudbuild.googleapis.com', 'iam.googleapis.com', 'compute.googleapis.com',
            'dns.googleapis.com', 'artifactregistry.googleapis.com'} <= set(services)
    assert {'firebase.googleapis.com', 'identitytoolkit.googleapis.com'}.isdisjoint(services)
    assert events.mock_calls == [call.gcloud(*services), call.firestore('shared-project', 'us-west1')]
    for operation in (prior, setup.SharedRootRouting, routing.preflight, setup._public_zone,
                      provision, setup._ensure_service_account, setup._ensure_runtime_rights):
        operation.assert_not_called()


@pytest.mark.parametrize('flag', [['--manager-only'], ['--admin', 'user:a@example.edu'],
                                  ['--network', 'custom-network'], ['--project', 'tenant-project']])
def test_prepare_only_rejects_deployment_arguments_before_changes(cloud, flag):
    with pytest.raises(AgogeValidationError):
        setup.deploy(setup._parser().parse_args(['--prepare-only', *flag]), None)
    cloud[2].assert_not_called()
    setup.ensure_hub_databases.assert_not_called()


def test_default_deployment_prepares_databases_before_dns_and_routing_without_firebase(cloud):
    routing, prior, gcloud, provision, _ = cloud
    setup.ensure_hub_databases.side_effect = AgogeValidationError('wrong database mode')
    with pytest.raises(AgogeValidationError, match='wrong database mode'):
        setup.deploy(setup._parser().parse_args([]), 'admin@example.edu')
    assert gcloud.call_args_list[0].args[:2] == ('services', 'enable')
    setup.ensure_hub_databases.assert_called_once_with('shared-project', 'us-central1')
    prior.assert_not_called()
    routing.preflight.assert_not_called()
    provision.assert_not_called()


def test_setup_reaches_fresh_hub_then_reloads_registry_without_switching_to_hub(monkeypatch, cloud):
    spec = importlib.util.spec_from_file_location('agoge_setup', Path(__file__).resolve().parents[3] / 'setup.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    manager = setup.GcloudEnvironmentManager(load_configurations=False)
    manager.get_current_account = Mock(return_value='operator@example.edu')
    manager.set_account = Mock(return_value='operator@example.edu')
    manager.ensure_credentials = Mock()
    manager.switch_environment = Mock(return_value='child-project')
    monkeypatch.setattr(cli, 'GcloudEnvironmentManager', Mock(return_value=manager))
    registry = Mock(side_effect=[NotFound('Database agoge-v1 does not exist'),
                                 {'Child': {'project_id': 'child-project'}}])
    monkeypatch.setattr(setup.ProjectMenu, 'configurations', registry)
    monkeypatch.setattr(setup.ProjectMenu, '__init__', lambda self: None)
    # Hub only → prepare → default region → back → new child → exit.
    monkeypatch.setattr(setup.ui, 'prompt', Mock(side_effect=['1', '1', '', '0', '1', '99']))
    monkeypatch.setattr('sys.argv', ['setup.py'])
    cli.main()
    manager.ensure_credentials.assert_called_once_with(account='operator@example.edu',
                                                        quota_project='shared-project', force=False)
    setup.ensure_hub_databases.assert_called_once_with('shared-project', 'us-central1')
    assert registry.call_count == 2
    manager.switch_environment.assert_called_once_with('Child')
    assert all('Shared Lab' not in cli.category_menu[c]['label'] for c in cli.get_main_menu_categories())


def test_manage_shared_labs_or_create_first_tenant_from_hub(monkeypatch, cloud):
    monkeypatch.setattr(setup, 'SharedLabManager', Mock())
    monkeypatch.setattr(setup, 'ProjectManager', Mock())
    monkeypatch.setattr(setup, 'ProjectMenu', Mock())
    monkeypatch.setattr(setup.ui, 'prompt', Mock(side_effect=['4', '5', '99']))
    assert setup.interactive('operator@example.edu') is False
    setup.SharedLabManager.assert_called_once_with(parent_project_id='shared-project')
    setup.SharedLabManager.return_value.run.assert_called_once()
    setup.ProjectMenu.return_value.configurations.assert_called_once()
    setup.ProjectManager.assert_called_once_with(db_project='shared-project')
    setup.ProjectManager.return_value.create.assert_called_once()
    cloud[2].assert_not_called()


def test_failed_preparation_returns_to_hub_menu_and_skips_deployment(monkeypatch, cloud):
    monkeypatch.setattr(setup.ui, 'prompt', Mock(side_effect=['1', '', '0']))
    monkeypatch.setattr(setup.ui, 'error', Mock())
    setup.ensure_hub_databases.side_effect = AgogeValidationError('No access')
    assert setup.interactive('operator@example.edu') is True
    assert 'No access' in str(setup.ui.error.call_args.args[0])
    cloud[3].assert_not_called()


@pytest.mark.parametrize('argv', [[], ['--task', '0']])
def test_legacy_launcher_never_prompts_for_a_tenant_as_the_hub(monkeypatch, argv):
    from shared_resource_manager import shared_resource_manager as legacy

    monkeypatch.setenv('AGOGE_SHARED_SERVICES_PROJECT', 'custom-hub')
    monkeypatch.setattr('sys.argv', ['shared_resource_manager.py', *argv])
    auth = Mock()
    auth.get_current_account.return_value = auth.set_account.return_value = 'admin@example.edu'
    monkeypatch.setattr(legacy, 'GcloudEnvironmentManager', Mock(return_value=auth))
    for operation in ('interactive', 'SharedLabManager', 'DefaultServerImage', 'EnvironmentVariables'):
        monkeypatch.setattr(legacy, operation, Mock())
    legacy.main()
    legacy.GcloudEnvironmentManager.assert_called_once_with(load_configurations=False)
    auth.ensure_credentials.assert_called_once_with(account='admin@example.edu', quota_project='custom-hub')
    auth.switch_environment.assert_not_called()
    auth.select_environment.assert_not_called()
    if argv:
        legacy.interactive.assert_not_called()
        legacy.SharedLabManager.assert_called_once_with(parent_project_id='custom-hub')
        legacy.DefaultServerImage.assert_called_once_with(project='custom-hub')
        legacy.EnvironmentVariables.assert_called_once_with(project='custom-hub')
        legacy.EnvironmentVariables.return_value.run.assert_called_once_with(application_hub=True)
    else:
        legacy.interactive.assert_called_once_with('admin@example.edu', standalone=True)
        legacy.EnvironmentVariables.assert_not_called()


def test_shared_image_sync_refuses_a_saved_tenant_environment(monkeypatch):
    from cloud_deployment.operations.images_and_specs import default_server_image as images

    monkeypatch.setattr(images, 'CloudEnv', Mock(return_value=Mock(project='tenant-project')))
    monkeypatch.setattr(images, 'ComputerImageSync', Mock())
    with pytest.raises(AgogeValidationError, match='custom-hub'):
        images.DefaultServerImage(project='custom-hub')
    images.CloudEnv.assert_called_once_with(project='custom-hub')
    images.ComputerImageSync.assert_not_called()


@pytest.mark.parametrize('action', ['2', '3'])
def test_interactive_deploy_and_update_use_the_authenticated_hub_account(cloud, monkeypatch, action):
    answers = [action, '', '', 'broker-vm', 'us-central1-c']
    if action == '2':
        answers.append('')  # Optional first-start file.
    monkeypatch.setattr(setup.ui, 'prompt', Mock(side_effect=[*answers, '99']))
    assert setup.interactive('operator@example.edu') is False
    routing, _, gcloud, provision, _ = cloud
    setup.ensure_hub_databases.assert_called_once_with('shared-project', 'us-central1')
    services = gcloud.call_args_list[0].args
    assert 'iap.googleapis.com' in services
    assert {'firebase.googleapis.com', 'identitytoolkit.googleapis.com'}.isdisjoint(services)
    run = next(c.args for c in gcloud.call_args_list if c.args[:2] == ('run', 'deploy'))
    assert '--iap' in run and '--no-allow-unauthenticated' in run
    assert provision.call_count == (1 if action == '2' else 0)
    assert any('user:operator@example.edu' in c.args for c in gcloud.call_args_list)
    assert any('broker-vm' in c.args for c in gcloud.call_args_list)
    routing.publish.assert_called_once()


@pytest.mark.parametrize('hub', [True, False])
def test_legacy_settings_only_prompt_tenants_for_application_sign_in(hub, monkeypatch, capsys):
    from cloud_deployment.operations.env_and_quotas.environment_variables import EnvironmentVariables

    settings = Mock(spec=EnvironmentVariables, project='project')
    settings.VARIABLES = EnvironmentVariables.VARIABLES
    settings.SECRET_VARIABLES = EnvironmentVariables.SECRET_VARIABLES
    monkeypatch.setattr('builtins.input', lambda _: 'all')
    EnvironmentVariables.run(settings, application_hub=hub)
    output = capsys.readouterr().out
    variables = [c.args[0] for c in settings.set_variable.call_args_list]
    assert 'project_number' in variables
    assert ('Google IAP' in output) is hub
    assert ('Firebase' in output) is not hub
    for key in ('admin_email', 'api_key', 'jwt_private_key', 'jwt_public_key'):
        assert (key in variables) is not hub


@pytest.mark.parametrize('key', ['api_key', 'firebase_auth_domain', 'admin_email'])
def test_legacy_hub_editor_leaves_existing_sign_in_settings_alone(key, monkeypatch):
    from cloud_deployment.operations.env_and_quotas.environment_variables import EnvironmentVariables

    settings = Mock(spec=EnvironmentVariables, project='custom-hub', db=Mock())
    monkeypatch.setattr('builtins.input', Mock(side_effect=['specific', key]))
    EnvironmentVariables.run(settings, application_hub=True)
    settings.set_variable.assert_not_called()
    settings.db.update.assert_not_called()


SITE = {
    'project': 'tenant-project', 'service_account': 'agoge-service@tenant-project.iam.gserviceaccount.com',
    'kit_id': 'water', 'port': 52002, 'equipment_subnet': '192.168.100.0/24',
    'physical_key': 'AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE=',
}


def test_controller_can_enable_central_labs_without_static_registrations(cloud, monkeypatch, tmp_path):
    _, _, gcloud, provision, api = cloud
    accounts = {SITE['project']: SITE['service_account']}
    manifest = tmp_path / 'tenants.json'
    manifest.write_text(json.dumps(accounts))
    key = SITE['physical_key']
    api.projects().databases().documents().get().execute.return_value = {
        'fields': {'project_name': {'stringValue': SITE['project']}},
    }
    deploy = Mock()
    monkeypatch.setattr(setup, '_deploy_controller', deploy)
    args = setup._parser().parse_args(['--hub-tenants', str(manifest), '--hub-public-key', key])
    setup.deploy(args, 'admin@example.edu')
    assert provision.call_args.kwargs['managed_links']
    assert deploy.call_args.args[4] == []
    assert deploy.call_args.kwargs == {'tenants': accounts, 'hub_key': key}
    assert any('AGOGE_HUB_TENANTS=' in argument for call in gcloud.call_args_list for argument in call.args)


@pytest.mark.parametrize('existing', [False, True])
def test_controller_opt_in_upgrades_hub_and_reuses_authorized_sites(cloud, monkeypatch, tmp_path, existing):
    routing, prior, gcloud, provision, api = cloud
    deploy = Mock()
    monkeypatch.setattr(setup, '_deploy_controller', deploy)
    if existing:
        setup._service_settings.return_value = {'AGOGE_HUB_SITES': json.dumps([SITE])}
        argv = []
    else:
        path = tmp_path / 'sites.json'
        path.write_text(json.dumps([SITE]))
        argv = ['--hub-sites', str(path)]
    setup.deploy(setup._parser().parse_args(argv), 'admin@example.edu')
    setup._service_settings.assert_called_once_with('shared-project', 'us-central1', setup.CONTROLLER, 'hub-controller')
    assert provision.call_args.kwargs['managed_links']
    deploy.assert_called_once_with('shared-project', '12345', 'us-central1', 'us-central1-a',
                                   [SITE], 'builder@example.com', 'runtime@example.com')
    routing.publish.assert_called_once()


@pytest.mark.parametrize('extra', [['--manager-only'], ['--prepare-only'], []])
def test_invalid_site_allowlist_fails_before_mutations(cloud, tmp_path, extra):
    path = tmp_path / 'invalid.json'
    path.write_text(json.dumps([{**SITE, 'service_account': 'agoge-service@wrong-project.iam.gserviceaccount.com'}]))
    with pytest.raises((AgogeValidationError, ValueError)):
        setup.deploy(setup._parser().parse_args(['--hub-sites', str(path), *extra]), 'admin@example.edu')
    cloud[2].assert_not_called()
    cloud[3].assert_not_called()


@pytest.mark.parametrize('with_mqtt', [False, True])
def test_private_controller_deployment_and_invoker_replacement(cloud, monkeypatch, with_mqtt):
    _, _, gcloud, _, api = cloud
    manager = 'manager@shared-project.iam.gserviceaccount.com'
    controller = 'agoge-hub-controller@shared-project.iam.gserviceaccount.com'
    scheduler = 'agoge-hub-reconcile@shared-project.iam.gserviceaccount.com'
    setup._ensure_service_account.side_effect = [controller, scheduler]
    audience = 'https://agoge-hub-controller-12345.us-central1.run.app'
    services = api.projects().locations().services()
    services.get().execute.return_value['iapEnabled'] = False
    other = {'role': 'roles/run.viewer', 'members': ['user:alice@example.com']}
    services.getIamPolicy().execute.return_value = {
        'etag': 'etag', 'bindings': [
            other, {'role': 'roles/run.invoker', 'members': ['allUsers', 'serviceAccount:stale@example.com']},
        ],
    }
    api.projects().roles().get().execute.return_value = None
    jobs = api.projects().locations().jobs()
    jobs.get().execute.return_value = None
    env = {}

    def capture(*args):
        if args[:2] == ('run', 'deploy'):
            env.update(json.loads(Path(args[args.index('--env-vars-file') + 1]).read_text()))
        return ''
    gcloud.side_effect = capture
    mqtt_account = 'agoge-api@mqtt-site.iam.gserviceaccount.com'
    mqtt_args = {
        'mqtt_target': ('mqtt-broker', 'us-central1-a', '1234567890123'),
        'mqtt_tenants': {'mqtt-site': mqtt_account},
    } if with_mqtt else {}
    setup._deploy_controller('shared-project', '12345', 'us-central1', 'us-central1-a', [SITE],
                             'builder@example.com', manager, **mqtt_args)
    calls = [c.args for c in gcloud.call_args_list]
    run = next(c for c in calls if c[:2] == ('run', 'deploy'))
    assert run[2] == 'agoge-hub-controller'
    assert '--invoker-iam-check' in run and '--no-allow-unauthenticated' in run
    assert '--no-iap' in run and '--timeout=300s' in run
    assert any('shared_manager.controller:app' in arg for arg in run)
    assert run[run.index('--service-account') + 1] == controller
    assert SITE['physical_key'] not in str(run)
    assert json.loads(env['AGOGE_HUB_SITES']) == [SITE]
    assert env['AGOGE_HUB_AUDIENCE'] == audience
    assert env['AGOGE_HUB_SCHEDULER'] == scheduler
    assert env['AGOGE_WIREGUARD_INSTANCE'] == setup.INSTANCE
    grants = [c for c in calls if c[:3] == ('compute', 'instances', 'add-iam-policy-binding')]
    assert [c[3] for c in grants] == [setup.INSTANCE, setup.INSTANCE] + (['mqtt-broker'] if with_mqtt else [])
    assert 'serviceAccount:' + controller in grants[0] and 'serviceAccount:' + manager in grants[1]
    roles = [c[c.index('--permissions') + 1] for c in calls if c[:3] == ('iam', 'roles', 'create')]
    expected_roles = ['compute.instances.get,compute.instances.getGuestAttributes,compute.instances.setMetadata,'
                      'compute.instances.start,compute.instances.stop', 'compute.instances.getGuestAttributes']
    invokers = ['serviceAccount:' + scheduler, 'serviceAccount:' + SITE['service_account']]
    if with_mqtt:
        assert (env['AGOGE_MQTT_INSTANCE'], env['AGOGE_MQTT_ZONE'], env['AGOGE_MQTT_INSTANCE_ID']) == mqtt_args['mqtt_target']
        assert json.loads(env['AGOGE_MQTT_TENANTS']) == mqtt_args['mqtt_tenants']
        assert 'serviceAccount:' + controller in grants[2]
        expected_roles.append('compute.instances.get,compute.instances.getGuestAttributes,compute.instances.start,compute.instances.stop')
        invokers.append('serviceAccount:' + mqtt_account)
    else:
        assert 'AGOGE_MQTT_INSTANCE' not in env
    assert roles == expected_roles
    db = next(c for c in calls if 'roles/datastore.user' in c)
    assert 'serviceAccount:' + controller in db and '/databases/agoge-shared-management' in db[-1]
    policy = services.setIamPolicy.call_args.kwargs['body']['policy']
    assert policy['etag'] == 'etag'
    assert policy['bindings'] == [
        other, {'role': 'roles/run.invoker', 'members': sorted(invokers)},
    ]
    job = jobs.create.call_args.kwargs['body']
    assert job['schedule'] == '*/5 * * * *'
    assert job['httpTarget'] == {
        'uri': audience + '/reconcile', 'httpMethod': 'POST',
        'oidcToken': {'serviceAccountEmail': scheduler, 'audience': audience},
    }


def test_reconciliation_schedule_only_updates_its_own_job(cloud):
    jobs = cloud[-1].projects().locations().jobs()
    jobs.get().execute.return_value = {'description': 'Another job'}
    params = ('projects/shared-project/locations/us-central1', 'https://controller.run.app', 'scheduler@example.com')
    with pytest.raises(AgogeValidationError, match='ownership'):
        setup._schedule_controller(*params)
    jobs.patch.assert_not_called()
    jobs.get().execute.return_value = {'description': setup.SCHEDULER_DESCRIPTION}
    setup._schedule_controller(*params)
    jobs.patch.assert_called_once()
    jobs.create.assert_not_called()
