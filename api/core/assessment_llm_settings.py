"""Project configuration and Secret Manager access for assessment generation."""

import re
from dataclasses import dataclass, field

from google.api_core.exceptions import GoogleAPIError, NotFound as SecretNotFound
from google.auth.exceptions import GoogleAuthError
from google.cloud import secretmanager

from common.constants.database import ADMIN_INFO_DOCUMENT, DbCollections
from common.exceptions import BadRequest, NotReady
from common.utilities.gcp.shared_secrets import shared_api_secret_names


DEFAULT_ASSESSMENT_LLM_MODEL = 'gpt-4o-mini'
ASSESSMENT_LLM_SECRET = 'agoge-assessment-openai-api-key'
EDITABLE_ASSESSMENT_LLM_FIELDS = frozenset({
    'assessment_llm_enabled', 'assessment_llm_model', 'assessment_llm_api_key',
})
_KEY_VERSION = 'assessment_llm_api_key_version'
_MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')
_VERSION = re.compile(r'[1-9][0-9]*')
_ACCESS_ERRORS = (GoogleAPIError, GoogleAuthError, OSError, ValueError)


@dataclass(frozen=True)
class AssessmentLlmConfiguration:
    model: str
    api_key: str = field(repr=False)


class AssessmentLlmProjectSettings:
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
        return f"projects/{self.env['project']}/secrets/{ASSESSMENT_LLM_SECRET}"

    @staticmethod
    def _model(settings):
        configured = settings.get('assessment_llm_model')
        return configured if isinstance(configured, str) and _MODEL_ID.fullmatch(configured) else DEFAULT_ASSESSMENT_LLM_MODEL

    def public_settings(self, settings):
        version = settings.get(_KEY_VERSION)
        configured = isinstance(version, str) and bool(_VERSION.fullmatch(version))
        if version is None:
            try:
                configured = bool(self._lookup_key(settings))
            except NotReady:
                configured = False
        return {
            'assessment_llm_enabled': settings.get('assessment_llm_enabled') is True,
            'assessment_llm_model': self._model(settings),
            'assessment_llm_api_key_configured': configured,
        }

    def prepare_update(self, settings, data):
        updates = {}
        if 'assessment_llm_enabled' in data:
            enabled = data['assessment_llm_enabled']
            if type(enabled) is not bool:
                raise BadRequest('Assessment AI generation must be enabled or disabled.')
            updates['assessment_llm_enabled'] = enabled
        if 'assessment_llm_model' in data:
            model = data['assessment_llm_model']
            if not isinstance(model, str) or not _MODEL_ID.fullmatch(model.strip()):
                raise BadRequest('Assessment AI model must be a valid OpenAI model ID.')
            updates['assessment_llm_model'] = model.strip()

        submitted = data.get('assessment_llm_api_key')
        if submitted is not None and not isinstance(submitted, str):
            raise BadRequest('Assessment OpenAI API key must be text.')
        key = submitted.strip() if submitted is not None else ''
        if key and (len(key) > 4096 or any(not 33 <= ord(char) <= 126 for char in key)):
            raise BadRequest('Assessment OpenAI API key contains invalid characters or is too long.')

        if key:
            updates[_KEY_VERSION] = self._stage_key(key)
        elif updates.get('assessment_llm_enabled') and not self._lookup_key(settings):
            raise BadRequest('Configure an OpenAI API key before enabling assessment AI generation.')
        return updates

    def runtime(self) -> AssessmentLlmConfiguration:
        """Load current settings so all Cloud Run instances honor administrator changes."""
        settings = self.db.get(DbCollections.ADMIN_INFO, doc_id=ADMIN_INFO_DOCUMENT) or self.env
        if settings.get('assessment_llm_enabled') is not True:
            raise NotReady('Assessment AI generation is disabled in Project settings.')
        key = self._lookup_key(settings)
        if not key:
            raise NotReady('Assessment AI generation needs an OpenAI API key in Project settings.')
        return AssessmentLlmConfiguration(model=self._model(settings), api_key=key)

    def _lookup_key(self, settings):
        version = settings.get(_KEY_VERSION)
        if version is not None:
            if not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise NotReady('The stored assessment OpenAI API key reference is invalid.')
            path = f'{self.secret_path}/versions/{version}'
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
            raise NotReady('The saved assessment OpenAI API key could not be read from Secret Manager.') from None
        except _ACCESS_ERRORS:
            raise NotReady('The assessment OpenAI API key could not be read from Secret Manager.') from None
        return key or None

    def _stage_key(self, key):
        try:
            version = self.secret_client.add_secret_version(
                parent=self.secret_path, payload={'data': key.encode()}, retry=None, timeout=5,
            ).name.rsplit('/', 1)[-1]
            if not _VERSION.fullmatch(version):
                raise ValueError('Invalid secret version')
        except _ACCESS_ERRORS:
            raise NotReady('The assessment OpenAI API key could not be saved. Check the project Secret Manager setup.') from None
        return version
