from copy import deepcopy
import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound, PermissionDenied
from google.rpc.error_details_pb2 import ErrorInfo

from cloud_deployment.operations.app_install_updates.install_update_manager import InstallUpdateManager
from cloud_deployment.operations.app_install_updates.deployment_version import DeploymentVersion
from cloud_deployment.operations.env_and_quotas import project_menu as menu_module
from cloud_deployment.operations.env_and_quotas.gcloud_environment_manager import GcloudEnvironmentManager
from cloud_deployment.operations.env_and_quotas.project_menu import ProjectMenu
from cloud_deployment.operations.project_manager import ProjectManager
from cloud_deployment.utilities import console as ui
from common.constants.build_constants import BuildConstants
from common.constants.database import DATABASE_NAME, DatabaseTypes, DbCollections
from common.exceptions import AgogeValidationError


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.delenv('AGOGE_SHARED_SERVICES_PROJECT', raising=False)
    records = {
        'old-test-project': {'tenant_name': 'Agoge Test'},
        'test-dev-787001': {'tenant_name': 'Test'},
        'other-project': {'tenant_name': 'Other'},
    }
    for project_id, record in records.items():
        record.update(project_name=project_id, impersonation_account=f'agoge-service@{project_id}.iam.gserviceaccount.com')
    db = MagicMock()
    db.query.side_effect = lambda **_: deepcopy(list(records.values()))
    db.get.side_effect = lambda doc_id, **_: deepcopy(records.get(doc_id, {}))
    db.update.side_effect = lambda doc_id, data, **_: records[doc_id].update(data)
    factory = MagicMock(return_value=db)
    monkeypatch.setattr(menu_module.DocumentDatabaseFactory, 'create_db_object', factory)
    return records, db, factory


def test_requested_menu_edits_persist_without_deleting_or_renaming_projects(registry):
    records, db, factory = registry
    original = deepcopy(records)
    menu = ProjectMenu()
    factory.assert_called_once_with(
        db_type=DatabaseTypes.firestore, database_name=DATABASE_NAME,
        project_id=BuildConstants.SharedResourceProjects.MAIN_SHARED_RESOURCE_PROJECT,
    )
    menu.update(hide=['Agoge Test'], rename=[('test-dev-787001', 'test-dev')])
    configurations = GcloudEnvironmentManager().configurations
    assert list(configurations) == ['test-dev', 'Other']
    assert configurations['test-dev']['project_id'] == 'test-dev-787001'
    assert records['test-dev-787001']['tenant_name'] == 'Test'
    assert records['other-project'] == original['other-project']
    assert db.update.call_count == 2
    for call in db.update.call_args_list:
        assert set(call.kwargs['data']) <= {'setup_menu_hidden', 'setup_menu_name'}
        assert call.kwargs['collection_name'] == DbCollections.PROJECT_INFO
    db.delete.assert_not_called()
    # Re-running the same command, even by the old label, is a no-op.
    menu.update(hide=['Agoge Test'], rename=[('Test', 'test-dev')])
    assert db.update.call_count == 2
    menu.update(show=['old-test-project'])
    assert 'Agoge Test' in menu.configurations()


@pytest.mark.parametrize('rename', [[('missing', 'test-dev')], [('Test', '')]])
def test_invalid_rename_does_not_partially_apply_hide(registry, rename):
    _, db, _ = registry
    with pytest.raises(AgogeValidationError):
        ProjectMenu().update(hide=['Agoge Test'], rename=rename)
    db.update.assert_not_called()


def test_duplicate_labels_remain_selectable_and_name_updates_require_unique_match(registry):
    records, db, _ = registry
    records['other-project']['tenant_name'] = 'Test'
    menu = ProjectMenu()
    names = menu.configurations()
    assert names['Test [test-dev-787001]']['project_id'] == 'test-dev-787001'
    assert names['Test [other-project]']['project_id'] == 'other-project'
    with pytest.raises(AgogeValidationError, match='matched 2'):
        menu.update(rename=[('Test', 'test-dev')])
    db.update.assert_not_called()


def test_missing_registry_document_prevents_partial_writes(registry):
    _, db, _ = registry
    db.get.return_value = {}
    db.get.side_effect = None
    with pytest.raises(AgogeValidationError, match='No matching'):
        ProjectMenu().update(hide=['Agoge Test'], rename=[('Test', 'test-dev')])
    db.update.assert_not_called()


def test_empty_menu_does_not_prompt_forever(registry, monkeypatch):
    records, _, _ = registry
    for record in records.values():
        record['setup_menu_hidden'] = True
    monkeypatch.setattr('builtins.input', lambda _: pytest.fail('No menu to select'))
    with pytest.raises(AgogeValidationError, match='No visible environments'):
        GcloudEnvironmentManager().select_environment()


def test_hub_is_a_final_action_and_never_a_tenant_even_if_renamed(registry, monkeypatch):
    records, db, factory = registry
    monkeypatch.setenv('AGOGE_SHARED_SERVICES_PROJECT', 'custom-hub')
    for project in ('agoge-shared-resources', 'custom-hub'):
        records[project] = {'project_name': project, 'tenant_name': 'Hub', 'setup_menu_name': 'Test'}
    menu = MagicMock()
    monkeypatch.setattr(ui, 'menu', menu)
    prompt = MagicMock(side_effect=['0', '2', '4'])
    monkeypatch.setattr(ui, 'prompt', prompt)
    manager = GcloudEnvironmentManager(load_configurations=False)
    manager.display_menu(include_shared_servers=True)
    factory.assert_called_once_with(
        db_type=DatabaseTypes.firestore, database_name=DATABASE_NAME, project_id='custom-hub')
    tenants = [(1, 'Agoge Test'), (2, 'Test'), (3, 'Other')]
    menu.assert_called_once_with('Environments', tenants + [(4, 'Manage the application hub')])
    assert manager.select_environment(include_shared_servers=True) == 'Test'
    assert manager.select_environment(include_shared_servers=True) is None
    manager.display_menu()
    menu.assert_called_with('Environments', tenants)
    db.query.assert_called_once()
    with pytest.raises(AgogeValidationError, match='matched 0'):
        ProjectMenu().update(show=['custom-hub'])
    db.update.assert_not_called()


def test_tenant_creation_and_update_use_the_same_configured_registry(registry, monkeypatch):
    _, hub, factory = registry
    monkeypatch.setenv('AGOGE_SHARED_SERVICES_PROJECT', 'custom-hub')
    clients = dict(resource_client=MagicMock(), folder_client=MagicMock(), billing_client=MagicMock())
    ProjectManager(**clients)
    assert factory.call_args.kwargs['project_id'] == 'custom-hub'
    ProjectManager(db_project='explicit-registry', **clients)
    assert factory.call_args.kwargs['project_id'] == 'explicit-registry'

    factory.reset_mock()
    tenant = MagicMock()
    publish = MagicMock()
    monkeypatch.setattr('cloud_deployment.operations.app_install_updates.install_update_manager.publish_deployment', publish)
    factory.side_effect = lambda **kwargs: hub if kwargs['project_id'] == 'custom-hub' else tenant
    manager = InstallUpdateManager('other-project', DeploymentVersion('v2027.01', 'test-commit', 'v2027.01'))
    manager._create_update_record('update')
    assert [call.kwargs['project_id'] for call in factory.call_args_list] == ['other-project', 'custom-hub']
    hub.get.assert_called_once_with(collection_name=DbCollections.PROJECT_INFO, doc_id='other-project')
    hub.update.assert_called_once()
    assert hub.update.call_args.kwargs['data']['git_commit'] == 'test-commit'
    assert hub.update.call_args.kwargs['data']['deployed_version'] == 'v2027.01'
    assert hub.update.call_args.kwargs['data']['release_tag'] == 'v2027.01'
    assert 'tenant_name' not in hub.update.call_args.kwargs['data']
    assert set(hub.update.call_args.kwargs['data']['component_versions']) == {'react', 'api', 'function'}
    publish.assert_called_once()
    assert publish.call_args.args[:2] == ('custom-hub', 'other-project')
    assert publish.call_args.args[2]['deployed_version'] == 'v2027.01'

    manager._create_update_record('component update', components=('api',))
    patch = hub.update.call_args.kwargs['data']
    assert set(patch['component_versions']) == {'api'}
    assert 'deployed_version' not in patch
    publish.assert_called_once()


def test_registry_is_refreshed_after_returning_from_hub(registry, monkeypatch):
    _, db, _ = registry
    db.query.side_effect = [NotFound('Database does not exist'), [
        {'tenant_name': 'New', 'project_name': 'new-project', 'impersonation_account': 'service-account'},
    ]]
    monkeypatch.setattr(ui, 'prompt', lambda _: '1')
    manager = GcloudEnvironmentManager(load_configurations=False)
    assert manager.select_environment(include_shared_servers=True) is None
    manager.invalidate_configurations()
    manager.display_menu(include_shared_servers=True)
    assert manager.select_environment(include_shared_servers=True) == 'New'
    assert db.query.call_count == 2


@pytest.mark.parametrize('error', [
    None,
    NotFound('The database agoge-v1 does not exist for project agoge-shared-resources.'),
    PermissionDenied('Cloud Firestore API has not been used in project 42 before or it is disabled.'),
    PermissionDenied('API unavailable', error_info=ErrorInfo(
        reason='SERVICE_DISABLED', metadata={'service': 'firestore.googleapis.com'})),
])
def test_new_hub_can_be_selected_without_repeated_registry_reads(registry, monkeypatch, error):
    records, db, _ = registry
    records.clear()
    if error:
        db.query.side_effect = error
    menu, warning = MagicMock(), MagicMock()
    monkeypatch.setattr(ui, 'menu', menu)
    monkeypatch.setattr(ui, 'warning', warning)
    monkeypatch.setattr(ui, 'prompt', lambda _: '1')
    manager = GcloudEnvironmentManager(load_configurations=False)
    manager.display_menu(include_shared_servers=True)
    menu.assert_called_once_with('Environments', [(1, 'Manage the application hub')])
    assert manager.select_environment(include_shared_servers=True) is None
    assert warning.call_count == int(error is not None)
    db.query.assert_called_once()


@pytest.mark.parametrize('error', [
    PermissionDenied('Missing or insufficient permissions.'),
    PermissionDenied('Your Firestore account is disabled.'),
    PermissionDenied('API unavailable', error_info=ErrorInfo(
        reason='SERVICE_DISABLED', metadata={'service': 'other.googleapis.com'})),
    NotFound('Project does not exist.'),
    RuntimeError('unrelated error'),
])
def test_hub_menu_does_not_mask_unrelated_errors(registry, error):
    _, db, _ = registry
    db.query.side_effect = error
    with pytest.raises(type(error)) as raised:
        GcloudEnvironmentManager(load_configurations=False).display_menu(include_shared_servers=True)
    assert raised.value is error


def test_only_hub_menu_handles_uninitialized_registry(registry):
    _, _, factory = registry
    wrapped = RuntimeError('Cannot access Firestore')
    wrapped.__cause__ = NotFound('Database does not exist')
    factory.side_effect = wrapped
    manager = GcloudEnvironmentManager(load_configurations=False)
    with pytest.raises(RuntimeError, match='Cannot access Firestore'):
        manager.display_menu()
    manager.display_menu(include_shared_servers=True)
    assert manager.configurations == {}


def test_setup_flags_authenticate_apply_edits_and_exit_without_deployment(registry, monkeypatch):
    records, _, _ = registry
    spec = importlib.util.spec_from_file_location('agoge_setup_cli', Path(__file__).resolve().parents[3] / 'setup.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    manager = MagicMock()
    manager.get_current_account.return_value = 'admin@example.edu'
    manager.set_account.return_value = 'admin@example.edu'
    events = []
    manager.ensure_credentials.side_effect = lambda **_: events.append('authenticated')
    monkeypatch.setattr(cli, 'GcloudEnvironmentManager', lambda **_: manager)
    real_menu = ProjectMenu()

    def menu_factory():
        assert events == ['authenticated']
        return real_menu

    monkeypatch.setattr(cli, 'ProjectMenu', menu_factory)
    deployment = MagicMock()
    monkeypatch.setattr(cli, 'SetupManager', deployment)
    monkeypatch.setattr('sys.argv', [
        'setup.py', '--hide-environment', 'Agoge Test',
        '--rename-environment', 'test-dev-787001', 'test-dev',
    ])
    cli.main()
    assert records['old-test-project']['setup_menu_hidden'] is True
    assert records['test-dev-787001']['setup_menu_name'] == 'test-dev'
    manager.display_menu.assert_called_once()
    manager.select_environment.assert_not_called()
    manager.switch_environment.assert_not_called()
    deployment.assert_not_called()
