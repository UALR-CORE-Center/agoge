"""Offline tests for the opt-in GCP Guacamole TLS functional scenario."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

from google.api_core.exceptions import NotFound, PreconditionFailed
from google.cloud import resourcemanager_v3
import pytest

from tools.functional_tests import live_guacamole_tls as live_tls
from cloud_fn_utilities.periodic_maintenance import guacamole_certificate_issuer as issuer


PROJECT = 'test-dev-787001'


def project_metadata(project=PROJECT, *, state=resourcemanager_v3.Project.State.ACTIVE, labels=None):
    return resourcemanager_v3.Project(
        project_id=project, state=state, labels={'env': 'dev'} if labels is None else labels,
    )


def test_explicit_active_development_project_is_allowed():
    live_tls.validate_project(PROJECT, project_metadata())


@pytest.mark.parametrize('metadata', [
    project_metadata(project='different-dev-12345'),
    project_metadata(state=resourcemanager_v3.Project.State.DELETE_REQUESTED),
    project_metadata(state=resourcemanager_v3.Project.State.STATE_UNSPECIFIED),
    project_metadata(labels={}),
    project_metadata(labels={'env': 'production'}),
    project_metadata(labels={'env': 'test'}),
])
def test_project_guard_fails_closed(metadata):
    with pytest.raises(ValueError):
        live_tls.validate_project(PROJECT, metadata)


@pytest.mark.parametrize('name', ['agoge-ualr', 'agoge-prod-123456', 'agoge-prod'])
def test_known_or_production_named_project_is_rejected_even_if_mislabeled(name):
    with pytest.raises(ValueError):
        live_tls.validate_project(name, project_metadata(name))


class MemoryBucket:
    """Emulate only the Storage object operations used by AcmeState."""
    def __init__(self, name):
        self.name = name
        self.objects = {}
        self.generation = 0

    def blob(self, name, **_kwargs):
        bucket = self
        handle = Mock(name=name)

        def upload(data, *, if_generation_match, **_kwargs):
            existing = bucket.objects.get(name)
            if if_generation_match != (existing.generation if existing else 0):
                raise PreconditionFailed('object generation changed')
            bucket.generation += 1
            handle.generation = bucket.generation
            bucket.objects[name] = SimpleNamespace(
                generation=bucket.generation, updated=datetime.now(UTC), size=len(data), data=data,
            )

        def delete(*, if_generation_match=None, **_kwargs):
            existing = bucket.objects.get(name)
            if not existing:
                raise NotFound('missing object')
            if if_generation_match is not None and if_generation_match != existing.generation:
                raise PreconditionFailed('object generation changed')
            del bucket.objects[name]

        handle.upload_from_string.side_effect = upload
        handle.delete.side_effect = delete
        handle.exists.side_effect = lambda **_kwargs: name in bucket.objects
        return handle

    def get_blob(self, name, **_kwargs):
        record = self.objects.get(name)
        if record is None:
            return None
        handle = self.blob(name)
        handle.generation = record.generation
        handle.updated = record.updated
        handle.size = record.size
        handle.download_as_bytes.side_effect = lambda **_kwargs: record.data
        return handle

    def list_blobs(self, **_kwargs):
        return [self.get_blob(name) for name in self.objects]


class MemorySecret:
    """Emulate only the alias, version and optimistic-update operations of the issuer."""
    def __init__(self, name):
        self.name = name
        self.versions = {}
        self.aliases = {}
        self.etag = 'etag-0'

    def get_secret(self, *, request, **_kwargs):
        assert request['name'] == self.name
        return SimpleNamespace(name=self.name, version_aliases=dict(self.aliases), etag=self.etag)

    def add_secret_version(self, *, request, **_kwargs):
        assert request['parent'] == self.name
        version = len(self.versions) + 1
        self.versions[version] = request['payload']['data']
        return SimpleNamespace(name=f'{self.name}/versions/{version}')

    def access_secret_version(self, *, request, **_kwargs):
        prefix, version = request['name'].rsplit('/versions/', 1)
        assert prefix == self.name
        if version == 'latest':
            version = max(self.versions, default=0)
        elif version.isdigit():
            version = int(version)
        else:
            version = self.aliases.get(version, 0)
        if version not in self.versions:
            raise NotFound('missing version')
        return SimpleNamespace(name=f'{self.name}/versions/{version}',
                               payload=SimpleNamespace(data=self.versions[version]))

    def update_secret(self, *, request, **_kwargs):
        secret = request['secret']
        assert secret['name'] == self.name
        if secret['etag'] != self.etag:
            raise PreconditionFailed('secret etag changed')
        assert request['update_mask']['paths'] == ['version_aliases']
        self.aliases = dict(secret['version_aliases'])
        self.etag = f'etag-{len(self.versions)}'

    def list_secret_versions(self, *, request, **_kwargs):
        assert request['parent'] == self.name
        return [SimpleNamespace(name=f'{self.name}/versions/{version}') for version in self.versions]


def test_live_scenario_exercises_issuer_rotation_and_persistence_without_credentials(monkeypatch):
    config = issuer.IssuerConfig(PROJECT, 'functional-test.example', PROJECT, 'temporary-bucket',
                                 'agoge-tls-test-abc-staging', 'functional@example.test', True)
    bucket = MemoryBucket(config.bucket)
    secret = MemorySecret(config.secret_path)
    # Refuse accidental real Certbot/ACME invocation if the scenario stops substituting the fixture.
    original_certbot = Mock(side_effect=AssertionError('real certificate issuance is not permitted'))
    monkeypatch.setattr(issuer, '_certbot', original_certbot)

    live_tls.run_scenario(config, bucket, secret)

    original_certbot.assert_not_called()
    assert secret.aliases == {'active': 2, 'previous': 1}
    assert set(secret.versions) == {1, 2}
    first = issuer.CertificateBundle.from_payload(secret.versions[1])
    renewed = issuer.CertificateBundle.from_payload(secret.versions[2])
    now = datetime.now(UTC)
    assert renewed.certificate(config.domain, now).not_valid_after_utc > first.certificate(
        config.domain, now).not_valid_after_utc
    assert set(bucket.objects) == {config.state_prefix + '/lineage.tar.gz'}


@pytest.fixture
def cloud(monkeypatch):
    """Ensure orchestration tests cannot obtain ADC or create actual resources."""
    credentials = object()
    metadata_client = Mock()
    metadata_client.get_project.return_value = project_metadata()
    storage_client = Mock()
    bucket = storage_client.bucket.return_value
    bucket.get_blob.return_value = None
    secret_client = Mock()
    scenario = Mock()
    adc = Mock(return_value=(credentials, 'different-credential-project'))
    resource_factory = Mock(return_value=metadata_client)
    storage_factory = Mock(return_value=storage_client)
    secret_factory = Mock(return_value=secret_client)
    monkeypatch.setattr(live_tls.google.auth, 'default', adc)
    monkeypatch.setattr(live_tls.resourcemanager_v3, 'ProjectsClient', resource_factory)
    monkeypatch.setattr(live_tls.storage, 'Client', storage_factory)
    monkeypatch.setattr(live_tls.secretmanager, 'SecretManagerServiceClient', secret_factory)
    monkeypatch.setattr(live_tls, 'run_scenario', scenario)
    return SimpleNamespace(credentials=credentials, metadata=metadata_client, resource_factory=resource_factory,
                           storage=storage_client, storage_factory=storage_factory, bucket=bucket,
                           secret=secret_client, secret_factory=secret_factory, scenario=scenario, adc=adc)


def test_run_rejects_project_before_creating_any_resources(cloud):
    cloud.metadata.get_project.return_value = project_metadata(labels={'env': 'prod'})

    assert live_tls.run(PROJECT) == 2

    cloud.metadata.get_project.assert_called_once_with(name=f'projects/{PROJECT}', timeout=live_tls.RESOURCE_TIMEOUT)
    cloud.storage_factory.assert_not_called()
    cloud.secret_factory.assert_not_called()
    cloud.scenario.assert_not_called()


def test_run_rejects_project_number_before_even_authenticating(cloud):
    assert live_tls.run('123456789012') == 2
    cloud.adc.assert_not_called()
    cloud.resource_factory.assert_not_called()
    cloud.storage_factory.assert_not_called()
    cloud.secret_factory.assert_not_called()


def test_run_cleans_created_bucket_when_secret_creation_fails(cloud):
    cloud.secret.create_secret.side_effect = RuntimeError('creation failed')

    assert live_tls.run(PROJECT) == 1

    cloud.storage_factory.assert_called_once_with(project=PROJECT, credentials=cloud.credentials)
    cloud.bucket.create.assert_called_once()
    assert cloud.bucket.create.call_args.kwargs['project'] == PROJECT
    cloud.bucket.delete.assert_called_once_with(force=False, timeout=live_tls.RESOURCE_TIMEOUT)
    cloud.secret.delete_secret.assert_not_called()
    cloud.scenario.assert_not_called()


def test_run_never_deletes_a_bucket_it_did_not_create(cloud):
    cloud.bucket.create.side_effect = RuntimeError('creation failed or collided')

    assert live_tls.run(PROJECT) == 1

    cloud.bucket.get_blob.assert_not_called()
    cloud.bucket.delete.assert_not_called()
    cloud.secret.create_secret.assert_not_called()
    cloud.secret.delete_secret.assert_not_called()
    cloud.scenario.assert_not_called()


@pytest.mark.parametrize('scenario_fails,secret_cleanup_fails', [(False, False), (True, False), (False, True)])
def test_run_cleanup_is_exact_scoped_and_required_for_success(cloud, scenario_fails, secret_cleanup_fails):
    marker = Mock(generation=11)
    archive = Mock(generation=42)
    cloud.bucket.get_blob.side_effect = [marker, archive]
    if scenario_fails:
        cloud.scenario.side_effect = live_tls.LiveTestError('invalid certificate')
    if secret_cleanup_fails:
        cloud.secret.delete_secret.side_effect = RuntimeError('cleanup failed')

    assert live_tls.run(PROJECT, verbose=True) == int(scenario_fails or secret_cleanup_fails)

    config, bucket, client = cloud.scenario.call_args.args
    assert config.project == PROJECT and config.dns_project == PROJECT
    assert config.staging and config.secret.endswith('-staging')
    assert bucket is cloud.bucket and client is cloud.secret
    assert cloud.scenario.call_args.kwargs == {'verbose': True}
    assert cloud.bucket.iam_configuration.uniform_bucket_level_access_enabled is True
    assert cloud.bucket.iam_configuration.public_access_prevention == 'enforced'
    request = cloud.secret.create_secret.call_args.kwargs['request']
    assert request['parent'] == f'projects/{PROJECT}'
    assert request['secret_id'] == config.secret
    assert request['secret']['labels'] == cloud.bucket.labels
    cloud.secret.delete_secret.assert_called_once_with(
        request={'name': config.secret_path}, timeout=live_tls.RESOURCE_TIMEOUT,
    )
    assert [call.args[0] for call in cloud.bucket.get_blob.call_args_list] == [
        f'{config.state_prefix}/issuer.lock', f'{config.state_prefix}/lineage.tar.gz',
    ]
    marker.delete.assert_called_once_with(if_generation_match=11, timeout=live_tls.RESOURCE_TIMEOUT)
    archive.delete.assert_called_once_with(if_generation_match=42, timeout=live_tls.RESOURCE_TIMEOUT)
    cloud.bucket.delete.assert_called_once_with(force=False, timeout=live_tls.RESOURCE_TIMEOUT)


def test_alias_read_retries_until_propagated(monkeypatch):
    read = Mock(side_effect=[NotFound('not visible yet'), None, '2'])
    sleep = Mock()
    monkeypatch.setattr(live_tls.time, 'sleep', sleep)

    assert live_tls._wait_for_secret_read(read, 'not propagated') == '2'
    assert read.call_count == 3
    assert sleep.call_count == 2


def test_alias_read_fails_after_bounded_deadline(monkeypatch):
    monkeypatch.setattr(live_tls, 'SECRET_PROPAGATION_TIMEOUT', 0)
    with pytest.raises(live_tls.LiveTestError, match='not propagated'):
        live_tls._wait_for_secret_read(lambda: None, 'not propagated')
