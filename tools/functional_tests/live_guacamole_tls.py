"""Exercise Guacamole renewal locally using isolated real GCP storage and secrets.

This is an opt-in integration test, not an installer. The certificate authority
and DNS challenge are replaced by a local test certificate fixture. Never use
existing certificate secrets, DNS records, storage buckets, or VM credentials.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from uuid import uuid4

import google.auth
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from google.api_core.exceptions import FailedPrecondition, NotFound
from google.cloud import resourcemanager_v3, secretmanager, storage

from cloud_fn_utilities.periodic_maintenance import guacamole_certificate_issuer as issuer

RESOURCE_TIMEOUT = 60
SECRET_PROPAGATION_TIMEOUT = 120
PROJECT_ID = re.compile(r'[a-z][a-z0-9-]{4,28}[a-z0-9]')
TEST_DOMAIN = 'guacamole-functional.example.test'


class LiveTestError(RuntimeError):
    """Test failure with a sanitized message."""


def validate_project(project, metadata):
    """Fail closed before creating anything in a non-development project."""
    if not PROJECT_ID.fullmatch(project):
        raise ValueError('Use an explicit Google Cloud project ID, not a name or number.')
    if (project == 'agoge-ualr' or re.search(r'(^|-)prod(?:uction)?(-|$)', project)
            or metadata.project_id != project):
        raise ValueError('The selected project is not the requested development project.')
    if (metadata.state != resourcemanager_v3.Project.State.ACTIVE
            or metadata.labels.get('env') != 'dev'):
        raise ValueError('Live tests require an ACTIVE project with Resource Manager label env=dev.')


def _check(condition, message):
    if not condition:
        raise LiveTestError(message)


def _generate_bundle(domain, days):
    """Generate a test-only leaf and CA, with no ACME/DNS activity."""
    now = datetime.now(UTC)
    ca_key, key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Agoge functional test CA')])
    ca = (x509.CertificateBuilder()
          .subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=365))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .sign(ca_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domain)]))
            .issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName(domain), x509.DNSName('*.' + domain),
            ]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    chain = leaf.public_bytes(serialization.Encoding.PEM) + ca.public_bytes(serialization.Encoding.PEM)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return issuer.CertificateBundle(chain.decode('ascii'), private.decode('ascii'))


def _read_version(client, config, alias):
    version = client.access_secret_version(
        request={'name': f'{config.secret_path}/versions/{alias}'}, timeout=issuer.API_TIMEOUT,
    )
    return version.name.rsplit('/', 1)[-1], bytes(version.payload.data)


def _wait_for_secret_read(read, message):
    # Unlike reads by numeric version, Secret Manager alias/metadata reads are
    # eventually consistent. Do not falsely report a failed rotation while
    # the alias is propagating; stop after a bounded wait.
    deadline = time.monotonic() + SECRET_PROPAGATION_TIMEOUT
    while True:
        try:
            if (value := read()) is not None:
                return value
        except (NotFound, FailedPrecondition):
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LiveTestError(message)
        time.sleep(min(2, remaining))


def run_scenario(config, bucket, client, verbose=False):
    """Run the real renewal state machine with GCP-backed clients."""
    old = _generate_bundle(config.domain, 21)
    renewed = _generate_bundle(config.domain, 90)
    state = issuer.AcmeState(bucket, config.state_prefix)
    publisher = issuer.CertificatePublisher(client, config)
    _wait_for_secret_read(
        lambda: client.get_secret(request={'name': config.secret_path}, timeout=issuer.API_TIMEOUT),
        'Temporary secret did not become readable within the propagation deadline.',
    )

    with TemporaryDirectory(prefix='agoge-live-tls-') as temporary:
        root = Path(temporary) / 'acme'

        def renew(bundle, expected_previous):
            def local_certbot(actual_config, actual_root):
                _check(actual_config == config and actual_root == root, 'Unexpected issuer configuration.')
                restored = issuer._read_local_bundle(root / 'config', config.domain)
                _check(restored == expected_previous, 'Persisted lineage did not restore correctly.')
                state.check_lease()
                directory = root / 'config' / 'live' / config.domain
                directory.mkdir(parents=True, exist_ok=True)
                for name, content in (('fullchain.pem', bundle.fullchain), ('privkey.pem', bundle.privkey)):
                    path = directory / name
                    path.write_text(content, encoding='ascii')
                    path.chmod(0o600)

            # The production renewal state machine, state persistence, lease and
            # version publisher remain unchanged. Only issuance is substituted.
            with patch.object(issuer, 'ACME_ROOT', root), patch.object(issuer, '_certbot', local_certbot):
                issuer._renew(config, state, publisher)

        def snapshot(expected):
            expected_cert = expected.certificate(config.domain, datetime.now(UTC))

            def read_active():
                secret, certificate = publisher.inspect()
                version, payload = _read_version(client, config, 'active')
                if (certificate == expected_cert and payload == expected.payload()
                        and str(secret.version_aliases.get('active')) == version):
                    return version
                return None

            version = _wait_for_secret_read(
                read_active, 'Active alias did not resolve to the expected certificate within the propagation deadline.',
            )
            _check(bucket.get_blob(state.lock_name, timeout=issuer.API_TIMEOUT) is None,
                   'The renewal lease was not released.')
            archive = bucket.get_blob(state.state_name, timeout=issuer.API_TIMEOUT)
            _check(archive is not None and archive.generation is not None, 'The renewal lineage was not saved.')
            if verbose:
                print(f'  active version {version}; archive generation {archive.generation}', flush=True)
            return version, archive.generation

        renew(old, None)
        first_version, first_generation = snapshot(old)
        print('PASS: Initial certificate publication and persisted lineage.', flush=True)

        renew(renewed, old)
        second_version, second_generation = snapshot(renewed)
        _check(second_version != first_version and second_generation != first_generation,
               'Rotation did not advance the secret version and storage generation.')

        def read_previous():
            version, payload = _read_version(client, config, 'previous')
            return version if (version, payload) == (first_version, old.payload()) else None

        _wait_for_secret_read(
            read_previous, 'Previous alias did not retain the original certificate within the propagation deadline.',
        )
        print('PASS: Certificate rotation, restored lineage and previous alias.', flush=True)

        renew(renewed, renewed)
        _check(snapshot(renewed) == (second_version, second_generation), 'Unchanged renewal was not idempotent.')
        print('PASS: Unchanged renewal does not create a new certificate version or lineage.', flush=True)

        # A mismatched key must not update either live cloud artifact.
        invalid = issuer.CertificateBundle(renewed.fullchain, old.privkey)
        try:
            renew(invalid, renewed)
        except issuer.IssuerError as error:
            _check(str(error) == 'Guacamole certificate has an invalid chain, lifetime, name, or key',
                   'Invalid-renewal check did not reach certificate validation.')
        else:
            raise LiveTestError('Renewal accepted a mismatched certificate and key.')
        _check(snapshot(renewed) == (second_version, second_generation),
               'Invalid renewal changed the active certificate or persisted lineage.')
        print('PASS: Invalid renewal leaves the active certificate and persisted lineage intact.', flush=True)


def _cleanup(config, bucket, client, created_bucket, created_secret):
    """Delete only this run's successfully created resources; never force-delete."""
    failed = False
    if created_secret:
        try:
            client.delete_secret(request={'name': config.secret_path}, timeout=RESOURCE_TIMEOUT)
        except NotFound:
            pass
        except Exception as error:
            print(f'Cleanup failed for test secret {config.secret_path} ({type(error).__name__}).',
                  file=sys.stderr)
            failed = True
    if created_bucket:
        state = issuer.AcmeState(bucket, config.state_prefix)
        try:
            for name in (state.lock_name, state.state_name):
                try:
                    blob = bucket.get_blob(name, timeout=RESOURCE_TIMEOUT)
                    if blob is not None:
                        blob.delete(if_generation_match=blob.generation, timeout=RESOURCE_TIMEOUT)
                except NotFound:
                    pass
            bucket.delete(force=False, timeout=RESOURCE_TIMEOUT)
        except NotFound:
            pass
        except Exception as error:
            print(f'Cleanup failed for test bucket gs://{config.bucket} ({type(error).__name__}).',
                  file=sys.stderr)
            failed = True
    return not failed


def verify_development_project(project):
    if not PROJECT_ID.fullmatch(project):
        raise ValueError('Use an explicit Google Cloud project ID, not a name or number.')
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    metadata = resourcemanager_v3.ProjectsClient(credentials=credentials).get_project(
        name=f'projects/{project}', timeout=RESOURCE_TIMEOUT,
    )
    validate_project(project, metadata)
    return credentials


def run(project, verbose=False):
    """Run against the selected development project using current ADC."""
    try:
        credentials = verify_development_project(project)
    except ValueError as error:
        print(f'Live Guacamole TLS test refused: {error}', file=sys.stderr)
        return 2
    except Exception as error:
        print(f'Could not verify ADC or development project {project} ({type(error).__name__}).',
              file=sys.stderr)
        return 1

    run_id = uuid4().hex[:20]
    config = issuer.IssuerConfig(
        project=project, domain=TEST_DOMAIN, dns_project=project,
        bucket=f'agoge-ft-{project}-{run_id}',
        secret=f'agoge-ft-guac-tls-{run_id}-staging',
        email='functional@example.test', staging=True,
    )
    print(f'Live Guacamole TLS functional test: {project}', flush=True)
    print('Real Cloud Storage + Secret Manager; synthetic certificates only.', flush=True)
    print(f'Temporary resources: gs://{config.bucket}, {config.secret_path}', flush=True)

    bucket = client = None
    created_bucket = created_secret = False
    status = 1
    phase = 'initializing cloud clients'
    try:
        storage_client = storage.Client(project=project, credentials=credentials)
        client = secretmanager.SecretManagerServiceClient(credentials=credentials)
        bucket = storage_client.bucket(config.bucket)
        bucket.iam_configuration.uniform_bucket_level_access_enabled = True
        bucket.iam_configuration.public_access_prevention = 'enforced'
        bucket.labels = {'agoge-functional-test': run_id}
        phase = 'creating the temporary private bucket'
        bucket.create(location='us-central1', project=project, timeout=RESOURCE_TIMEOUT)
        created_bucket = True
        phase = 'creating the temporary secret'
        client.create_secret(request={
            'parent': f'projects/{project}', 'secret_id': config.secret,
            'secret': {'replication': {'automatic': {}}, 'labels': {'agoge-functional-test': run_id}},
        }, retry=None, timeout=RESOURCE_TIMEOUT)
        created_secret = True
        phase = 'testing renewal'
        run_scenario(config, bucket, client, verbose=verbose)
        status = 0
    except LiveTestError as error:
        print(f'Live test failed: {error}', file=sys.stderr)
    except Exception as error:
        print(f'Live test failed while {phase} ({type(error).__name__}).', file=sys.stderr)
        print('Check ADC permissions and enabled APIs. If creation timed out, verify the printed temporary names.',
              file=sys.stderr)
    finally:
        if not _cleanup(config, bucket, client, created_bucket, created_secret):
            status = 1

    if status == 0:
        print('Live Guacamole TLS integration passed; temporary resources deleted.', flush=True)
    return status
