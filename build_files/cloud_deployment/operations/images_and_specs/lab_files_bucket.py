"""Connect a site's API to the shared Lab files bucket and catalog database."""
from urllib.parse import urlsplit

from google.api_core.exceptions import AlreadyExists, Conflict, NotFound
from google.cloud import firestore, firestore_admin_v1, resourcemanager_v3, storage
from google.cloud.firestore_admin_v1.types.database import Database
from googleapiclient import discovery

from cloud_deployment.operations.app_install_updates.agoge_app import Commands
from common.constants.database import LAB_FILES_DATABASE_NAME, LAB_FILES_SETTINGS_COLLECTION, LAB_FILES_STORAGE_DOCUMENT
from common.utilities.gcp.cloud_env import CloudEnv


BUCKET_ROLES = ('roles/storage.bucketViewer', 'roles/storage.objectCreator', 'roles/storage.objectViewer')
TOKEN_CREATOR_ROLE = 'roles/iam.serviceAccountTokenCreator'
CATALOG_ROLE = 'roles/datastore.user'
LOCAL_FRONTEND_ORIGINS = ('http://localhost:3000', 'http://127.0.0.1:3000')


class LabFilesBucket:
    def __init__(self, project: str, storage_client: storage.Client | None = None, iam_client=None):
        self.project = project
        self._storage = storage_client
        self._iam = iam_client

    def run(self) -> bool:
        try:
            env = CloudEnv(project=self.project)
            if env.project != self.project:
                raise ValueError('The selected site must match its configured project.')
            parent = env.parent_project or self.project
            projects = resourcemanager_v3.ProjectsClient()
            parent_number = self._project_number(projects, parent)
            cors = self._cors(env.main_app_url)
            bucket = self._ensure_bucket(parent, parent_number, env.region, cors)
            database = self._ensure_database(parent, env.region)
            self._ensure_storage_settings(parent, parent_number)
            account = Commands.ServiceAccounts.AGOGE.format(project=self.project)
            self._grant_bucket_access(bucket, account)
            self._grant_self_token_creator(account)
            self._grant_catalog_access(projects, parent, database, account)
        except Exception as error:
            print(f'The shared lab files catalog was not configured: {error}')
            print('Check the setup credentials for both the shared project and the site, then rerun '
                  'Server Images & Build Specs → Configure Lab Files Bucket.')
            return False
        print(f'{self.project} can use the shared lab files at gs://{bucket.name}.')
        return True

    @staticmethod
    def _project_number(projects, project: str) -> str:
        info = projects.get_project(name=f'projects/{project}')
        number = info.name.removeprefix('projects/')
        if info.project_id != project or not number.isascii() or not number.isdecimal():
            raise ValueError(f'Could not verify the project number for {project}.')
        return number

    @staticmethod
    def _cors(main_app_url: str) -> dict:
        url = urlsplit(main_app_url)
        if url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password:
            raise ValueError('Configure the main application URL before provisioning Lab files.')
        origins = dict.fromkeys((f'{url.scheme}://{url.netloc}', *LOCAL_FRONTEND_ORIGINS))
        # The browser only sends resumable chunks and status probes. The API starts the session,
        # and the browser navigates to a signed link for downloads.
        return {
            'origin': list(origins),
            'method': ['PUT'],
            'responseHeader': ['Content-Type', 'Content-Range', 'Range'],
            'maxAgeSeconds': 300,
        }

    def _ensure_bucket(self, project: str, number: str, region: str, cors: dict) -> storage.Bucket:
        if self._storage is None:
            self._storage = storage.Client(project=project)
        name = f'{project}-shared-lab-files'
        try:
            bucket = self._storage.get_bucket(name)
        except NotFound:
            bucket = self._storage.bucket(name)
            bucket.iam_configuration.uniform_bucket_level_access_enabled = True
            bucket.iam_configuration.public_access_prevention = 'enforced'
            bucket.cors = [cors]
            try:
                return self._storage.create_bucket(bucket, location=region, project=project)
            except Conflict:
                bucket = self._storage.get_bucket(name)

        if str(bucket.project_number) != number:
            raise ValueError(f'gs://{name} must be owned by {project}.')
        configuration = bucket.iam_configuration
        if not configuration.uniform_bucket_level_access_enabled or configuration.public_access_prevention != 'enforced':
            raise ValueError(f'Enable uniform bucket-level access and enforce public access prevention on gs://{name}.')
        updated_cors = self._merge_cors(bucket.cors, cors)
        if bucket.cors != updated_cors:
            bucket.cors = updated_cors
            bucket.patch(if_metageneration_match=bucket.metageneration)
        return bucket

    @staticmethod
    def _merge_cors(existing: list[dict], rule: dict) -> list[dict]:
        # Preserve administrator-managed rules and origins added by earlier sites.
        signature = {key: value for key, value in rule.items() if key != 'origin'}
        for index, entry in enumerate(existing):
            if {key: value for key, value in entry.items() if key != 'origin'} == signature:
                origins = list(dict.fromkeys([*entry.get('origin', []), *rule['origin']]))
                return [*existing[:index], {**entry, 'origin': origins}, *existing[index + 1:]]
        return [rule, *existing]

    @staticmethod
    def _ensure_database(project: str, region: str) -> str:
        client = firestore_admin_v1.FirestoreAdminClient()
        resource = f'projects/{project}/databases/{LAB_FILES_DATABASE_NAME}'
        native = Database.DatabaseType.FIRESTORE_NATIVE
        try:
            database = client.get_database(name=resource)
        except NotFound:
            try:
                operation = client.create_database(
                    parent=f'projects/{project}',
                    database_id=LAB_FILES_DATABASE_NAME,
                    database=Database(location_id=region, type_=native),
                )
                database = operation.result(timeout=300)
            except AlreadyExists:
                database = client.get_database(name=resource)
        if database.type_ != native:
            raise ValueError(f'{resource} must be a Firestore Native mode database.')
        return resource

    @staticmethod
    def _ensure_storage_settings(project: str, number: str) -> None:
        client = firestore.Client(project=project, database=LAB_FILES_DATABASE_NAME)
        reference = client.collection(LAB_FILES_SETTINGS_COLLECTION).document(LAB_FILES_STORAGE_DOCUMENT)
        settings = reference.get().to_dict()
        if settings is None:
            try:
                reference.create({'project_number': number})
                return
            except AlreadyExists:
                settings = reference.get().to_dict()
        if str((settings or {}).get('project_number')) != number:
            raise ValueError(f'The stored lab files bucket owner does not match {project}.')

    @staticmethod
    def _grant_catalog_access(projects, project: str, database: str, account: str) -> None:
        resource = f'projects/{project}'
        member = f'serviceAccount:{account}'
        expression = f'resource.name == "{database}"'
        policy = projects.get_iam_policy(request={
            'resource': resource, 'options': {'requested_policy_version': 3},
        })
        binding = next((item for item in policy.bindings
                        if item.role == CATALOG_ROLE and item.condition.expression == expression), None)
        if binding is None:
            binding = policy.bindings.add(role=CATALOG_ROLE)
            binding.condition.title = 'Agoge Lab Files database'
            binding.condition.expression = expression
        elif member in binding.members:
            return
        binding.members.append(member)
        policy.version = 3
        projects.set_iam_policy(request={'resource': resource, 'policy': policy})

    @staticmethod
    def _grant_bucket_access(bucket: storage.Bucket, account: str) -> None:
        policy = bucket.get_iam_policy(requested_policy_version=3)
        member = f'serviceAccount:{account}'
        modified = False
        for role in BUCKET_ROLES:
            binding = next((entry for entry in policy.bindings
                            if entry['role'] == role and not entry.get('condition')), None)
            if binding is None:
                binding = {'role': role, 'members': set()}
                policy.bindings.append(binding)
            if member not in binding['members']:
                binding['members'].add(member)
                modified = True
        if modified:
            bucket.set_iam_policy(policy)

    def _grant_self_token_creator(self, account: str) -> None:
        # The API's Cloud Run credentials sign downloads through IAM signBlob on the same service account.
        if self._iam is None:
            self._iam = discovery.build('iam', 'v1', cache_discovery=False)
        resource = f'projects/{self.project}/serviceAccounts/{account}'
        accounts = self._iam.projects().serviceAccounts()
        policy = accounts.getIamPolicy(resource=resource, options_requestedPolicyVersion=3).execute()
        member = f'serviceAccount:{account}'
        bindings = policy.setdefault('bindings', [])
        binding = next((entry for entry in bindings
                        if entry['role'] == TOKEN_CREATOR_ROLE and not entry.get('condition')), None)
        if binding is None:
            bindings.append({'role': TOKEN_CREATOR_ROLE, 'members': [member]})
        elif member in binding['members']:
            return
        else:
            binding['members'].append(member)
        accounts.setIamPolicy(resource=resource, body={'policy': policy}).execute()
