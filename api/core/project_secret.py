"""Stage immutable versions of secrets managed through Project Settings."""

import re

from google.api_core.exceptions import AlreadyExists, GoogleAPIError, NotFound, PermissionDenied
from google.auth.exceptions import GoogleAuthError
from google.cloud import secretmanager

from common.exceptions import NotReady
from common.utilities.gcp.cloud_logger import Logger, LoggerNames


logger = Logger(LoggerNames.API)


def stage_project_secret(*, project: str, secret_id: str, payload: bytes, label: str, client=None) -> str:
    parent = f'projects/{project}'
    version_args = {
        'parent': f'{parent}/secrets/{secret_id}', 'payload': {'data': payload}, 'retry': None, 'timeout': 5,
    }
    error_message = f'{label} could not be saved.'
    try:
        if client is None:
            client = secretmanager.SecretManagerServiceClient()
        try:
            response = client.add_secret_version(**version_args)
        except NotFound:
            # Another first save may create the same container before this request does.
            try:
                client.create_secret(
                    parent=parent, secret_id=secret_id, secret={'replication': {'automatic': {}}},
                    retry=None, timeout=5,
                )
            except AlreadyExists:
                pass
            response = client.add_secret_version(**version_args)

        version = response.name.rsplit('/', 1)[-1]
        if not re.fullmatch(r'[1-9][0-9]*', version):
            raise ValueError('Invalid secret version')
        return version
    except PermissionDenied as error:
        logger.warning('Secret Manager denied a project credential save.', project=project, secret_id=secret_id)
        if error.reason == 'SERVICE_DISABLED':
            raise NotReady(f'{error_message} Enable the Secret Manager API in {project}.') from None
        raise NotReady(
            f'{error_message} Create the {secret_id} secret in {project} if needed and grant the Agoge API '
            'service account Secret Version Adder and Secret Accessor on that secret.'
        ) from None
    except NotFound:
        logger.warning('Could not find the project secret after setup.', project=project, secret_id=secret_id)
        raise NotReady(f'{error_message} Verify that {secret_id} exists in {project} and try again.') from None
    except (GoogleAPIError, GoogleAuthError, OSError, ValueError) as error:
        logger.warning('Could not save a project credential.', project=project, secret_id=secret_id,
                       error_type=type(error).__name__)
        raise NotReady(f'{error_message} Check the project Secret Manager setup.') from None
