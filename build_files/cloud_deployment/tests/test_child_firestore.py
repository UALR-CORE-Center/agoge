"""Child database setup must not depend on the operator's active gcloud project."""

import shlex
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import MagicMock

from cloud_deployment.operations.env_and_quotas.environment_variables import EnvironmentVariables
from cloud_deployment.operations.lab_management import shared_lab_manager as labs
from common.constants.database import DATABASE_NAME


def test_shared_lab_selection_and_switch_target_only_the_selected_child(monkeypatch):
    monkeypatch.setenv('AGOGE_SHARED_SERVICES_PROJECT', 'custom-hub')
    monkeypatch.setenv('CLOUDSDK_CORE_PROJECT', 'unrelated-project')
    databases = {project: MagicMock() for project in ('custom-hub', 'first-child', 'second-child')}
    databases['custom-hub'].query.return_value = [
        {'project_name': child, 'tenant_name': child, 'impersonation_account': 'unused'}
        for child in ('first-child', 'second-child')
    ]
    monkeypatch.setattr(labs.DocumentDatabaseFactory, 'create_db_object',
                        lambda project_id, **_: databases[project_id])
    run = MagicMock(side_effect=[
        CompletedProcess([], 0),  # The first child's database exists.
        CompletedProcess([], 1, stderr=b'NOT_FOUND'),
        CompletedProcess([], 0),
    ])
    monkeypatch.setattr(labs.subprocess, 'run', run)
    monkeypatch.setattr('builtins.input', MagicMock(side_effect=['1', '2', 'europe-west1']))

    manager = labs.SharedLabManager()
    assert manager.parent_db is databases['custom-hub']
    assert manager.child_db is databases['first-child']
    manager._switch_child_project()
    assert manager.child_db is databases['second-child']

    first, second, create = [shlex.split(call.args[0]) for call in run.call_args_list]
    assert '--project=first-child' in first
    assert '--project=second-child' in second
    assert create == ['gcloud', 'firestore', 'databases', 'create', '--project=second-child',
                      f'--database={DATABASE_NAME}', '--location=europe-west1', '--type=firestore-native']


def test_environment_setup_creates_firestore_in_the_selected_tenant(monkeypatch):
    env = EnvironmentVariables.__new__(EnvironmentVariables)
    env.project = 'selected-tenant'
    env.region_client = MagicMock()
    env.region_client.list.return_value = [SimpleNamespace(name='europe-west1')]
    monkeypatch.setenv('CLOUDSDK_CORE_PROJECT', 'custom-hub')
    run = MagicMock(side_effect=[
        CompletedProcess([], 1, stderr=b'NOT_FOUND'), CompletedProcess([], 0, stderr=b''),
    ])
    monkeypatch.setattr(labs.subprocess, 'run', run)
    monkeypatch.setattr('builtins.input', lambda _: '0')

    env._create_firestore()

    describe, create = [shlex.split(call.args[0]) for call in run.call_args_list]
    assert '--project=selected-tenant' in describe
    assert '--project=selected-tenant' in create
    assert '--location=europe-west1' in create
