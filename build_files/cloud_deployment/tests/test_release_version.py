import subprocess
from unittest.mock import Mock

import pytest

from cloud_deployment.operations.app_install_updates import install_update_manager as install
from cloud_deployment.operations.app_install_updates import release_version as release
from cloud_deployment.operations.app_install_updates import deployment_version as version
from common.constants.database import DbCollections


def git(root, *command):
    return subprocess.check_output(
        ['git', '-c', 'user.name=Release Test', '-c', 'user.email=test@example.edu',
         '-c', 'commit.gpgsign=false', '-c', 'tag.gpgsign=false', *command], cwd=root, text=True,
    ).strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(release, 'REPOSITORY', tmp_path)
    monkeypatch.setattr(version, 'REPOSITORY', tmp_path)
    git(tmp_path, 'init', '--quiet')
    (tmp_path / 'common').mkdir()
    (tmp_path / 'common/version.py').write_text('edition = 1\n')
    git(tmp_path, 'add', 'common')
    git(tmp_path, 'commit', '-qm', 'first')
    return tmp_path


def test_exact_release_and_patch_tags_resolve_only_the_tagged_commit(checkout):
    first = release.git_commit()
    git(checkout, 'tag', 'v2026.09')
    assert release.deployment_release(first) == ('v2026.09', 'tag', first)
    git(checkout, 'commit', '-qm', 'new code', '--allow-empty')
    second = release.git_commit()
    assert second != first
    assert release.exact_version_tag(first[:9]) == 'v2026.09'
    assert release.deployment_release(second) == ('Spring 2027', 'source', second)
    git(checkout, 'tag', 'v2027.1.2')
    git(checkout, 'tag', '-a', 'v2027.1.10', '-m', 'patch')
    git(checkout, 'tag', 'v2027.2.0-rc1')
    assert release.deployment_release(second) == ('v2027.1.10', 'tag', second)
    git(checkout, 'tag', 'v2027.2.0')
    assert release.deployment_release(second) == ('v2027.2.0', 'tag', second)


def test_local_changes_do_not_pose_as_a_tagged_release(checkout):
    git(checkout, 'tag', 'v2027.1.0')
    sha = release.git_commit()
    (checkout / 'common/version.py').write_text('edition = 2\n')
    assert release.deployment_release(sha) == ('Spring 2027', 'source', sha)
    assert release.exact_version_tag(sha) == 'v2027.1.0'  # Historical release lookup is independent.


def test_missing_git_is_safe_and_invalid_hashes_are_not_used_as_revisions(monkeypatch):
    run = Mock(side_effect=FileNotFoundError())
    monkeypatch.setattr(release.subprocess, 'check_output', run)
    for value in (None, '--help', 'HEAD', 'abc123', '1234567~1'):
        assert release.exact_version_tag(value) is None
        assert release.commit_metadata(value) == {}
    run.assert_not_called()
    assert release.deployment_release(release.git_commit()) == ('Spring 2027', 'source', None)


def test_recorded_committer_date_distinguishes_a_merge_from_other_commits(checkout, monkeypatch):
    base = release.git_commit()
    git(checkout, 'checkout', '-qb', 'feature')
    monkeypatch.setenv('GIT_COMMITTER_DATE', '2026-12-05T11:12:13+01:00')
    git(checkout, 'commit', '--allow-empty', '-qm', 'feature')
    revision = release.git_commit()
    assert release.commit_metadata(revision[:12]) == {
        'git_committed_at': '2026-12-05T11:12:13+01:00', 'git_merge_commit': False,
    }
    git(checkout, 'checkout', '--quiet', '--detach', base)
    monkeypatch.setenv('GIT_COMMITTER_DATE', '2026-12-06T11:12:13+01:00')
    git(checkout, 'merge', '--no-ff', '--no-edit', 'feature')
    merged = release.git_commit()
    assert release.commit_metadata(merged) == {
        'git_committed_at': '2026-12-06T11:12:13+01:00', 'git_merge_commit': True,
    }
    assert release.commit_metadata('f' * 40) == {}


def test_complete_release_published_after_both_registries_with_original_build_commit(checkout, monkeypatch):
    git(checkout, 'tag', 'v2027.1.1')
    sha = release.git_commit()
    app = Mock()
    app.select_main_app_targets.return_value = ('api', 'react')
    app.deploy_main_app.side_effect = lambda **kw: git(checkout, 'commit', '--allow-empty', '-qm', 'after build') or True
    monkeypatch.setattr(install, 'AgogeApp', Mock(return_value=app))
    manager = install.InstallUpdateManager('campus')
    deployed, components = manager._deploy_applications()
    assert deployed
    assert release.git_commit() != sha

    hub, local, events = Mock(), Mock(), Mock()
    hub.get.return_value = {'tenant_name': 'Campus', 'project_name': 'campus'}
    local.get.return_value = None
    monkeypatch.setattr(install, 'configured_shared_project', lambda: 'custom-hub')
    monkeypatch.setattr(install.DocumentDatabaseFactory, 'create_db_object', Mock(side_effect=[local, hub]))
    monkeypatch.setattr(install, 'publish_deployment', events.publish)
    events.attach_mock(local.update, 'local')
    events.attach_mock(hub.update, 'registry')
    assert manager._record_release('update', components) == 'v2027.1.1'
    assert [item[0] for item in events.mock_calls] == ['local', 'local', 'registry', 'publish']
    event, record = local.update.call_args_list
    assert event.kwargs['collection_name'] == DbCollections.UPDATES
    assert record.kwargs['collection_name'] == DbCollections.PROJECT_INFO
    timestamp = event.kwargs['data']['update_time']
    git_metadata = release.commit_metadata(sha)
    assert event.kwargs['data'] == {'version': 'v2027.1.1', 'release_source': 'tag', 'git_commit': sha,
                                    'action': 'update', 'update_time': timestamp, 'release_tag': 'v2027.1.1',
                                    'components': ['api', 'react', 'function'], **git_metadata}
    component = {'version': 'v2027.1.1', 'release_tag': 'v2027.1.1', 'git_commit': sha, 'update_time': timestamp,
                 **git_metadata}
    assert hub.update.call_args.kwargs['data'] == {
        'deployed_version': 'v2027.1.1', 'release_source': 'tag', 'git_commit': sha,
        'release_tag': 'v2027.1.1', 'component_versions': dict.fromkeys(components, component),
        'deployed_at': timestamp, 'last_modified': timestamp, **git_metadata,
    }
    assert record.kwargs['data']['tenant_name'] == 'Campus'
    events.publish.assert_called_once_with('custom-hub', 'campus', record.kwargs['data'])
