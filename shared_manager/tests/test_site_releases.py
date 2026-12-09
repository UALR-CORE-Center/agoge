from datetime import date, datetime, timezone
from unittest.mock import Mock

import pytest

from shared_manager.site_releases import FIELDS, site_releases


def snapshot(project, **data):
    return Mock(id=project, to_dict=Mock(return_value={'project_name': project, **data}))


def releases(*records):
    client = Mock()
    client.collection.return_value.select.return_value.stream.return_value = iter(records)
    result = site_releases(client, 'hub')
    client.collection.assert_called_once_with('site-releases')
    client.collection.return_value.select.assert_called_once_with(FIELDS)
    assert 'contacts' not in FIELDS and 'impersonation_account' not in FIELDS
    return result


def test_all_visible_sites_are_read_independently_of_labs_and_sort_by_name():
    rows = releases(
        snapshot('campus-2', tenant_name='Beta', deployed_version='Spring 2027', release_source='source',
                 deployed_at='2026-12-09T18:00:00Z', git_commit='f' * 40, contacts='private'),
        snapshot('campus-1', tenant_name='alpha', deployed_version='v2027.1.0', release_source='tag'),
        snapshot('retired', hidden=True), snapshot('hub'), snapshot('mismatch', project_name='other'),
        snapshot('campus-3', tenant_name='Cambria', deployed_version='Fall 2026'),
        snapshot('campus-4'),
    )
    assert [(row['project'], row['release'], row['source']) for row in rows] == [
        ('campus-1', 'v2027.1.0', 'Exact Git tag'), ('campus-2', 'Spring 2027', 'Release line'),
        ('campus-3', 'Fall 2026', 'Legacy deployment record'), ('campus-4', '', ''),
    ]
    assert rows[1]['deployed_at'] == datetime(2026, 12, 9, 18, tzinfo=timezone.utc)
    assert rows[1]['commit'] == 'f' * 40 and 'contacts' not in rows[1]
    assert rows[-1]['site'] == 'campus-4'


@pytest.mark.parametrize('version,source', [
    ('v2025.07', 'legacy'), ('v2025.07', None), (None, 'source'), ('', 'tag'),
    ('wrong', 'unknown'), ('1a4b0dc', 'legacy'), ('b' * 40, 'tag'), (123, None),
])
def test_unreliable_versions_remain_unknown_even_with_commit_evidence(version, source):
    row, = releases(snapshot('site', deployed_version=version, release_source=source, git_commit='f' * 40))
    assert not row['release'] and not row['source']
    assert row['commit'] == 'f' * 40


def test_bad_timestamp_and_invalid_commit_are_omitted_without_losing_a_valid_version():
    row, = releases(snapshot('site', deployed_version='Fall 2026', release_source='legacy',
                             git_commit='private-note', deployed_at='invalid'))
    assert row['release'] == 'Fall 2026' and row['source'] == 'Legacy deployment record'
    assert not row['commit'] and row['deployed_at'] is None


@pytest.mark.parametrize('suffix', ['', '-dirty'])
def test_consistent_commit_version_is_displayed(suffix):
    commit = 'f' * 40
    version = commit[:12] + suffix
    row, = releases(snapshot('site', deployed_version=version, release_source='commit', git_commit=commit))
    assert row['release'] == version and row['source'] == 'Git commit'


@pytest.mark.parametrize('commit', ['d9a005e', 'c' * 64])
def test_legacy_short_or_sha256_commits_are_optional_secondary_evidence(commit):
    row, = releases(snapshot('site', git_commit=commit))
    assert row['commit'] == commit and not row['release']


def test_source_date_is_separate_from_deployment_and_respects_utc():
    row, = releases(snapshot('site', git_commit='f' * 40, git_committed_at='2026-12-09T00:01:00+02:00',
                             git_merge_commit=True, deployed_at='2026-12-10T02:01:00+02:00'))
    assert row['git_date'] == date(2026, 12, 8)
    assert row['git_date_label'] == 'Merged'
    assert row['deployed_at'].date() == date(2026, 12, 10)
