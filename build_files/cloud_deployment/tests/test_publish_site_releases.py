from unittest.mock import Mock, call

import pytest
from google.api_core.exceptions import NotFound, PermissionDenied

from cloud_deployment.operations.app_install_updates import site_releases as releases

HUB = 'example-hub'
SITE = 'school-one'
SHA = 'd'*40


def info(**updates):
    return dict({'project_name': SITE, 'tenant_name': 'School 1', 'deployed_version': 'Spring 2027',
                 'release_source': 'source', 'git_commit': SHA, 'deployed_at': '2026-12-09T00:00:00+00:00',
                 'contacts': ['private'], 'impersonation_account': 'private', 'setup_menu_name': 'private'}, **updates)


def test_publishes_only_site_fields(monkeypatch):
    client = Mock()
    monkeypatch.setattr(releases.firestore, 'Client', client)
    releases.publish_deployment(HUB, SITE, info())
    client.assert_called_once_with(project=HUB, database='agoge-shared-management')
    collection = client.return_value.collection
    collection.assert_called_once_with('site-releases')
    collection.return_value.document.assert_called_once_with(SITE)
    expected = {'tenant_name': 'School 1', 'project_name': SITE, 'hidden': False,
                'deployed_version': 'Spring 2027', 'git_commit': SHA, 'release_source': 'source',
                'deployed_at': '2026-12-09T00:00:00+00:00'}
    collection.return_value.document.return_value.set.assert_called_once_with(expected, retry=None, timeout=10)


@pytest.mark.parametrize('error', [NotFound('missing'), PermissionDenied('denied')])
def test_optional_dashboard_cannot_break_tenant_install(monkeypatch, error):
    reports = Mock()
    reports.document.return_value.set.side_effect = error
    monkeypatch.setattr(releases, '_reports', lambda _: reports)
    releases.publish_deployment(HUB, SITE, info())
    assert reports.document.return_value.set.called


@pytest.mark.parametrize('version', [None, '', 'v2025.07', SHA])
def test_stale_version_never_assumes_current_checkout_version(monkeypatch, version):
    monkeypatch.setattr(releases, 'exact_version_tag', lambda _: None)
    report = releases._summary(HUB, SITE, info(deployed_version=version, release_source=None))
    assert report['deployed_version'] is None and report['release_source'] == 'unknown'
    assert report['git_commit'] == SHA


def test_legacy_exact_tag_and_hidden_record(monkeypatch):
    tag = Mock(return_value='v2026.09')
    monkeypatch.setattr(releases, 'exact_version_tag', tag)
    report = releases._summary(HUB, SITE, info(deployed_version='v2025.07', setup_menu_hidden=True))
    tag.assert_called_once_with(SHA)
    assert report['hidden'] and report['deployed_version'] == 'v2026.09'
    assert report['release_source'] == 'tag'


def test_backfills_revision_date_without_using_deployment_time(monkeypatch):
    metadata = {'git_committed_at': '2026-12-07T00:00:00+00:00', 'git_merge_commit': True}
    lookup = Mock(return_value=metadata)
    monkeypatch.setattr(releases, 'commit_metadata', lookup)
    report = releases._summary(HUB, SITE, info(deployed_version=None))
    assert {key: report[key] for key in metadata} == metadata
    assert report['deployed_at'] == '2026-12-09T00:00:00+00:00'
    lookup.assert_called_once_with(SHA)


@pytest.mark.parametrize('suffix', ['', '-dirty'])
def test_commit_version_is_preserved_when_it_matches_the_recorded_commit(suffix):
    version = SHA[:12] + suffix
    report = releases._summary(HUB, SITE, info(deployed_version=version))
    assert report['deployed_version'] == version
    assert report['release_source'] == 'commit'


def test_seed_and_retire_only_in_the_management_database(monkeypatch):
    client = Mock()
    monkeypatch.setattr(releases.firestore, 'Client', client)
    registry, reports = Mock(), Mock()
    client.side_effect = [registry, reports]
    old = Mock(id='retired')
    reports.collection.return_value.select.return_value.stream.return_value = [old, Mock(id=SITE)]
    docs = [Mock(id=tenant, to_dict=Mock(return_value=info(project_name=project)))
            for tenant, project in [(HUB, HUB), ('mismatch', SITE), (SITE, SITE)]]
    registry.collection.return_value.stream.return_value = docs
    releases.sync_releases(HUB)
    assert client.call_args_list == [call(project=HUB, database='agoge-v1'),
                                     call(project=HUB, database='agoge-shared-management')]
    registry.collection.assert_called_once_with('project-info')
    registry.collection.return_value.document.assert_not_called()
    assert reports.collection.return_value.document.call_args_list == [call(SITE), call('retired')]
    reports.collection.return_value.document.return_value.set.assert_called_with({'hidden': True}, merge=True)
