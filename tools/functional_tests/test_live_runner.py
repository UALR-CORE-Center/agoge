"""CLI dispatch tests; never contact GCP or invoke the real live runner."""

import sys
from pathlib import Path
from types import ModuleType

import pytest

from tools import functional_tests
from tools.functional_tests import __main__ as runner
from tools.functional_tests import live_log


@pytest.fixture(autouse=True)
def capture_calls(monkeypatch):
    # Native file-descriptor capture is exercised in its own subprocess tests.
    calls = []

    def capture(run):
        calls.append('capture')
        return run()

    monkeypatch.setattr(live_log, 'capture_live', capture)
    return calls


@pytest.fixture
def live_calls(monkeypatch):
    calls = []
    fake_module = ModuleType('tools.functional_tests.live_guacamole_tls')

    def run(project, verbose=False):
        calls.append((project, verbose))
        return 7

    fake_module.run = run
    monkeypatch.setitem(sys.modules, fake_module.__name__, fake_module)
    monkeypatch.setattr(functional_tests, 'live_guacamole_tls', fake_module, raising=False)
    # The runner inserts application source roots before dispatch. Isolate that
    # change from other test modules in this pytest process.
    monkeypatch.setattr(sys, 'path', sys.path.copy())
    return calls


@pytest.mark.parametrize('verbose', [False, True])
def test_live_tls_dispatch_requires_an_explicit_selected_project(live_calls, monkeypatch, verbose, capture_calls):
    def unexpected_pytest(*args, **kwargs):
        pytest.fail('Live runner should not start the offline pytest scenarios')

    monkeypatch.setattr(pytest, 'main', unexpected_pytest)
    args = ['--suite', 'guacamole-tls', '--live', '--project', 'example-dev-123456']
    if verbose:
        args.append('--verbose')

    assert runner.main(args) == 7
    assert live_calls == [('example-dev-123456', verbose)]
    assert capture_calls == ['capture']


@pytest.mark.parametrize('args', [
    ['--suite', 'guacamole-tls', '--live'],
    ['--suite', 'guacamole-tls', '--project', 'example-dev-123456'],
    ['--suite', 'community', '--live', '--project', 'example-dev-123456'],
    ['--suite', 'solo', '--live', '--project', 'example-dev-123456'],
    ['--suite', 'all', '--live', '--project', 'example-dev-123456'],
    ['--suite', 'guacamole-tls', '--live', '--project', 'example-dev-123456', '--list'],
])
def test_invalid_live_options_fail_before_dispatch(args, live_calls, monkeypatch):
    def unexpected_pytest(*args, **kwargs):
        pytest.fail('Invalid CLI arguments should not start pytest')

    monkeypatch.setattr(pytest, 'main', unexpected_pytest)

    with pytest.raises(SystemExit) as error:
        runner.main(args)

    assert error.value.code == 2
    assert not live_calls


def test_default_remains_the_offline_community_solo_and_tls_suites(live_calls, monkeypatch, capsys, capture_calls):
    pytest_calls = []

    def run_pytest(args):
        pytest_calls.append(args)
        return 0

    monkeypatch.setattr(pytest, 'main', run_pytest)

    assert runner.main([]) == 0
    assert not live_calls
    assert len(pytest_calls) == 1
    assert not capture_calls
    selected = [arg for arg in pytest_calls[0] if arg.endswith('.py')]
    assert len(selected) == len(set(selected))
    for name in ('test_community_shared_proxy.py', 'test_solo_workout.py',
                 'test_guacamole_certificate_issuer.py', 'test_api_readiness.py'):
        assert any(Path(path).name == name for path in selected)
    assert 'Offline functional tests: community, solo, guacamole-tls' in capsys.readouterr().out


def test_offline_list_does_not_dispatch_live_or_pytest(live_calls, monkeypatch, capsys, capture_calls):
    def unexpected_pytest(*args, **kwargs):
        pytest.fail('Listing scenarios should not start pytest')

    monkeypatch.setattr(pytest, 'main', unexpected_pytest)

    assert runner.main(['--suite', 'guacamole-tls', '--list']) == 0
    assert not live_calls
    assert not capture_calls
    output = capsys.readouterr().out
    assert 'cloud_functions/tests/test_guacamole_certificate_issuer.py' in output
    assert 'tools/functional_tests/test_solo_workout.py' not in output


@pytest.mark.parametrize('suite', ['community', 'solo'])
def test_live_build_suite_requires_profile_and_dispatches_selected_project(suite, monkeypatch, tmp_path, capture_calls):
    calls = []
    fake_module = ModuleType('tools.functional_tests.live_lab_lifecycle')
    fake_module.run = lambda suite, project, profile_path, verbose=False: calls.append(
        (suite, project, profile_path, verbose)) or 4
    monkeypatch.setitem(sys.modules, fake_module.__name__, fake_module)
    monkeypatch.setattr(functional_tests, 'live_lab_lifecycle', fake_module, raising=False)
    monkeypatch.setattr(sys, 'path', sys.path.copy())

    project = 'example-dev-123456'
    profile = tmp_path / 'profile.json'
    assert runner.main(['--live', '--suite', suite, '--project', project,
                        '--profile', str(profile), '--verbose']) == 4
    assert calls == [(suite, project, profile, True)]
    assert capture_calls == ['capture']


@pytest.mark.parametrize('args', [
    ['--suite', 'solo', '--profile', 'profile.json'],
    ['--suite', 'guacamole-tls', '--live', '--project', 'example-dev-123456', '--profile', 'profile.json'],
])
def test_profile_is_only_for_live_build_suites(args):
    with pytest.raises(SystemExit) as error:
        runner.main(args)
    assert error.value.code == 2
