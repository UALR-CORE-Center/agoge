from unittest.mock import Mock, call

import pytest
from google.api_core.exceptions import AlreadyExists, NotFound, PermissionDenied
from google.cloud.firestore_admin_v1.types.database import Database

from cloud_deployment.operations.app_install_updates import hub_firestore
from common.constants.database import DATABASE_NAME
from common.exceptions import AgogeValidationError


PROJECT = 'custom-shared-project'
PARENT = f'projects/{PROJECT}'
REGISTRY = f'{PARENT}/databases/{DATABASE_NAME}'
CHECKOUT = f'{PARENT}/databases/agoge-shared-management'
REGION = 'us-east1'
NATIVE = Database(type_=Database.DatabaseType.FIRESTORE_NATIVE, location_id=REGION)
EXISTING = Database(type_=Database.DatabaseType.FIRESTORE_NATIVE, location_id='nam5')
DATASTORE = Database(type_=Database.DatabaseType.DATASTORE_MODE)


@pytest.fixture
def admin(monkeypatch):
    client = Mock(spec=hub_firestore.firestore_admin_v1.FirestoreAdminClient)
    monkeypatch.setattr(hub_firestore.firestore_admin_v1, 'FirestoreAdminClient', Mock(return_value=client))
    return client


def test_fresh_hub_creates_both_named_databases_and_waits(admin):
    admin.get_database.side_effect = NotFound('missing')
    admin.create_database.return_value.result.return_value = NATIVE

    hub_firestore.ensure_hub_databases(PROJECT, REGION)

    assert admin.get_database.call_args_list == [call(name=REGISTRY), call(name=CHECKOUT)]
    assert admin.create_database.call_args_list == [
        call(parent=PARENT, database_id=DATABASE_NAME, database=NATIVE),
        call(parent=PARENT, database_id='agoge-shared-management', database=NATIVE),
    ]
    assert admin.create_database.return_value.result.call_args_list == [call(timeout=300)] * 2


def test_existing_hub_preserves_database_locations_and_contents(admin, monkeypatch):
    admin.get_database.return_value = EXISTING
    info = Mock()
    monkeypatch.setattr(hub_firestore.ui, 'info', info)

    hub_firestore.ensure_hub_databases(PROJECT, REGION)

    assert admin.method_calls == [call.get_database(name=REGISTRY), call.get_database(name=CHECKOUT)]
    assert info.call_args_list == [
        call(f'Keeping existing database {resource} in nam5 unchanged.') for resource in (REGISTRY, CHECKOUT)
    ]


@pytest.mark.parametrize('missing', [REGISTRY, CHECKOUT])
def test_partial_hub_creates_only_the_missing_database_and_rerun_is_read_only(admin, missing):
    initial = [NotFound('missing') if name == missing else EXISTING for name in (REGISTRY, CHECKOUT)]
    complete = [NATIVE if name == missing else EXISTING for name in (REGISTRY, CHECKOUT)]
    admin.get_database.side_effect = initial + complete
    admin.create_database.return_value.result.return_value = NATIVE

    hub_firestore.ensure_hub_databases(PROJECT, REGION)
    hub_firestore.ensure_hub_databases(PROJECT, 'europe-west1')

    reads = [call.get_database(name=REGISTRY), call.get_database(name=CHECKOUT)]
    assert admin.method_calls == reads + [
        call.create_database(parent=PARENT, database_id=missing.rsplit('/', 1)[1], database=NATIVE),
    ] + reads


@pytest.mark.parametrize('failure', [PermissionDenied('no access'), DATASTORE])
def test_unreadable_or_incompatible_registry_is_never_replaced(admin, failure):
    admin.get_database.side_effect = [failure]

    with pytest.raises(AgogeValidationError, match=PROJECT):
        hub_firestore.ensure_hub_databases(PROJECT, REGION)

    assert admin.method_calls == [call.get_database(name=REGISTRY)]


@pytest.mark.parametrize('winner', [EXISTING, DATASTORE])
def test_partly_initialized_hub_checks_racing_creator_mode(admin, winner):
    admin.get_database.side_effect = [EXISTING, NotFound('missing'), winner]
    admin.create_database.side_effect = AlreadyExists('created concurrently')

    if winner == DATASTORE:
        with pytest.raises(AgogeValidationError, match=CHECKOUT):
            hub_firestore.ensure_hub_databases(PROJECT, REGION)
    else:
        hub_firestore.ensure_hub_databases(PROJECT, REGION)

    admin.create_database.assert_called_once_with(parent=PARENT, database_id='agoge-shared-management', database=NATIVE)
    assert admin.get_database.call_args_list == [call(name=REGISTRY), call(name=CHECKOUT), call(name=CHECKOUT)]


@pytest.mark.parametrize('existing', [DATASTORE, PermissionDenied('no access')])
def test_incompatible_or_inaccessible_checkout_stops_before_creating_registry(admin, existing):
    admin.get_database.side_effect = [NotFound('missing'), existing]

    with pytest.raises(AgogeValidationError, match=PROJECT):
        hub_firestore.ensure_hub_databases(PROJECT, REGION)

    admin.create_database.assert_not_called()
