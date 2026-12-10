"""Point a tenant at the IAM-only controller without editing tenant app settings."""
import argparse

from google.api_core.exceptions import GoogleAPIError

from cloud_deployment.operations.env_and_quotas.gcloud_environment_manager import GcloudEnvironmentManager
from cloud_deployment.operations.env_and_quotas.project_menu import configured_shared_project
from cloud_deployment.utilities import console as ui
from common.exceptions import AgogeValidationError
from common.services.wireguard_hub import controller_url, settings_ref


def cli(argv):
    parser = argparse.ArgumentParser(prog='python setup.py wireguard-hub-client', description=__doc__)
    parser.add_argument('--project', required=True, help='Registered Agoge tenant project ID.')
    parser.add_argument('--controller-url', required=True, type=controller_url,
                        help='Exact controller run.app URL from the shared hub deployment.')
    args = parser.parse_args(argv)
    env = GcloudEnvironmentManager(load_configurations=False)
    env.ensure_credentials(quota_project=configured_shared_project())
    try:
        tenants = env.load_configurations()
        if args.project not in {row['project_id'] for row in tenants.values()}:
            raise AgogeValidationError('Choose a registered, visible tenant project ID.')
        document = settings_ref(args.project)
        current = (document.get().to_dict() or {}).get('controller_url')
        if current and current != args.controller_url:
            raise AgogeValidationError('A different controller is already configured. Drain hub labs before migration.')
        if not current:
            document.set({'controller_url': args.controller_url}, merge=True)
    except GoogleAPIError as exc:
        raise AgogeValidationError(f'Could not configure the controller for {args.project}: {exc}') from exc
    ui.success(f'{args.project} uses {args.controller_url} for hub-connected physical labs.')
