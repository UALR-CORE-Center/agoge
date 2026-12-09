# agoge/setup.py
# ruff: noqa: E402  -- the source roots below must be on sys.path before the project imports
import sys
import re
from pathlib import Path

# Same roots as PYTHONPATH=.:build_files:cloud_functions; cloud_functions is needed because a
# maintenance operation imported by menu_options pulls in cloud_fn_utilities at module load.
_ROOT = Path(__file__).resolve().parent
for _source_root in (_ROOT, _ROOT / 'build_files', _ROOT / 'cloud_functions'):
    if str(_source_root) not in sys.path:
        sys.path.insert(0, str(_source_root))

from argparse import ArgumentParser, ArgumentDefaultsHelpFormatter
from cloud_deployment.utilities import console as ui
from cloud_deployment.operations.env_and_quotas.gcloud_environment_manager import GcloudEnvironmentManager
from cloud_deployment.utilities.menu_options import (
    SetupCategories,
    SetupOptions,
    display_main_menu,
    display_sub_menu,
    get_main_menu_categories,
    get_user_selection,
    category_menu
)
from cloud_deployment.setup_manager import SetupManager
from common.exceptions import AgogeValidationError
from cloud_deployment.operations.env_and_quotas.project_menu import ProjectMenu, configured_shared_project
from common.constants.database import DATABASE_NAME, DbCollections


def main():
    """
    Entry point for the setup script.
    Handles:
      1. Parsing command-line arguments.
      2. Managing gcloud account and environment selection.
      3. Displaying and processing menu options for various setup tasks.
    """
    if sys.argv[1:2] == ['shared-servers']:
        from cloud_deployment.operations.app_install_updates.shared_server_setup import cli
        cli(sys.argv[2:])
        return

    if sys.argv[1:2] == ['wireguard-hub-client']:
        from cloud_deployment.operations.app_install_updates.wireguard_hub_client import cli
        cli(sys.argv[2:])
        return

    if sys.argv[1:2] == ['deploy-tenant']:
        from googleapiclient import discovery
        from googleapiclient.errors import HttpError

        from cloud_deployment.operations.app_install_updates.deployment_version import DeploymentVersion
        from cloud_deployment.operations.app_install_updates.install_update_manager import InstallUpdateManager

        deploy_parser = ArgumentParser(prog='python setup.py deploy-tenant',
                                       description='Update a registered tenant from this Git checkout.')
        deploy_parser.add_argument('--project', required=True)
        deploy_parser.add_argument('--release', help='An exact Git release tag at the checked-out commit.')
        deploy_args = deploy_parser.parse_args(sys.argv[2:])
        project = deploy_args.project
        if (not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', project)
                or project == configured_shared_project()):
            deploy_parser.error('--project must be a child Google Cloud project ID')
        source = DeploymentVersion.from_checkout(deploy_args.release)
        GcloudEnvironmentManager(load_configurations=False).ensure_credentials(prompt=False)
        hub = configured_shared_project()
        documents = discovery.build('firestore', 'v1', cache_discovery=False).projects().databases().documents()
        try:
            registration = documents.get(
                name=f'projects/{hub}/databases/{DATABASE_NAME}/documents/{DbCollections.PROJECT_INFO.value}/{project}',
                mask_fieldPaths=['project_name'],
            ).execute()
        except HttpError as exc:
            message = (f'{project} is not a tenant registered in the application hub.' if exc.resp.status == 404
                       else f'Tenant registration for {project} could not be verified (HTTP {exc.resp.status}).')
            raise AgogeValidationError(message) from exc
        if registration.get('fields', {}).get('project_name', {}).get('stringValue') != project:
            raise AgogeValidationError(f'{project} is not a tenant registered in the application hub.')
        if not InstallUpdateManager(project, source).run_update(noninteractive=True):
            raise SystemExit(1)
        return

    if sys.argv[1:2] == ['guacamole-tls']:
        from cloud_deployment.operations.guacamole_image_management.shared_tls_setup import cli

        cli(sys.argv[2:])
        return

    # Parse arguments
    parser = ArgumentParser(
        formatter_class=ArgumentDefaultsHelpFormatter,
        epilog='Run setup.py shared-servers --help to deploy the hub, setup.py wireguard-hub-client --help to connect a tenant, or '
               'setup.py guacamole-tls --help for shared certificates.',
    )
    parser.add_argument(
        "-s",
        "--suppress",
        default=None,
        help="Suppress input prompts and accept all defaults."
    )
    parser.add_argument(
        "-u",
        "--use-shared-resource",
        default=True,
        help="Whether to use the central shared resources for the project"
    )
    parser.add_argument(
        "--reauthenticate",
        "--refresh-gcp-auth",
        action="store_true",
        help=(
            "Force a browser login and refresh both gcloud credentials and "
            "Application Default Credentials before setup starts."
        ),
    )
    parser.add_argument(
        '--hide-environment', action='append', default=[], metavar='PROJECT_OR_NAME',
        help='Hide an entry in the shared setup menu without deleting its GCP project.',
    )
    parser.add_argument(
        '--show-environment', action='append', default=[], metavar='PROJECT_OR_NAME',
        help='Restore a hidden setup menu entry.',
    )
    parser.add_argument(
        '--rename-environment', action='append', nargs=2, default=[],
        metavar=('PROJECT_OR_NAME', 'MENU_NAME'),
        help='Change a shared setup menu label without changing the project ID or URL path.',
    )
    args = vars(parser.parse_args())
    suppress = args['suppress']  # Not currently used, but set up for future expansions
    use_shared_resource = args['use_shared_resource']

    # Authenticate before the environment manager queries the shared Firestore
    # database. gcloud and Python client libraries use separate credential
    # stores, so both must be checked and synchronized first.
    ui.banner("Agoge Setup", "Deployment and administration for Agoge lab environments")
    env_manager = GcloudEnvironmentManager(load_configurations=False)
    with ui.status("Checking the active Google Cloud account"):
        current_account = env_manager.get_current_account()

    if current_account:
        ui.info(f"Currently logged in as {current_account}")
    else:
        ui.warning("No active Google Cloud account found. Setup can authenticate now.")

    # Allow user to pick/change accounts and environments
    selected_account = env_manager.set_account()
    env_manager.ensure_credentials(
        account=selected_account,
        quota_project=configured_shared_project(),
        force=args["reauthenticate"],
    )
    if args['hide_environment'] or args['show_environment'] or args['rename_environment']:
        ProjectMenu().update(
            hide=args['hide_environment'], show=args['show_environment'],
            rename=args['rename_environment'],
        )
        env_manager.load_configurations()
        env_manager.display_menu()
        return
    while True:
        env_manager.display_menu(include_shared_servers=True)
        selected_env = env_manager.select_environment(include_shared_servers=True)
        if selected_env is not None:
            break
        from cloud_deployment.operations.app_install_updates.shared_server_setup import interactive
        if not interactive(env_manager.get_current_account()):
            return
        # The hub may have just created the registry or added a tenant.
        env_manager.invalidate_configurations()

    project_id = env_manager.switch_environment(selected_env)
    ui.banner("Session", None, {
        "Environment": selected_env, "Project": project_id,
        "Account": env_manager.get_current_account(),
    })

    # Main interactive loop
    while True:
        # 1. Display the main category menu (top-level)
        display_main_menu()
        category_choice = get_user_selection(
            valid_choices=[category.value for category in get_main_menu_categories()]
        )
        selected_category = SetupCategories(category_choice)

        if selected_category == SetupCategories.EXIT:
            ui.info("Exiting the setup script. Goodbye!")
            break

        # 2. Display the sub-menu for the chosen category
        display_sub_menu(selected_category)
        sub_options = category_menu[selected_category]["options"]

        # 3. Process the user’s sub-menu choice
        sub_choice = get_user_selection(len(sub_options))
        chosen_option, _ = sub_options[sub_choice - 1]  # (SetupOptions, description)

        if chosen_option == SetupOptions.BACK:
            continue

        # 4. Run the selected setup operation
        setup_manager = SetupManager(selection=chosen_option, project=project_id)
        setup_manager.run()


if __name__ == '__main__':
    try:
        main()
    except AgogeValidationError as exc:
        ui.error(exc)
        raise SystemExit(1) from exc
    except KeyboardInterrupt:
        ui.console.print()
        ui.warning("Setup interrupted.")
        raise SystemExit(130)
