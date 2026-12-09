import os
import shutil
import sys
import subprocess
from pathlib import Path
from typing import Sequence

import requests
from dotenv import load_dotenv
from google.api_core.exceptions import Forbidden, NotFound

from common.exceptions import AgogeValidationError
from cloud_deployment.utilities import console as ui
from .project_menu import ProjectMenu

ENV_FILE = Path("main_app/api/.env")
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


def _registry_needs_setup(error: Exception) -> bool:
    # FirestoreDatabase may wrap errors raised while creating the client.
    if isinstance(error, RuntimeError):
        error = error.__cause__
    if isinstance(error, NotFound):
        return 'database' in str(error).casefold()
    if not isinstance(error, Forbidden):
        return False
    if error.reason:
        return error.reason == 'SERVICE_DISABLED' and (error.metadata or {}).get(
            'service', 'firestore.googleapis.com'
        ) == 'firestore.googleapis.com'
    # Older gRPC clients may only include the API name and status in the message.
    message = str(error).casefold()
    firestore_api = 'firestore api' in message or 'firestore.googleapis.com' in message
    return firestore_api and ('is disabled' in message or 'has not been used' in message)


class GcloudEnvironmentManager:
    """
    Manages environment switching, account setting, and .env file updates.
    """

    def __init__(self, env_file=ENV_FILE, *, load_configurations: bool = True) -> None:
        self.env_file = env_file
        self.configurations = None  # An empty registry is a valid, loaded result.
        self._validated_account = None
        self._gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
        if load_configurations:
            self.load_configurations()

    def load_configurations(self) -> dict:
        """Load environment configurations"""
        projects = ProjectMenu().configurations()
        self.configurations = projects
        return projects

    def invalidate_configurations(self) -> None:
        """Read the registry again on the next menu display after hub administration."""
        self.configurations = None

    def _run_gcloud(
        self,
        args: Sequence[str],
        *,
        interactive: bool = False,
        timeout: int | None = None,
    ) -> subprocess.CompletedProcess:
        """Run gcloud without hiding interactive authentication prompts."""
        if not self._gcloud:
            raise AgogeValidationError(
                "Google Cloud CLI was not found. Install it and ensure gcloud is on PATH."
            )

        command = [self._gcloud, *args]
        try:
            return subprocess.run(
                command,
                capture_output=not interactive,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AgogeValidationError(
                f"Timed out while running: gcloud {' '.join(args)}"
            ) from exc

    @staticmethod
    def _gcloud_error(result: subprocess.CompletedProcess) -> str:
        return (result.stderr or result.stdout or "Unknown gcloud error").strip()

    def get_current_account(self):
        """Get the currently logged-in gcloud account."""
        result = self._run_gcloud(
            ["config", "get-value", "account"],
            timeout=30,
        )
        if result.returncode != 0:
            ui.error(f"{self._gcloud_error(result)}")
            return None
        account = result.stdout.strip()
        return account if account and account != "(unset)" else None

    def set_account(self):
        """Allow the user to set a different gcloud account."""
        current_account = self.get_current_account()
        result = self._run_gcloud(["auth", "list"], timeout=30)
        if result.returncode != 0:
            raise AgogeValidationError(
                f"Unable to list gcloud accounts: {self._gcloud_error(result)}"
            )
        ui.panel("Google Cloud accounts", result.stdout.strip())
        new_account = ui.prompt(
            "Account email to use (Enter keeps the current one):"
        ).strip()
        if not new_account or (current_account and new_account.casefold() == current_account.casefold()):
            ui.info("Keeping the current account.")
            return current_account

        result = self._run_gcloud(
            ["config", "set", "account", new_account],
            timeout=30,
        )
        if result.returncode != 0:
            raise AgogeValidationError(
                f"Unable to select account {new_account}: {self._gcloud_error(result)}"
            )
        ui.success(f"Successfully set account to: {new_account}")
        return new_account

    def ensure_credentials(
        self,
        *,
        account: str | None = None,
        quota_project: str | None = None,
        force: bool = False,
        prompt: bool = True,
    ) -> None:
        """Validate both gcloud credentials and ADC, refreshing when needed."""
        account = account or self.get_current_account()
        if force:
            self.refresh_credentials(
                account=account,
                quota_project=quota_project,
                force=force,
            )
            return

        failures = self._credential_failures(account)
        if failures:
            reason = "; ".join(failures)
            if prompt:
                answer = ui.prompt(
                    f"Google Cloud credentials need attention ({reason}). "
                    f"Re-authenticate now? (Y/n):"
                ).strip().lower()
                if answer not in {"", "y", "yes"}:
                    raise AgogeValidationError(
                        "Google Cloud authentication is required. Run "
                        "`python setup.py --reauthenticate`."
                    )
                self.refresh_credentials(
                    account=account,
                    quota_project=quota_project,
                    # If the CLI login still works, it may be able to repair ADC
                    # from its cache without opening a browser.
                    force=not account or any(failure.startswith("gcloud login") for failure in failures),
                )
                return
            raise AgogeValidationError(
                f"Google Cloud credentials are not usable ({reason}). Run "
                "`python setup.py --reauthenticate`."
            )

        if quota_project:
            self.set_adc_quota_project(quota_project)
        self._validated_account = account

    def refresh_credentials(
        self,
        *,
        account: str | None = None,
        quota_project: str | None = None,
        force: bool = True,
    ) -> None:
        """Refresh the CLI login and write the same identity to ADC."""
        adc_override = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        if adc_override:
            raise AgogeValidationError(
                "GOOGLE_APPLICATION_CREDENTIALS is set, so Python is using that "
                f"credential file instead of user ADC: {adc_override}. Unset it before "
                "running `python setup.py --reauthenticate`, or grant that service "
                "account the required permissions."
            )

        ui.info(
            "Refreshing gcloud and Application Default Credentials. "
            "Complete the browser sign-in if prompted."
        )
        self._validated_account = None
        account = self._login_with_adc(account, quota_project, force=force)
        failures = self._credential_failures(account)
        if failures and not force:
            # Some cached logins succeed without repairing stale ADC. Force the
            # combined authorization once so both stores get fresh credentials.
            ui.info("Cached login did not repair Application Default Credentials. Starting a fresh sign-in.")
            account = self._login_with_adc(account, quota_project, force=True)
            failures = self._credential_failures(account)
        if failures:
            raise AgogeValidationError(
                "Authentication completed, but credential validation failed: "
                + "; ".join(failures)
            )
        if quota_project:
            self.set_adc_quota_project(quota_project)
        self._validated_account = account
        ui.success("gcloud and Application Default Credentials are ready.")

    def _login_with_adc(self, account: str | None, quota_project: str | None, *, force: bool) -> str:
        args = ["auth", "login"]
        if account:
            args.append(account)
        args.append("--update-adc")
        if force:
            args.append("--force")
        if quota_project:
            args.append(f"--project={quota_project}")

        # Preserve browser URLs and security-key prompts on the user's terminal.
        if self._run_gcloud(args, interactive=True).returncode != 0:
            raise AgogeValidationError(
                "gcloud sign-in could not update both credential stores. Check the error above and retry "
                "`python setup.py --reauthenticate`."
            )
        active_account = self.get_current_account()
        if not active_account or (account and active_account.casefold() != account.casefold()):
            raise AgogeValidationError(
                "gcloud did not activate the selected account. "
                "Run `python setup.py --reauthenticate` and select the intended account."
            )
        return active_account

    def _credential_failures(self, account: str | None) -> list[str]:
        failures = []
        if not account:
            failures.append("no active gcloud account")
        else:
            cli_token = self._run_gcloud(
                ["auth", "print-access-token", account],
                timeout=45,
            )
            if cli_token.returncode != 0 or not cli_token.stdout.strip():
                failures.append(self._token_failure(
                    "gcloud login", cli_token, "gcloud auth print-access-token"
                ))

        adc_token = self._run_gcloud(
            ["auth", "application-default", "print-access-token"],
            timeout=45,
        )
        if adc_token.returncode != 0 or not adc_token.stdout.strip():
            failures.append(self._token_failure(
                "Application Default Credentials", adc_token,
                "gcloud auth application-default print-access-token",
            ))
        elif account and not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            if failure := self._adc_identity_failure(account, adc_token.stdout.strip()):
                failures.append(failure)
        return failures

    @staticmethod
    def _adc_identity_failure(account: str, token: str) -> str | None:
        # The token is passed only in the authorization header. Keep request
        # errors and response payloads out of terminal diagnostics.
        try:
            response = requests.get(
                GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {token}"},
                timeout=10, allow_redirects=False,
            )
            response.raise_for_status()
            profile = response.json()
        except (requests.RequestException, ValueError):
            return "Application Default Credentials account could not be verified with Google"
        email = profile.get("email") if isinstance(profile, dict) else None
        if not isinstance(email, str) or profile.get("email_verified") is not True:
            return "Application Default Credentials do not identify a verified Google account"
        if email.casefold() != account.casefold():
            return "Application Default Credentials belong to a different Google account"
        return None

    @staticmethod
    def _token_failure(label: str, result: subprocess.CompletedProcess, command: str) -> str:
        """Describe known token failures without echoing tokens or raw error bodies."""
        error = (result.stderr or "").lower()
        if result.returncode == 0:
            reason = "gcloud returned no access token"
        elif any(value in error for value in ("invalid_grant", "invalid_rapt", "reauth", "expired or revoked")):
            reason = "the stored login needs browser re-authentication; run `python setup.py --reauthenticate`"
        elif any(value in error for value in ("default credentials were not found", "could not automatically determine credentials")):
            reason = "the credential file was not found"
        elif any(value in error for value in ("connection", "proxy", "ssl", "certificate", "timed out", "name resolution")):
            reason = "a network, proxy, or TLS error prevented token validation"
        elif any(value in error for value in ("permission_denied", "permission denied", "serviceusage.services.use", "quota project")):
            reason = "a permission or quota-project error prevented validation"
        elif any(value in error for value in ("jsondecodeerror", "not a valid json")):
            reason = "the credential file could not be parsed"
        else:
            reason = f"gcloud exited with code {result.returncode}"
        redirect = "> $null" if os.name == "nt" else "> /dev/null"
        return (
            f"{label} validation failed ({reason}). "
            f"To see gcloud's error, run `{command} {redirect}` in "
            + ("PowerShell" if os.name == "nt" else "a terminal")
        )

    def set_adc_quota_project(self, project_id: str) -> None:
        """Set the quota project used by local Python client libraries."""
        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            ui.warning(
                "Skipping ADC quota-project update because "
                "GOOGLE_APPLICATION_CREDENTIALS is set."
            )
            return
        result = self._run_gcloud(
            [
                "auth",
                "application-default",
                "set-quota-project",
                project_id,
            ],
            timeout=45,
        )
        if result.returncode != 0:
            raise AgogeValidationError(
                f"Unable to set ADC quota project to {project_id}: "
                f"{self._gcloud_error(result)}. The selected account needs "
                "serviceusage.services.use on that project."
            )

    def _menu_choices(self, include_shared_servers: bool) -> list[str | None]:
        if self.configurations is None:
            try:
                self.load_configurations()
            except (NotFound, Forbidden, RuntimeError) as exc:
                if not include_shared_servers or not _registry_needs_setup(exc):
                    raise
                ui.warning("The Firestore registry is not initialized. Choose Manage the application hub to set it up.")
                self.configurations = {}
        choices = list(self.configurations)
        if include_shared_servers:
            choices.append(None)
        return choices

    def display_menu(self, *, include_shared_servers=False):
        """Display a menu of environments for user selection."""
        choices = self._menu_choices(include_shared_servers)
        rows = [(index, name if name is not None else "Manage the application hub")
                for index, name in enumerate(choices, start=1)]
        ui.menu("Environments", rows)

    def select_environment(self, *, include_shared_servers=False):
        """Prompt the user to select an environment by number."""
        choices = self._menu_choices(include_shared_servers)
        if not choices:
            raise AgogeValidationError('No visible environments. Use --show-environment PROJECT_ID to restore one.')
        options = "1" if len(choices) == 1 else f"1-{len(choices)}"
        while True:
            try:
                choice = int(
                    ui.prompt(f"Select an environment ({options}):")
                ) - 1
                if 0 <= choice < len(choices):
                    return choices[choice]
                ui.error(f"Invalid choice. Pick {options}.")
            except ValueError:
                ui.error(f"Invalid input. Enter a number.")

    def read_env_file(self):
        """Read existing variables from the .env file."""
        if self.env_file is None:
            return {}  # shared-resource mode: nothing to read

        variables = {}
        if self.env_file.exists():
            with open(self.env_file, "r") as file:
                for line in file:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        key, sep, value = line.partition("=")
                        if sep:
                            variables[key.strip()] = value.strip()
        else:
            ui.warning(f"No existing .env file found. A new one will be created.")
        return variables

    def write_env_file(self, variables):
        """Write all variables to the .env file."""
        if self.env_file is None:
            return  # shared-resource mode: nothing to write

        with open(self.env_file, "w") as file:
            for key, value in variables.items():
                file.write(f"{key}={value}\n")

    def get_project_id(self, env_name) -> str:
        """Use when you just need the project_id and don't need to switch projects."""
        if self.configurations is None:
            self.load_configurations()
        env_config = self.configurations.get(env_name)
        return env_config["project_id"]


    def switch_environment(self, env_name) -> str:
        """Switch to the selected environment by configuring gcloud and updating .env."""
        env_config = (self.configurations or {}).get(env_name)
        if not env_config:
            ui.error(f"Configuration for environment '{env_name}' not found.")
            sys.exit(1)

        # Set both the gcloud target and the quota project used by ADC-backed
        # Python libraries. These are separate credential/configuration stores.
        project_id = env_config["project_id"]
        result = self._run_gcloud(
            ["config", "set", "project", project_id],
            timeout=30,
        )
        if result.returncode != 0:
            raise AgogeValidationError(
                f"Unable to select project {project_id}: {self._gcloud_error(result)}"
            )
        account = self.get_current_account()
        if account and self._validated_account and account.casefold() == self._validated_account.casefold():
            self.set_adc_quota_project(project_id)
        else:
            self.ensure_credentials(account=account, quota_project=project_id)
        ui.success(f"Successfully set gcloud project to: {project_id}")

        # Load .env file to set the impersonation account
        load_dotenv(self.env_file)
        ui.success(f"Successfully switched to environment: {env_name}")
        return project_id
