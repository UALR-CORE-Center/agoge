"""Prepare the application hub's registry and shared-server checkout databases."""

from google.api_core.exceptions import AlreadyExists, GoogleAPIError, NotFound
from google.auth.exceptions import GoogleAuthError
from google.cloud import firestore_admin_v1
from google.cloud.firestore_admin_v1.types.database import Database

from cloud_deployment.utilities import console as ui
from common.constants.database import DATABASE_NAME
from common.exceptions import AgogeValidationError


MANAGEMENT_DATABASE = 'agoge-shared-management'
NATIVE = Database.DatabaseType.FIRESTORE_NATIVE


def _require_native(resource: str, database: Database) -> None:
    if database.type_ != NATIVE:
        raise AgogeValidationError(f'{resource} must use Firestore Native mode. Setup left it unchanged.')


def _reuse_existing(resource: str, database: Database) -> None:
    _require_native(resource, database)
    ui.info(f'Keeping existing database {resource} in {database.location_id} unchanged.')


def ensure_hub_databases(project: str, region: str) -> None:
    """Create missing hub databases without changing existing locations or tenant data."""
    parent = f'projects/{project}'
    missing = {}
    try:
        admin = firestore_admin_v1.FirestoreAdminClient()
        # Validate both existing databases before creating either one.
        for database_id in (DATABASE_NAME, MANAGEMENT_DATABASE):
            resource = f'{parent}/databases/{database_id}'
            try:
                database = admin.get_database(name=resource)
            except NotFound:
                missing[database_id] = resource
            else:
                _reuse_existing(resource, database)

        for database_id, resource in missing.items():
            try:
                operation = admin.create_database(
                    parent=parent, database_id=database_id, database=Database(location_id=region, type_=NATIVE),
                )
                database = operation.result(timeout=300)
            except AlreadyExists:
                # A concurrent setup may have created this database after our check.
                _reuse_existing(resource, admin.get_database(name=resource))
            else:
                _require_native(resource, database)
                ui.success(f'Created database {resource} in {region}.')
    except (GoogleAPIError, GoogleAuthError, TimeoutError) as error:
        raise AgogeValidationError(f'Could not prepare Firestore in {project}: {error}') from error
