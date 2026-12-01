"""Offline tests of profile validation, orchestration, and scoped cleanup."""

import json
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from tools.functional_tests import live_lab_lifecycle as live


PROJECT = 'example-dev-123456'
UNIT_ID = 'abcdefghij'


def make_profile(tmp_path, suite='community', **updates):
    profile = {'project': PROJECT, 'template': 'test-lab', 'instructor': 'Instructor@example.com'}
    if suite == 'community':
        profile.update(remote_peer_id='remote-lab-01', count=2,
                       student_emails=['student1@example.test', 'student2@example.test'])
    profile.update(updates)
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(profile))
    return path


@pytest.fixture
def backend(monkeypatch):
    backend = Mock()
    backend.db.get.return_value = {'unit_type': 'community', 'servers': [
        {'wireguard_gateway': True, 'community_server': True}, {'name': 'student'},
    ]}
    backend.run_lab.return_value = {'outcome': 'deleted', 'exit_code': 0,
                                    'completed_steps': live.COMMUNITY_STEPS.copy(), 'unit_id': UNIT_ID}
    backend.delete_labs.return_value = {'deleted': 1, 'failed': 0}
    load = Mock(return_value=backend)
    monkeypatch.setattr(live.debug_cli, 'load_backend', load)
    return backend, load


@pytest.mark.parametrize('updates', [
    {'project': 'different-dev-123456'}, {'project': None}, {'count': 3}, {'count': True},
    {'student_emails': ['same@example.test', 'SAME@example.test']},
    {'student_emails': ['one@example.test']}, {'remote_peer_id': ''},
    {'duration_hours': 0}, {'expires_hours': False}, {'wireguard_api_url': 'https://example.test'},
])
def test_profile_refusal_never_loads_cloud(tmp_path, backend, updates):
    _, load = backend
    path = make_profile(tmp_path, **updates)
    assert live.run('community', PROJECT, path) == 2
    load.assert_not_called()


def test_community_dispatch_and_project_pin(tmp_path, backend):
    service, load = backend
    assert live.run('community', PROJECT, make_profile(tmp_path)) == 0
    load.assert_called_once_with(PROJECT, allow_development_project=True)
    profile = service.run_lab.call_args.args[0]
    assert profile.command == 'student-lifecycle'
    assert profile.project == PROJECT and profile.count == 2
    assert profile.instructor == 'instructor@example.com'
    assert profile.student_email is None and profile.recent_cleanup == 'skip'
    assert profile.catalog_override == service.db.get.return_value
    assert profile.catalog_override is not service.db.get.return_value
    assert profile.catalog_override['servers'] is not service.db.get.return_value['servers']
    assert service.run_lab.call_args.kwargs['read_input'] is live._auto_yes
    service.delete_labs.assert_not_called()


@pytest.mark.parametrize('outcome,steps', [
    ('failed', ['build']), ('kept', live.COMMUNITY_STEPS[:-1]),
])
def test_community_failure_cleans_only_new_test_unit(tmp_path, backend, outcome, steps):
    service, _ = backend
    service.run_lab.return_value = {'outcome': outcome, 'completed_steps': steps,
                                    'exit_code': 0, 'unit_id': UNIT_ID}
    assert live.run('community', PROJECT, make_profile(tmp_path)) != 0
    service.delete_labs.assert_called_once_with('instructor@example.com', [UNIT_ID], execute=True)
    service.list_labs.assert_not_called()


def test_missing_lifecycle_stage_fails_even_if_deleted(tmp_path, backend):
    service, _ = backend
    service.run_lab.return_value['completed_steps'] = ['build', 'delete']
    assert live.run('community', PROJECT, make_profile(tmp_path)) != 0
    service.delete_labs.assert_not_called()


def test_failed_before_create_does_not_delete(tmp_path, backend):
    service, _ = backend
    service.run_lab.return_value = {'outcome': 'failed', 'exit_code': 1, 'unit_id': None}
    assert live.run('community', PROJECT, make_profile(tmp_path)) == 1
    service.delete_labs.assert_not_called()


@pytest.mark.parametrize('record', [
    None, {'unit_type': 'solo'}, {'unit_type': 'community', 'servers': []},
    {'unit_type': 'community', 'servers': [
        {'wireguard_gateway': True, 'community_server': True}, {'name': 'student'}, {'name': 'extra'},
    ]},
    {'unit_type': 'community', 'ctf': {'enabled': True}, 'servers': [
        {'wireguard_gateway': True, 'community_server': True}, {'name': 'student'},
    ]},
])
def test_catalog_type_and_gateway_validation_precede_build(tmp_path, backend, record):
    service, _ = backend
    service.db.get.return_value = record
    assert live.run('community', PROJECT, make_profile(tmp_path)) == 2
    service.run_lab.assert_not_called()
    service.delete_labs.assert_not_called()


def test_prompt_approval_excludes_recent_cleanup():
    for prompt in ('Join student 1 (student@example.test) to lab abcdefghij? [Y/n/q]: ',
                   'Start student 2 workout? [Y/n/q]: ', 'Stop student 1 workout? [Y/n/q]: ',
                   'Delete test lab abcdefghij and its managed resources? [y/N/q]: '):
        assert live._auto_yes(prompt) == 'y'
    with pytest.raises(RuntimeError):
        live._auto_yes('Delete these labs before building? [y/N/q]: ')


def test_solo_uses_single_capacity_and_synthetic_student(tmp_path, backend, monkeypatch):
    service, _ = backend
    service.db.get.return_value = {'unit_type': 'solo'}
    module = ModuleType('tools.functional_tests.live_solo_lifecycle')
    module.run_solo = Mock(return_value=0)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    path = make_profile(tmp_path, suite='solo')
    assert live.run('solo', PROJECT, path) == 0
    selected_backend, profile = module.run_solo.call_args.args
    assert selected_backend is service
    assert profile.count == 1 and profile.command == 'solo-lifecycle'
    assert profile.student_email.endswith('@example.test')
    assert live.load_profile('solo', PROJECT, path).student_email != profile.student_email
    service.run_lab.assert_not_called()
