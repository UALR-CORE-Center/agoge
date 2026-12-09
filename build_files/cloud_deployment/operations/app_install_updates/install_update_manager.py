import time
from datetime import datetime, timezone

from common.constants.database import DatabaseTypes, DATABASE_NAME, DbCollections
from common.document_database import DocumentDatabaseFactory
from cloud_deployment.operations.app_install_updates.base_build import BaseBuild
from cloud_deployment.operations.app_install_updates.agoge_app import AgogeApp, Commands
from cloud_deployment.operations.app_install_updates.shared_load_balancer import SharedLoadBalancer
from cloud_deployment.operations.env_and_quotas.project_menu import configured_shared_project
from cloud_deployment.operations.guacamole_image_management.guacamole_image_manager import GuacamoleImageManager
from cloud_deployment.operations.lab_management.shared_lab_manager import SharedLabManager
from cloud_deployment.operations.images_and_specs.public_image_catalog import PublicImageCatalog
from cloud_deployment.utilities import console as ui
from .release_version import deployment_release, git_commit
from .site_releases import publish_deployment


class InstallUpdateManager:
    def __init__(self, project_id: str):
        self.project_id = project_id
        self._deployment_release = None

    def _deploy_applications(self) -> bool:
        app = AgogeApp(project=self.project_id)
        targets = app.select_main_app_targets()
        # Capture the identity of the checkout before staging the build. The
        # operator may switch branches while waiting for Cloud Run to finish.
        complete = set(targets) == {Commands.AppType.API, Commands.AppType.REACT}
        self._deployment_release = self._resolve_release() if complete else None
        return app.deploy_main_app(targets=targets, with_cloud_function=True)

    def _record_release(self, action: str) -> str:
        if not self._deployment_release:
            ui.warning('Only selected components were deployed. The last full site release is unchanged.')
            return 'Partial deployment'
        self._create_update_record(action=action)
        return self._deployment_release.version

    def run_full_install(self) -> None:
        """
        Executes a full Cyber Arena installation, including building the base environment,
        deploying the main app, and deploying cloud functions.
        """
        started = time.monotonic()
        ui.section("1/5  Project bootstrap")
        BaseBuild(project=self.project_id).run()
        ui.section("2/5  Applications")
        if not self._deploy_applications():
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

        version = self._record_release("initial install")
        ui.banner("Setup complete", "Your new Agoge project is ready with shared app/API routing.", {
            "Project": self.project_id, "Version": version,
            "Elapsed": ui.duration(time.monotonic() - started),
        })

    def run_update(self) -> None:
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
        if not self._deploy_applications():
            return self._stopped("Application deployment")
        ui.section("3/3  Shared routing")
        if not SharedLoadBalancer(project=self.project_id).run():
            return self._stopped("Shared routing")
        version = self._record_release("update")
        ui.banner("Update complete", None, {
            "Project": self.project_id, "Version": version,
            "Elapsed": ui.duration(time.monotonic() - started),
        })

    @staticmethod
    def _stopped(step: str) -> None:
        ui.error(f"{step} did not finish; later steps were skipped and no update was recorded.")

    def _create_update_record(self, action: str) -> None:
        """
        Persist an update event and bump the project's version in both the
        child project and the shared-resource project.
        """
        release = self._deployment_release or self._resolve_release()
        update_doc_id = str(int(time.time()))
        update_time = datetime.now(tz=timezone.utc).isoformat()
        update_info = {
            'version': release.version,
            'release_source': release.source,
            'action': action,
            'update_time': update_time,
            'git_commit': release.commit,
        }

        # 1️  store the event in the child project's UPDATES collection
        db = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            project_id=self.project_id,
        )
        db.update(
            collection_name=DbCollections.UPDATES,
            doc_id=update_doc_id,
            data=update_info
        )

        # 2️ patch ProjectInfo in both places (shared & child)
        project_info_patch = {
            "deployed_version": release.version,
            "release_source": release.source,
            "deployed_at": update_time,
            "last_modified": update_time,
            "git_commit": release.commit,
        }

        db_shared_resource_project = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            project_id=configured_shared_project(),
        )

        project_info = db_shared_resource_project.get(collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id)
        # Shared registry updates are merged. A concurrent menu rename or
        # contact edit must survive the deployment.
        if not project_info:
            ui.warning(f'No shared project registration found for {self.project_id}. '
                       'Only the local deployment record was saved.')
            db.update(collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id, data=project_info_patch)
            return
        project_info = {**project_info, **project_info_patch}
        db.update(collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id, data=project_info)
        db_shared_resource_project.update(
            collection_name=DbCollections.PROJECT_INFO, doc_id=self.project_id, data=project_info_patch,
        )
        publish_deployment(configured_shared_project(), self.project_id, project_info)

    _get_git_commit = staticmethod(git_commit)

    def _resolve_release(self):
        return deployment_release(self._get_git_commit())
