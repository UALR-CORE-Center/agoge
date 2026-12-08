from copy import deepcopy
from unittest.mock import Mock

import pytest

from cloud_deployment.operations.app_install_updates import shared_server_setup as setup
from cloud_deployment.operations.app_install_updates import shared_wireguard_hub
from cloud_deployment.operations.app_install_updates.shared_root_routing import SharedRootRouting
from common.exceptions import AgogeValidationError


HOST = 'app.agoge-labs.com'
MANAGER = 'agoge-shared-manager-12345.us-central1.run.app'
TENANT = 'projects/other-project/global/backendServices/tenant'


def test_app_root_merge_only_adds_exact_entry_and_retains_other_routes():
    routing = object.__new__(SharedRootRouting)
    routing.host = HOST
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


def test_redirect_probe_uses_absolute_https_location_and_no_service():
    routing = object.__new__(SharedRootRouting)
    routing.host = HOST
    routing._validate_probes = Mock()
    routing._validate({}, {HOST: MANAGER})
    probe = routing._validate_probes.call_args.args[1][0]
    assert probe['expectedOutputUrl'] == 'https://' + MANAGER + '/'
    assert probe['expectedRedirectResponseCode'] == 302
    assert probe['host'] == HOST and probe['path'] == '/'
    assert 'service' not in probe


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setenv('AGOGE_SHARED_SERVICES_PROJECT', 'shared-project')
    routing = Mock(url_map='shared-map')
    monkeypatch.setattr(setup, 'SharedRootRouting', Mock(return_value=routing))
    prior = Mock(return_value={})
    monkeypatch.setattr(setup, '_prior_settings', prior)
    def result(*args):
        if args[:2] == ('projects', 'describe'):
            return '12345'
        if args[-1] == '--format=value(labels.agoge-role)':
            return 'wireguard-hub'
        return ''

    gcloud = Mock(side_effect=result)
    monkeypatch.setattr(setup, '_gcloud', gcloud)
    provision = Mock()
    monkeypatch.setattr(shared_wireguard_hub, 'provision_shared_wireguard_hub', provision)
    monkeypatch.setattr(setup, '_ensure_runtime_rights', Mock(return_value='runtime@example.com'))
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


def test_first_install_builds_scoped_service_after_validating_route(cloud, tmp_path):
    routing, prior, gcloud, provision, api = cloud
    hook = tmp_path / 'on-first-start.sh'
    hook.write_text('echo test\n')
    args = setup._parser().parse_args(['--first-start-script', str(hook), '--admin', 'group:admins@example.edu',
                                      '--mqtt-instance', 'existing-broker', '--mqtt-zone', 'us-central1-b'])
    setup.deploy(args, 'operator@example.edu')
    provision.assert_called_once_with(project='shared-project', zone='us-central1-a', hostname='wg.agoge-labs.com',
                                      dns_zone='managed-zone', subnet=None, network='default', first_start_script='echo test\n')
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
