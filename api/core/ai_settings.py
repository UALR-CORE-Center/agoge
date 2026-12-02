"""Project-wide AI configuration and Secret Manager access."""

import re
from dataclasses import dataclass, field

from google.api_core.exceptions import AlreadyExists, GoogleAPIError, NotFound as SecretNotFound, PermissionDenied
from google.auth.exceptions import GoogleAuthError
from google.cloud import secretmanager

from common.constants.database import ADMIN_INFO_DOCUMENT, DbCollections
from common.exceptions import BadRequest, NotReady
from common.utilities.gcp.cloud_logger import Logger, LoggerNames
from common.utilities.gcp.shared_secrets import shared_api_secret_names


DEFAULT_AI_MODEL = 'gpt-4o-mini'
AI_OPENAI_SECRET = 'agoge-openai-api-key'
EDITABLE_AI_FIELDS = frozenset({'ai_enabled', 'ai_model', 'ai_api_key'})
_KEY_VERSION = 'ai_api_key_version'
_LEGACY_KEY_VERSION = 'assessment_llm_api_key_version'
_LEGACY_OPENAI_SECRET = 'agoge-assessment-openai-api-key'
_MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')
_VERSION = re.compile(r'[1-9][0-9]*')
_ACCESS_ERRORS = (GoogleAPIError, GoogleAuthError, OSError, ValueError)
logger = Logger(LoggerNames.API)


@dataclass(frozen=True)
class AiConfiguration:
    model: str
    api_key: str = field(repr=False)


class AiProjectSettings:
    def __init__(self, env: dict, db, secret_client=None):
        self.env = env
        self.db = db
        self._secret_client = secret_client

    @property
    def secret_client(self):
        if self._secret_client is None:
            self._secret_client = secretmanager.SecretManagerServiceClient()
        return self._secret_client

    @property
    def secret_path(self):
        return f"projects/{self.env['project']}/secrets/{AI_OPENAI_SECRET}"

    @staticmethod
    def _enabled(settings):
        return settings.get('ai_enabled', settings.get('assessment_llm_enabled')) is True

    @staticmethod
    def _model(settings):
        configured = settings.get('ai_model', settings.get('assessment_llm_model'))
        return configured if isinstance(configured, str) and _MODEL_ID.fullmatch(configured) else DEFAULT_AI_MODEL

    def public_settings(self, settings):
        _, version = self._dedicated_key(settings)
        configured = isinstance(version, str) and bool(_VERSION.fullmatch(version))
        if version is None:
            try:
                configured = bool(self._lookup_key(settings))
            except NotReady:
                configured = False
        return {
            'ai_enabled': self._enabled(settings),
            'ai_model': self._model(settings),
            'ai_api_key_configured': configured,
        }

    def prepare_update(self, settings, data):
        updates = {}
        if 'ai_enabled' in data:
            enabled = data['ai_enabled']
            if type(enabled) is not bool:
                raise BadRequest('AI integration must be enabled or disabled.')
            updates['ai_enabled'] = enabled
        if 'ai_model' in data:
            model = data['ai_model']
            if not isinstance(model, str) or not _MODEL_ID.fullmatch(model.strip()):
                raise BadRequest('Enter a valid OpenAI model ID.')
            updates['ai_model'] = model.strip()

        submitted = data.get('ai_api_key')
        if submitted is not None and not isinstance(submitted, str):
            raise BadRequest('OpenAI API key must be text.')
        key = submitted.strip() if submitted is not None else ''
        if key and (len(key) > 4096 or any(not 33 <= ord(char) <= 126 for char in key)):
            raise BadRequest('OpenAI API key contains invalid characters or is too long.')

        if key:
            updates[_KEY_VERSION] = self._stage_key(key)
        elif updates.get('ai_enabled') and not self._lookup_key(settings):
            raise BadRequest('Configure an OpenAI API key before enabling AI integration.')
        return updates

    def runtime(self) -> AiConfiguration:
        """Load current settings so all Cloud Run instances honor administrator changes."""
        settings = self.db.get(DbCollections.ADMIN_INFO, doc_id=ADMIN_INFO_DOCUMENT) or self.env
        if not self._enabled(settings):
            raise NotReady('AI integration is disabled in Project Settings.')
        key = self._lookup_key(settings)
        if not key:
            raise NotReady('AI integration needs an OpenAI API key in Project Settings.')
        return AiConfiguration(model=self._model(settings), api_key=key)

    def _dedicated_key(self, settings):
        version = settings.get(_KEY_VERSION)
        if version is not None:
            return self.secret_path, version
        # Earlier deployments pinned versions in an assessment-specific secret.
        legacy_path = f"projects/{self.env['project']}/secrets/{_LEGACY_OPENAI_SECRET}"
        return legacy_path, settings.get(_LEGACY_KEY_VERSION)

    def _lookup_key(self, settings):
        secret_path, version = self._dedicated_key(settings)
        if version is not None:
            if not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise NotReady('The stored OpenAI API key reference is invalid.')
            path = f'{secret_path}/versions/{version}'
        else:
            # Honor the existing project's explicit shared-secret selection.
            # An unreadable selected key never falls back to another project.
            env = {**settings, 'project': self.env['project']}
            try:
                shared = 'openai_api_key' in shared_api_secret_names(env)
            except ValueError:
                raise NotReady('The project OpenAI API key source is invalid.') from None
            project = env['parent_project'] if shared else self.env['project']
            path = f'projects/{project}/secrets/openai_api_key/versions/latest'
        try:
            response = self.secret_client.access_secret_version(name=path, retry=None, timeout=5)
            key = response.payload.data.decode().strip()
        except SecretNotFound:
            if version is None:
                return None
            raise NotReady('The saved OpenAI API key could not be read from Secret Manager.') from None
        except _ACCESS_ERRORS:
            raise NotReady('The OpenAI API key could not be read from Secret Manager.') from None
        return key or None

    def _stage_key(self, key):
        project = self.env['project']
        version_args = {'parent': self.secret_path, 'payload': {'data': key.encode()}, 'retry': None, 'timeout': 5}
        try:
            try:
                response = self.secret_client.add_secret_version(**version_args)
            except SecretNotFound:
                # First save on a fresh project. A concurrent save may create the same container.
                try:
                    self.secret_client.create_secret(
                        parent=f'projects/{project}', secret_id=AI_OPENAI_SECRET,
                        secret={'replication': {'automatic': {}}}, retry=None, timeout=5,
                    )
                except AlreadyExists:
                    pass
                response = self.secret_client.add_secret_version(**version_args)

            version = response.name.rsplit('/', 1)[-1]
            if not _VERSION.fullmatch(version):
                raise ValueError('Invalid secret version')
        except PermissionDenied as error:
            logger.warning('Secret Manager denied the OpenAI API key save.', project=project)
            if error.reason == 'SERVICE_DISABLED':
                raise NotReady(f'The OpenAI API key could not be saved. Enable the Secret Manager API in {project}.') from None
            raise NotReady(
                f'The OpenAI API key could not be saved. Create the {AI_OPENAI_SECRET} secret in {project} '
                'if needed and grant the Agoge API service account Secret Version Adder and Secret Accessor on that secret.'
            ) from None
        except SecretNotFound:
            logger.warning('Could not find the dedicated OpenAI secret after setup.', project=project)
            raise NotReady(
                f'The OpenAI API key could not be saved. Verify that {AI_OPENAI_SECRET} exists in {project} and try again.'
            ) from None
        except _ACCESS_ERRORS as error:
            logger.warning('Could not save the OpenAI API key.', project=project, error_type=type(error).__name__)
            raise NotReady('The OpenAI API key could not be saved. Check the project Secret Manager setup.') from None
        return version
