import time
from datetime import datetime, timezone
from uuid import uuid4

from common.constants.database import DatabaseTypes, DATABASE_NAME, DbCollections
from common.exceptions import AgogeValidationError
from common.document_database import DocumentDatabaseFactory
from cloud_deployment.operations.app_install_updates.base_build import BaseBuild
from cloud_deployment.operations.app_install_updates.agoge_app import AgogeApp, Commands
from cloud_deployment.operations.app_install_updates.deployment_version import DeploymentVersion
from cloud_deployment.operations.app_install_updates.release_version import commit_metadata
from cloud_deployment.operations.app_install_updates.shared_load_balancer import SharedLoadBalancer
from cloud_deployment.operations.env_and_quotas.project_menu import configured_shared_project
from cloud_deployment.operations.guacamole_image_management.guacamole_image_manager import GuacamoleImageManager
from cloud_deployment.operations.lab_management.shared_lab_manager import SharedLabManager
from cloud_deployment.operations.images_and_specs.public_image_catalog import PublicImageCatalog
from cloud_deployment.utilities import console as ui
from .site_releases import publish_deployment

APP_TARGETS = (Commands.AppType.API, Commands.AppType.REACT)
ALL_COMPONENTS = (*APP_TARGETS, "function")

class InstallUpdateManager:
    def __init__(self, project_id: str, version: DeploymentVersion | None = None):
        self.project_id = project_id
        self.version = version

    def _deploy_applications(self, *, noninteractive: bool = False) -> tuple[bool, tuple[str, ...]]:
        app = AgogeApp(project=self.project_id)
        targets = APP_TARGETS if noninteractive else app.select_main_app_targets()
        self.version = self.version or DeploymentVersion.from_checkout(detect_tag=not noninteractive)
        options = {"noninteractive": True} if noninteractive else {}
        deployed = app.deploy_main_app(targets=targets, with_cloud_function=True, **options)
        return deployed, (*targets, "function")

    def _record_release(self, action: str, components: tuple[str, ...]) -> str:
        if set(components) == set(ALL_COMPONENTS):
            self._create_update_record(action=action)
            return self.version.version
        self._create_update_record(action=action, components=components)
        ui.info("Recorded the selected components. The last full site release is unchanged.")
        return "Partial deployment"

    def run_full_install(self) -> bool:
        """
        Executes a full Cyber Arena installation, including building the base environment,
        deploying the main app, and deploying cloud functions.
        """
        started = time.monotonic()
        ui.section("1/5  Project bootstrap")
        BaseBuild(project=self.project_id).run()
        ui.section("2/5  Applications")
        deployed, components = self._deploy_applications()
        if not deployed:
            return self._stopped("Application deployment")
        ui.section("3/5  Shared routing")
        if not SharedLoadBalancer(project=self.project_id).run():
            return self._stopped("Shared routing")
        ui.section("4/5  Images")
        if not PublicImageCatalog(project=self.project_id).run():
            return self._stopped("Public image catalog")
        GuacamoleImageManager(
            project=self.project_id
        ).create_guac_project_image()
        ui.section("5/5  Shared labs")
        SharedLabManager().run()

        version = self._record_release("initial install", components)
        ui.banner("Setup complete", "Your new Agoge project is ready with shared app/API routing.", {
            "Project": self.project_id, "Version": version,
            "Elapsed": ui.duration(time.monotonic() - started),
        })

        return True

    def run_update(self, *, noninteractive: bool = False) -> bool:
        """
        Updates the main application and cloud functions.
        """
        # Existing projects did not run the WireGuard DNS bootstrap that was
        # added to full installs. Perform the same idempotent migration before
        # deploying code that depends on it.
        started = time.monotonic()
        ui.section("1/3  Preflight")
        with ui.status("Checking WireGuard DNS prerequisites"):
            BaseBuild(project=self.project_id, suppress=True).ensure_wireguard_prerequisites()
        ui.success("WireGuard DNS prerequisites are in place")
        ui.section("2/3  Applications")
        deployed, components = self._deploy_applications(noninteractive=noninteractive)
        if not deployed:
            return self._stopped("Application deployment")
        ui.section("3/3  Shared routing")
        options = {"noninteractive": True} if noninteractive else {}
        if not SharedLoadBalancer(project=self.project_id, **options).run():
            return self._stopped("Shared routing")
        version = self._record_release("update", components)
        ui.banner("Update complete", None, {
            "Project": self.project_id, "Version": version,
            "Elapsed": ui.duration(time.monotonic() - started),
        })
        return True

    @staticmethod
    def _stopped(step: str) -> bool:
        ui.error(f"{step} did not finish; later steps were skipped and no update was recorded.")
        return False

    def _create_update_record(self, action: str, *, components=ALL_COMPONENTS) -> None:
        """
        Persist an update event and bump the project's version in both the
        child project and the shared-resource project.
        """
        source = self.version or DeploymentVersion.from_checkout(detect_tag=True)
        update_doc_id = uuid4().hex
        update_time = datetime.now(tz=timezone.utc).isoformat()
        git_metadata = commit_metadata(source.git_commit)
        update_info = {
            'version': source.version,
            'action': action,
            'update_time': update_time,
            'git_commit': source.git_commit,
            'release_tag': source.release_tag,
            'release_source': 'tag' if source.release_tag else 'commit',
            'components': list(components),
            **git_metadata,
        }

        db = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            project_id=self.project_id,
        )
        hub = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            project_id=configured_shared_project(),
        )
        project_info = hub.get(collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id)
        if not project_info or project_info.get("project_name") != self.project_id:
            raise AgogeValidationError(f"{self.project_id} has no matching record in the application hub.")
        db.update(collection_name=DbCollections.UPDATES, doc_id=update_doc_id, data=update_info)

        component_version = {key: update_info[key] for key in ("version", "git_commit", "release_tag", "update_time")}
        component_version.update(git_metadata)
        project_info_patch = {
            "last_modified": update_time,
            "component_versions": {name: component_version for name in components},
        }
        complete = set(components) == set(ALL_COMPONENTS)
        if complete:
            project_info_patch.update(
                deployed_version=source.version, git_commit=source.git_commit, release_tag=source.release_tag,
                deployed_at=update_time, release_source=update_info["release_source"],
                git_committed_at=git_metadata.get("git_committed_at"),
                git_merge_commit=git_metadata.get("git_merge_commit"),
            )
        child = db.get(collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id)
        if not child:
            # Older tenants may have only the shared registry record.
            project_info_patch_for_child = {**project_info, **project_info_patch}
        else:
            project_info_patch_for_child = project_info_patch
        db.update(collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id, data=project_info_patch_for_child)
        hub.update(collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id, data=project_info_patch)
        if complete:
            publish_deployment(configured_shared_project(), self.project_id, {**project_info, **project_info_patch})
