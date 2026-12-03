from common.exceptions import AgogeValidationError
from common.models.agoge import AssessmentModel
from common.utilities.gcp.bucket_manager import BucketManager
from common.utilities.gcp.cloud_logger import LoggerNames


def supports_http_assessment(server: dict) -> bool:
    return not any(server.get(flag) for flag in
                   ('hidden', 'community_server', 'community_proxy', 'wireguard_gateway'))


class AssessmentValidator:
    def __init__(
        self,
        config: dict
    ) -> None:
        self.config = config

    def load(self) -> dict:
        config = self.config
        servers = config.get('servers') or []
        server_names = [server['name'] for server in servers]

        assessment = config.get('assessment')
        assessment_script = config.get('assessment_script')

        if assessment_server := assessment.get('server'):
            if assessment_server not in server_names:
                raise AgogeValidationError(
                    f"Invalid Server: Assessment uses a script on the server '{assessment_server}' "
                    f"that does not exist in the specification"
                )

        if assessment_script:
            script_names = BucketManager(log_name=LoggerNames.API).get_scripts()
            script_name = assessment_script.get('script')
            if script_name not in script_names:
                raise AgogeValidationError(
                    f"Invalid Script: Assessment uses the script '{script_name}' "
                    f"that does not exist in the cloud bucket for startup scripts"
                )

            script_server = assessment_script.get('server')
            if script_server:
                server_details = next(
                    (
                        server
                        for server in config.get('servers', [])
                        if server['name'] == script_server
                    ), None
                )
                if server_details:
                    assessment_script['operating_system'] = server_details['details']['os']

        # Validate final model
        model = AssessmentModel(**assessment)
        for check in model.checks or []:
            targets = [server for server in servers if server['name'] == check.server]
            if len(targets) != 1 or not supports_http_assessment(targets[0]):
                raise AgogeValidationError(
                    f"Assessment check '{check.title}' must select a server assigned to the learner's Workout."
                )
            details = targets[0].get('details') or {}
            operating_system = details.get('os')
            if operating_system and str(operating_system).casefold() != 'linux':
                raise AgogeValidationError(f"Assessment check '{check.title}' requires a Linux server.")
        return config
