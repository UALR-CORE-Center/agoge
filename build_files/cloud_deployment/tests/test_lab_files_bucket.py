from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound

from cloud_deployment import setup_manager
from cloud_deployment.operations.images_and_specs import lab_files_bucket
from cloud_deployment.utilities.menu_options import SetupCategories, SetupOptions, category_menu


PROJECT = 'lab-site'
ACCOUNT = f'agoge-service@{PROJECT}.iam.gserviceaccount.com'
MEMBER = f'serviceAccount:{ACCOUNT}'
PROJECT_NUMBER = 12345


@pytest.fixture
def setup(monkeypatch):
    env = SimpleNamespace(project=PROJECT, project_number=PROJECT_NUMBER, region='us-central1',
                          main_app_url='https://app.example.org/site')
    monkeypatch.setattr(lab_files_bucket, 'CloudEnv', MagicMock(return_value=env))
    storage = MagicMock()
    bucket = storage.get_bucket.return_value
    bucket.name = f'{PROJECT}-lab-files'
    bucket.project_number = PROJECT_NUMBER
    bucket.metageneration = 8
    bucket.iam_configuration.uniform_bucket_level_access_enabled = True
    bucket.iam_configuration.public_access_prevention = 'enforced'
    bucket.get_iam_policy.return_value = SimpleNamespace(bindings=[])
    iam = MagicMock()
    accounts = iam.projects.return_value.serviceAccounts.return_value
    accounts.getIamPolicy.return_value.execute.return_value = {'etag': 'account-etag'}
    operation = lab_files_bucket.LabFilesBucket(PROJECT, storage_client=storage, iam_client=iam)
    return operation, storage, bucket, accounts


def test_create_private_bucket_with_upload_cors_and_scoped_roles(setup):
    operation, storage, bucket, accounts = setup
    storage.get_bucket.side_effect = NotFound('missing')
    storage.create_bucket.return_value = bucket

    assert operation.run()

    new_bucket = storage.bucket.return_value
    storage.bucket.assert_called_once_with(f'{PROJECT}-lab-files')
    storage.create_bucket.assert_called_once_with(new_bucket, location='us-central1')
    assert new_bucket.iam_configuration.uniform_bucket_level_access_enabled is True
    assert new_bucket.iam_configuration.public_access_prevention == 'enforced'
    [cors] = new_bucket.cors
    assert cors['origin'] == ['https://app.example.org', 'http://localhost:3000', 'http://127.0.0.1:3000']
    assert cors['method'] == ['PUT']
    assert {'Content-Type', 'Content-Range', 'Range'} <= set(cors['responseHeader'])
    policy = bucket.get_iam_policy.return_value
    assert policy.bindings == [
        {'role': 'roles/storage.bucketViewer', 'members': {MEMBER}},
        {'role': 'roles/storage.objectCreator', 'members': {MEMBER}},
        {'role': 'roles/storage.objectViewer', 'members': {MEMBER}},
    ]
    bucket.set_iam_policy.assert_called_once_with(policy)
    accounts.getIamPolicy.assert_called_once_with(
        resource=f'projects/{PROJECT}/serviceAccounts/{ACCOUNT}', options_requestedPolicyVersion=3,
    )
    policy = accounts.setIamPolicy.call_args.kwargs['body']['policy']
    assert policy == {
        'etag': 'account-etag',
        'bindings': [{'role': 'roles/iam.serviceAccountTokenCreator', 'members': [MEMBER]}],
    }


def test_updates_cors_and_preserves_conditional_iam_bindings(setup):
    operation, storage, bucket, accounts = setup
    condition = {'title': 'Restricted', 'expression': 'false'}
    existing_bucket_binding = {'role': 'roles/storage.objectViewer', 'members': {MEMBER}, 'condition': condition}
    bucket_policy = bucket.get_iam_policy.return_value
    bucket_policy.bindings.append(existing_bucket_binding)
    existing_account_binding = {
        'role': 'roles/iam.serviceAccountTokenCreator', 'members': [MEMBER], 'condition': condition,
    }
    accounts.getIamPolicy.return_value.execute.return_value['bindings'] = [existing_account_binding]

    assert operation.run()
    assert bucket_policy.bindings[0] == existing_bucket_binding
    assert {'role': 'roles/storage.objectViewer', 'members': {MEMBER}} in bucket_policy.bindings
    account_policy = accounts.setIamPolicy.call_args.kwargs['body']['policy']
    assert account_policy['bindings'] == [
        existing_account_binding,
        {'role': 'roles/iam.serviceAccountTokenCreator', 'members': [MEMBER]},
    ]
    bucket.patch.assert_called_once_with(if_metageneration_match=8)
    storage.create_bucket.assert_not_called()

    assert operation.run()
    bucket.patch.assert_called_once()
    bucket.set_iam_policy.assert_called_once()
    accounts.setIamPolicy.assert_called_once()


@pytest.mark.parametrize('foreign', [False, True])
def test_refuses_insecure_or_foreign_bucket(setup, foreign):
    operation, _, bucket, accounts = setup
    if foreign:
        bucket.project_number = PROJECT_NUMBER + 1
    else:
        bucket.iam_configuration.public_access_prevention = 'inherited'

    assert not operation.run()
    bucket.patch.assert_not_called()
    bucket.get_iam_policy.assert_not_called()
    accounts.getIamPolicy.assert_not_called()


def test_setup_menu_runs_lab_files_operation(monkeypatch):
    operation = MagicMock()
    monkeypatch.setattr(setup_manager, 'LabFilesBucket', operation)
    menu = category_menu[SetupCategories.IMAGES_AND_SPECS]['options']
    assert (SetupOptions.LAB_FILES_BUCKET, 'Configure Lab Files Bucket') in menu

    setup_manager.SetupManager(SetupOptions.LAB_FILES_BUCKET, PROJECT).run()

    operation.assert_called_once_with(project=PROJECT)
    operation.return_value.run.assert_called_once_with()
