from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound
from google.cloud.firestore_admin_v1.types.database import Database
from google.iam.v1.policy_pb2 import Policy

from cloud_deployment import setup_manager
from cloud_deployment.operations.images_and_specs import lab_files_bucket
from cloud_deployment.utilities.menu_options import SetupCategories, SetupOptions, category_menu


PROJECT = 'lab-site'
PARENT = 'shared-infrastructure'
BUCKET = f'{PARENT}-shared-lab-files'
CATALOG = f'projects/{PARENT}/databases/agoge-lab-files'
ACCOUNT = f'agoge-service@{PROJECT}.iam.gserviceaccount.com'
MEMBER = f'serviceAccount:{ACCOUNT}'
PROJECT_NUMBER = 12345
PARENT_NUMBER = 98765


@pytest.fixture
def setup(monkeypatch):
    env = SimpleNamespace(project=PROJECT, project_number=PROJECT_NUMBER, parent_project=PARENT, region='us-central1',
                          main_app_url='https://app.example.org/site')
    monkeypatch.setattr(lab_files_bucket, 'CloudEnv', MagicMock(return_value=env))
    projects = MagicMock()
    projects.get_project.return_value = SimpleNamespace(project_id=PARENT, name=f'projects/{PARENT_NUMBER}')
    projects.get_iam_policy.return_value = Policy(etag=b'project-etag')
    monkeypatch.setattr(lab_files_bucket.resourcemanager_v3, 'ProjectsClient', MagicMock(return_value=projects))
    admin = MagicMock()
    admin.get_database.return_value = Database(type_=Database.DatabaseType.FIRESTORE_NATIVE)
    monkeypatch.setattr(lab_files_bucket.firestore_admin_v1, 'FirestoreAdminClient', MagicMock(return_value=admin))
    database = MagicMock()
    firestore_client = MagicMock(return_value=database)
    monkeypatch.setattr(lab_files_bucket.firestore, 'Client', firestore_client)
    settings = database.collection.return_value.document.return_value
    settings.get.return_value.to_dict.return_value = {'project_number': str(PARENT_NUMBER)}
    storage = MagicMock()
    bucket = storage.get_bucket.return_value
    bucket.name = BUCKET
    bucket.project_number = PARENT_NUMBER
    bucket.metageneration = 8
    bucket.cors = []
    bucket.iam_configuration.uniform_bucket_level_access_enabled = True
    bucket.iam_configuration.public_access_prevention = 'enforced'
    bucket.get_iam_policy.return_value = SimpleNamespace(bindings=[])
    iam = MagicMock()
    accounts = iam.projects.return_value.serviceAccounts.return_value
    accounts.getIamPolicy.return_value.execute.return_value = {'etag': 'account-etag'}
    operation = lab_files_bucket.LabFilesBucket(PROJECT, storage_client=storage, iam_client=iam)
    return SimpleNamespace(operation=operation, storage=storage, bucket=bucket, accounts=accounts,
                           admin=admin, projects=projects, settings=settings, database=database,
                           firestore_client=firestore_client)


def test_create_private_bucket_with_upload_cors_and_scoped_roles(setup):
    setup.storage.get_bucket.side_effect = NotFound('missing')
    setup.storage.create_bucket.return_value = setup.bucket
    setup.admin.get_database.side_effect = NotFound('missing')
    setup.admin.create_database.return_value.result.return_value = Database(type_=Database.DatabaseType.FIRESTORE_NATIVE)
    setup.settings.get.return_value.to_dict.return_value = None

    assert setup.operation.run()

    setup.projects.get_project.assert_called_once_with(name=f'projects/{PARENT}')
    new_bucket = setup.storage.bucket.return_value
    setup.storage.bucket.assert_called_once_with(BUCKET)
    setup.storage.create_bucket.assert_called_once_with(new_bucket, location='us-central1', project=PARENT)
    assert new_bucket.iam_configuration.uniform_bucket_level_access_enabled is True
    assert new_bucket.iam_configuration.public_access_prevention == 'enforced'
    [cors] = new_bucket.cors
    assert cors['origin'] == ['https://app.example.org', 'http://localhost:3000', 'http://127.0.0.1:3000']
    assert cors['method'] == ['PUT']
    assert {'Content-Type', 'Content-Range', 'Range'} <= set(cors['responseHeader'])
    policy = setup.bucket.get_iam_policy.return_value
    assert policy.bindings == [
        {'role': 'roles/storage.bucketViewer', 'members': {MEMBER}},
        {'role': 'roles/storage.objectCreator', 'members': {MEMBER}},
        {'role': 'roles/storage.objectViewer', 'members': {MEMBER}},
    ]
    setup.bucket.set_iam_policy.assert_called_once_with(policy)
    setup.admin.get_database.assert_called_once_with(name=CATALOG)
    setup.admin.create_database.assert_called_once_with(
        parent=f'projects/{PARENT}', database_id='agoge-lab-files',
        database=Database(location_id='us-central1', type_=Database.DatabaseType.FIRESTORE_NATIVE),
    )
    setup.firestore_client.assert_called_once_with(project=PARENT, database='agoge-lab-files')
    setup.database.collection.assert_called_once_with('settings')
    setup.database.collection.return_value.document.assert_called_once_with('storage')
    setup.settings.create.assert_called_once_with({'project_number': str(PARENT_NUMBER)})
    setup.accounts.getIamPolicy.assert_called_once_with(
        resource=f'projects/{PROJECT}/serviceAccounts/{ACCOUNT}', options_requestedPolicyVersion=3,
    )
    policy = setup.accounts.setIamPolicy.call_args.kwargs['body']['policy']
    assert policy == {
        'etag': 'account-etag',
        'bindings': [{'role': 'roles/iam.serviceAccountTokenCreator', 'members': [MEMBER]}],
    }
    setup.projects.get_iam_policy.assert_called_once_with(request={
        'resource': f'projects/{PARENT}', 'options': {'requested_policy_version': 3},
    })
    request = setup.projects.set_iam_policy.call_args.kwargs['request']
    assert request['resource'] == f'projects/{PARENT}'
    assert request['policy'].version == 3
    assert request['policy'].etag == b'project-etag'
    [binding] = request['policy'].bindings
    assert binding.role == 'roles/datastore.user'
    assert list(binding.members) == [MEMBER]
    assert binding.condition.expression == f'resource.name == "{CATALOG}"'


def test_updates_cors_and_preserves_conditional_iam_bindings(setup):
    bucket = setup.bucket
    accounts = setup.accounts
    existing_upload_rule = setup.operation._cors('https://previous-site.example.org/labs')
    other_rule = {'origin': ['https://dashboard.example.org'], 'method': ['GET']}
    bucket.cors = [existing_upload_rule, other_rule]
    condition = {'title': 'Restricted', 'expression': 'false'}
    existing_bucket_binding = {'role': 'roles/storage.objectViewer', 'members': {MEMBER}, 'condition': condition}
    bucket_policy = bucket.get_iam_policy.return_value
    bucket_policy.bindings.append(existing_bucket_binding)
    existing_account_binding = {
        'role': 'roles/iam.serviceAccountTokenCreator', 'members': [MEMBER], 'condition': condition,
    }
    accounts.getIamPolicy.return_value.execute.return_value['bindings'] = [existing_account_binding]

    assert setup.operation.run()
    assert bucket_policy.bindings[0] == existing_bucket_binding
    assert {'role': 'roles/storage.objectViewer', 'members': {MEMBER}} in bucket_policy.bindings
    account_policy = accounts.setIamPolicy.call_args.kwargs['body']['policy']
    assert account_policy['bindings'] == [
        existing_account_binding,
        {'role': 'roles/iam.serviceAccountTokenCreator', 'members': [MEMBER]},
    ]
    bucket.patch.assert_called_once_with(if_metageneration_match=8)
    assert bucket.cors == [
        {**existing_upload_rule, 'origin': [*existing_upload_rule['origin'], 'https://app.example.org']}, other_rule,
    ]
    setup.storage.create_bucket.assert_not_called()
    setup.admin.create_database.assert_not_called()
    setup.settings.create.assert_not_called()

    assert setup.operation.run()
    bucket.patch.assert_called_once()
    bucket.set_iam_policy.assert_called_once()
    accounts.setIamPolicy.assert_called_once()
    setup.projects.set_iam_policy.assert_called_once()


def test_connects_site_without_changing_other_parent_iam_bindings(setup):
    policy = setup.projects.get_iam_policy.return_value
    other_member = 'serviceAccount:agoge-service@different-site.iam.gserviceaccount.com'
    policy.bindings.add(role='roles/datastore.user', members=['user:parent-admin@example.org'])
    lab_files = policy.bindings.add(role='roles/datastore.user', members=[other_member])
    lab_files.condition.expression = f'resource.name == "{CATALOG}"'

    assert setup.operation.run()

    unchanged, updated = policy.bindings
    assert list(unchanged.members) == ['user:parent-admin@example.org']
    assert not unchanged.condition.expression
    assert list(updated.members) == [other_member, MEMBER]
    assert updated.condition.expression == f'resource.name == "{CATALOG}"'


@pytest.mark.parametrize('foreign', [False, True])
def test_refuses_insecure_or_foreign_bucket(setup, foreign):
    if foreign:
        setup.bucket.project_number = PROJECT_NUMBER
    else:
        setup.bucket.iam_configuration.public_access_prevention = 'inherited'

    assert not setup.operation.run()
    setup.bucket.patch.assert_not_called()
    setup.bucket.get_iam_policy.assert_not_called()
    setup.accounts.getIamPolicy.assert_not_called()
    setup.projects.set_iam_policy.assert_not_called()


def test_refuses_catalog_config_with_incorrect_bucket_project(setup):
    setup.settings.get.return_value.to_dict.return_value = {'project_number': str(PROJECT_NUMBER)}

    assert not setup.operation.run()

    setup.bucket.get_iam_policy.assert_not_called()
    setup.projects.set_iam_policy.assert_not_called()


def test_refuses_existing_datastore_mode_catalog(setup):
    setup.admin.get_database.return_value = Database(type_=Database.DatabaseType.DATASTORE_MODE)

    assert not setup.operation.run()

    setup.firestore_client.assert_not_called()
    setup.projects.set_iam_policy.assert_not_called()


def test_setup_menu_runs_lab_files_operation(monkeypatch):
    operation = MagicMock()
    monkeypatch.setattr(setup_manager, 'LabFilesBucket', operation)
    menu = category_menu[SetupCategories.IMAGES_AND_SPECS]['options']
    assert (SetupOptions.LAB_FILES_BUCKET, 'Configure Lab Files Bucket') in menu

    setup_manager.SetupManager(SetupOptions.LAB_FILES_BUCKET, PROJECT).run()

    operation.assert_called_once_with(project=PROJECT)
    operation.return_value.run.assert_called_once_with()
