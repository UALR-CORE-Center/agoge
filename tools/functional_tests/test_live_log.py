"""Verify process-level log capture with no cloud operations."""

import os
from pathlib import Path
import stat
import subprocess
import sys
from textwrap import dedent
from unittest.mock import Mock

import pytest

from tools.functional_tests import live_log


REPO_ROOT = Path(__file__).resolve().parents[2]


def run_script(tmp_path, script, timeout=10):
    env = dict(os.environ, TMPDIR=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path))
    result = subprocess.run([sys.executable, '-c', dedent(script)], cwd=REPO_ROOT,
                            env=env, capture_output=True, text=True, timeout=timeout)
    paths = sorted(tmp_path.glob('agoge-live-test-*.log'), key=lambda p: p.stat().st_mtime_ns)
    assert paths, result.stderr
    return result, paths[-1]


@pytest.mark.parametrize('status', [0, 7])
def test_retained_log_captures_python_logging_and_native_subprocess(tmp_path, status):
    result, path = run_script(tmp_path, f'''
        import logging, os, subprocess, sys
        from tools.functional_tests.live_log import capture_live

        # Configure logging before the FD redirection.
        logging.basicConfig(level=logging.INFO)
        def run():
            print('python stdout')
            print('python stderr', file=sys.stderr)
            logging.warning('preconfigured logger')
            subprocess.run([sys.executable, '-c',
                "import os; os.write(1, b'native stdout'+bytes([10])); os.write(2, b'native stderr'+bytes([10]))"], check=True)
            return {status}
        raise SystemExit(capture_live(run))
    ''')
    assert result.returncode == status, result.stderr
    transcript = path.read_text()
    for message in ('python stdout', 'python stderr', 'preconfigured logger', 'native stdout', 'native stderr'):
        assert message in transcript
    assert 'python stdout' in result.stdout and 'native stdout' in result.stdout
    assert 'python stderr' in result.stderr and 'native stderr' in result.stderr
    assert 'preconfigured logger' in result.stderr
    assert f'Live test log: {path}' in result.stdout
    assert f'Live test log retained: {path}' in result.stdout
    if os.name != 'nt':
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_logs_are_unique_and_retained(tmp_path):
    script = '''
        from tools.functional_tests.live_log import capture_live
        raise SystemExit(capture_live(lambda: 0))
    '''
    first, path1 = run_script(tmp_path, script)
    second, path2 = run_script(tmp_path, script)
    assert first.returncode == second.returncode == 0
    assert path1 != path2 and path1.exists() and path2.exists()


def test_interrupt_cleanup_is_captured_and_original_exception_preserved(tmp_path):
    result, path = run_script(tmp_path, '''
        from tools.functional_tests.live_log import capture_live
        def run():
            try:
                print('before interrupt')
                raise KeyboardInterrupt
            finally:
                print('normal cleanup')
        try:
            capture_live(run)
        except KeyboardInterrupt:
            print('stdio restored')
            raise SystemExit(130)
    ''')
    assert result.returncode == 130
    transcript = path.read_text()
    assert 'before interrupt' in transcript and 'normal cleanup' in transcript
    assert 'Live test exited via KeyboardInterrupt.' in transcript
    assert 'stdio restored' in result.stdout and 'stdio restored' not in transcript


def test_unexpected_exception_logs_type_without_new_secret_details(tmp_path):
    result, path = run_script(tmp_path, '''
        from tools.functional_tests.live_log import capture_live
        def run():
            raise RuntimeError('do-not-add-to-transcript')
        try:
            capture_live(run)
        except RuntimeError:
            raise SystemExit(9)
    ''')
    assert result.returncode == 9
    assert 'RuntimeError' in path.read_text()
    assert 'do-not-add-to-transcript' not in path.read_text()


def test_background_child_with_open_pipe_does_not_hang_capture(tmp_path):
    result, path = run_script(tmp_path, '''
        import subprocess, sys, time
        from tools.functional_tests.live_log import capture_live
        children = []
        def run():
            children.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)']))
            print('test complete while background child lives')
            return 0
        try:
            start = time.monotonic()
            assert capture_live(run) == 0
            assert time.monotonic() - start < 4
        finally:
            for child in children:
                child.terminate()
                child.wait()
    ''')
    assert result.returncode == 0, result.stderr
    assert 'test complete while background child lives' in path.read_text()


def test_log_creation_failure_does_not_start_cloud_test(monkeypatch, capsys):
    runner = Mock()
    monkeypatch.setattr(live_log.tempfile, 'mkstemp', Mock(side_effect=OSError('disk unavailable')))
    assert live_log.capture_live(runner) == 1
    runner.assert_not_called()
    assert 'live test was not started' in capsys.readouterr().err
