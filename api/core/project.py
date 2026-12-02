import re
from typing import Union

from pydantic import ValidationError

from common.constants.database import DatabaseTypes, DATABASE_NAME, DbCollections, ADMIN_INFO_DOCUMENT
from common.document_database import DocumentDatabaseFactory
from common.exceptions import BadRequest, AgogeValidationError
from common.models.agoge import CloudEnvModel
from common.models.users import AgogeUser
from common.utilities.gcp.cloud_env import CloudEnv
from common.utilities.gcp.cloud_logger import LoggerNames, Logger

from .assessment_llm_settings import (
    DEFAULT_ASSESSMENT_LLM_MODEL, EDITABLE_ASSESSMENT_LLM_FIELDS, AssessmentLlmProjectSettings,
)
from .mqtt_project_settings import EDITABLE_MQTT_FIELDS, MqttProjectSettings


PROJECT_SETTING_ERRORS = {
    'classroom_user': 'Classroom account must be a valid email address.',
    'max_workspaces': 'Maximum workspaces must be a whole number from 1 through 1000.',
    'spec_bucket': 'Build specification bucket must be a bucket name.',
    'student_workout_firewall': 'Student IP restrictions must be enabled or disabled.',
    'wireguard_dns_prefix': 'WireGuard DNS prefix must be a valid DNS label of at most 57 characters.',
    'wireguard_dns_suffix': 'WireGuard DNS suffix must be a valid domain within the shared DNS zone.',
    'wireguard_port': 'WireGuard UDP port must be a whole number from 1 through 65535.',
}


class ProjectSettings(CloudEnvModel):
    mqtt_url: str | None = None
    mqtt_wss_url: str | None = None
    mqtt_admin_username: str | None = None
    mqtt_admin_password_configured: bool = False
    mqtt_credential_key_configured: bool = False
    assessment_llm_enabled: bool = False
    assessment_llm_model: str = DEFAULT_ASSESSMENT_LLM_MODEL
    assessment_llm_api_key_configured: bool = False


class Project:
    def __init__(
        self,
        env_dict: dict
    ) -> None:
        self.log_name = LoggerNames.API
        self.env = CloudEnv(log_name=LoggerNames.API, env_dict=env_dict)
        self.logger = Logger(log_name=self.log_name, class_name=self.__class__.__name__)
        self.db = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            log_name=self.log_name,
            project_id=self.env.project,
        )

    def get(
        self,
        as_dict: bool = False
    ) -> Union[ProjectSettings, dict]:
        env = self.db.get(DbCollections.ADMIN_INFO, ADMIN_INFO_DOCUMENT) or self.env.get_env()
        if as_dict:
            return env
        mqtt = MqttProjectSettings(self.env.project, self.db)
        assessment = AssessmentLlmProjectSettings(self.env.get_env(), self.db, self.env.secret_client)
        return ProjectSettings(**{**env, **mqtt.public_settings(mqtt.read()), **assessment.public_settings(env)})

    def update(
        self,
        requester: AgogeUser,
        data: dict
    ) -> None:
        if not isinstance(data, dict):
            raise BadRequest('Project settings must be submitted as an object.')
        if 'project' in data:
            # WireGuard DNS names and MQTT topics use the immutable GCP project ID.
            raise BadRequest('The GCP project ID is immutable')
        if data.keys() - (PROJECT_SETTING_ERRORS.keys() | EDITABLE_MQTT_FIELDS | EDITABLE_ASSESSMENT_LLM_FIELDS):
            raise BadRequest('A submitted field cannot be edited from Project settings.')

        env = self.get(as_dict=True)
        project_data = {key: value for key, value in data.items() if key in PROJECT_SETTING_ERRORS}
        updates = self._validated_project_updates(env, project_data)
        assessment_data = {key: value for key, value in data.items() if key in EDITABLE_ASSESSMENT_LLM_FIELDS}
        if assessment_data:
            assessment = AssessmentLlmProjectSettings(self.env.get_env(), self.db, self.env.secret_client)
            updates.update(assessment.prepare_update(env, assessment_data))
        mqtt_data = {key: value for key, value in data.items() if key in EDITABLE_MQTT_FIELDS}
        mqtt_updates = {}
        if mqtt_data:
            mqtt = MqttProjectSettings(self.env.project, self.db, self.env.secret_client)
            saved = mqtt.read()
            suffix = env.get('parent_dns_suffix') or env.get('dns_suffix') or ''
            mqtt_updates = mqtt.prepare_update(saved, mqtt_data, suffix)

        if mqtt_updates:
            def save(transaction):
                mqtt.commit(saved, mqtt_updates, transaction)
                if updates:
                    document = self.db.db.collection(DbCollections.ADMIN_INFO.value).document(ADMIN_INFO_DOCUMENT)
                    transaction.set(document, updates, merge=True)

            self.db.transaction(save)
        elif updates:
            self.db.update(DbCollections.ADMIN_INFO, doc_id=ADMIN_INFO_DOCUMENT, data=updates)

        if updates:
            self.env.get_env().update(updates)
        if updates or mqtt_updates:
            self.logger.info('Updated project settings', requester=requester.uid)

    def _validated_project_updates(self, env, data):
        if not data:
            return {}
        if 'classroom_user' in data and data['classroom_user'] is not None and not self._validate_email(data['classroom_user']):
            raise AgogeValidationError(PROJECT_SETTING_ERRORS['classroom_user'])
        if 'max_workspaces' in data and (
            isinstance(data['max_workspaces'], bool) or data['max_workspaces'] is None
        ):
            raise AgogeValidationError(PROJECT_SETTING_ERRORS['max_workspaces'])
        try:
            validated = CloudEnvModel(**{**env, **data})
        except ValidationError as error:
            location = error.errors(include_input=False, include_context=False)[0]['loc']
            field = location[0] if location else 'wireguard_dns_suffix'
            raise AgogeValidationError(PROJECT_SETTING_ERRORS.get(field, 'Project settings are invalid.')) from None
        if 'max_workspaces' in data and validated.max_workspaces < 1:
            raise AgogeValidationError(PROJECT_SETTING_ERRORS['max_workspaces'])
        return {key: getattr(validated, key) for key in data}

    @staticmethod
    def _validate_email(value: str) -> bool:
        pattern = r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$"
        return isinstance(value, str) and re.fullmatch(pattern, value) is not None
