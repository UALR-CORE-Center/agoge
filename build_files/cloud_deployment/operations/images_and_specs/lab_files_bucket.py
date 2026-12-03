"""Provision the private Cloud Storage bucket used by a site's Lab files catalog."""
from urllib.parse import urlsplit

from google.api_core.exceptions import Conflict, NotFound
from google.cloud import storage
from googleapiclient import discovery

from cloud_deployment.operations.app_install_updates.agoge_app import Commands
from common.utilities.gcp.cloud_env import CloudEnv


BUCKET_ROLES = ('roles/storage.bucketViewer', 'roles/storage.objectCreator', 'roles/storage.objectViewer')
TOKEN_CREATOR_ROLE = 'roles/iam.serviceAccountTokenCreator'
LOCAL_FRONTEND_ORIGINS = ('http://localhost:3000', 'http://127.0.0.1:3000')


class LabFilesBucket:
    def __init__(self, project: str, storage_client: storage.Client | None = None, iam_client=None):
        self.project = project
        self._storage = storage_client
        self._iam = iam_client

    def run(self) -> bool:
        try:
            env = CloudEnv(project=self.project)
            if env.project != self.project or not env.project_number:
                raise ValueError('The selected site must match its configured project and project number.')
            cors = self._cors(env.main_app_url)
            bucket = self._ensure_bucket(env, cors)
            account = Commands.ServiceAccounts.AGOGE.format(project=self.project)
            self._grant_bucket_access(bucket, account)
            self._grant_self_token_creator(account)
        except Exception as error:
            print(f'The lab files bucket was not configured: {error}')
            print('Check the configuration and setup credentials, then rerun '
                  'Server Images & Build Specs → Configure Lab Files Bucket.')
            return False
        print(f'Lab files storage is ready at gs://{bucket.name} for {cors[0]["origin"][0]}.')
        return True

    @staticmethod
    def _cors(main_app_url: str) -> list[dict]:
        url = urlsplit(main_app_url)
        if url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password:
            raise ValueError('Configure the main application URL before provisioning Lab files.')
        origins = dict.fromkeys((f'{url.scheme}://{url.netloc}', *LOCAL_FRONTEND_ORIGINS))
        # The browser only sends resumable chunks and status probes. The API starts the session,
        # and the browser navigates to a signed link for downloads.
        return [{
            'origin': list(origins),
            'method': ['PUT'],
            'responseHeader': ['Content-Type', 'Content-Range', 'Range'],
            'maxAgeSeconds': 300,
        }]

    def _ensure_bucket(self, env: CloudEnv, cors: list[dict]) -> storage.Bucket:
        if self._storage is None:
            self._storage = storage.Client(project=self.project)
        name = f'{self.project}-lab-files'
        try:
            bucket = self._storage.get_bucket(name)
        except NotFound:
            bucket = self._storage.bucket(name)
            bucket.iam_configuration.uniform_bucket_level_access_enabled = True
            bucket.iam_configuration.public_access_prevention = 'enforced'
            bucket.cors = cors
            try:
                return self._storage.create_bucket(bucket, location=env.region)
            except Conflict:
                bucket = self._storage.get_bucket(name)

        if str(bucket.project_number) != str(env.project_number):
            raise ValueError(f'gs://{name} must be owned by {self.project}.')
        configuration = bucket.iam_configuration
        if not configuration.uniform_bucket_level_access_enabled or configuration.public_access_prevention != 'enforced':
            raise ValueError(f'Enable uniform bucket-level access and enforce public access prevention on gs://{name}.')
        if bucket.cors != cors:
            bucket.cors = cors
            bucket.patch(if_metageneration_match=bucket.metageneration)
        return bucket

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
