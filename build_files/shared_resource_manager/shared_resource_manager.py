"""Compatibility entry point for the application hub and legacy numbered tasks."""

import sys
from argparse import ArgumentParser
from pathlib import Path

# Support running this file directly, as well as importing the package.
if __name__ == '__main__':
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / 'build_files'), str(root / 'cloud_functions')]

from cloud_deployment.operations.app_install_updates.shared_server_setup import interactive
from cloud_deployment.operations.env_and_quotas.environment_variables import EnvironmentVariables
from cloud_deployment.operations.env_and_quotas.gcloud_environment_manager import GcloudEnvironmentManager
from cloud_deployment.operations.env_and_quotas.project_menu import configured_shared_project
from cloud_deployment.operations.images_and_specs.default_server_image import DefaultServerImage
from cloud_deployment.operations.lab_management.shared_lab_manager import SharedLabManager
from cloud_deployment.utilities import console as ui
from common.exceptions import AgogeValidationError


def main() -> None:
    parser = ArgumentParser(description='Manage the configured application hub. Prefer python setup.py.')
    parser.add_argument('--task', '-t', type=int, choices=[0, 1, 2, 3, 99],
                        help='Legacy maintenance tasks (0 all, 1 labs, 2 images, 3 environment, 99 exit).')
    task = parser.parse_args().task
    if task == 99:
        return

    project = configured_shared_project()
    auth = GcloudEnvironmentManager(load_configurations=False)
    auth.ensure_credentials(account=auth.set_account(), quota_project=project)
    if task is None:
        interactive(auth.get_current_account(), standalone=True)
        return

    ui.section(f'Legacy shared maintenance in {project}')
    if task in (0, 1):
        SharedLabManager(parent_project_id=project).run()
    if task in (0, 2):
        DefaultServerImage(project=project).run()
    if task in (0, 3):
        EnvironmentVariables(project=project).run(application_hub=True)


if __name__ == '__main__':
    try:
        main()
    except AgogeValidationError as exc:
        ui.error(exc)
        raise SystemExit(1) from exc
