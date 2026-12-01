"""Retain a private transcript while running an explicitly selected live test."""

import os
import sys
import tempfile
import threading
import time


def _write_all(fd, data):
    remaining = memoryview(data)
    while remaining:
        written = os.write(fd, remaining)
        if written <= 0:
            raise OSError('Could not write the live test transcript')
        remaining = remaining[written:]


def _flush_streams():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass


class _StreamTee:
    """Mirror one OS stream, including subprocesses inheriting that stream."""

    def __init__(self, target, log_fd, lock, errors):
        self.target = target
        self.log_fd = log_fd
        self.lock = lock
        self.errors = errors
        self.saved = None
        self.read_fd = None
        self.thread = None
        self.redirected = False
        self.inheritable = None
        self.done = threading.Event()
        self.deadline = None

    def start(self):
        self.inheritable = os.get_inheritable(self.target)
        self.saved = os.dup(self.target)
        self.read_fd, writer = os.pipe()
        try:
            # A detached child may keep a pipe writer open after the live
            # runner has finished. Nonblocking reads let us drain the output
            # already emitted, rather than waiting forever for that child.
            os.set_blocking(self.read_fd, False)
            self.thread = threading.Thread(target=self._copy, name=f'live-log-{self.target}', daemon=True)
            self.thread.start()
            os.dup2(writer, self.target, inheritable=True)
            self.redirected = True
        finally:
            os.close(writer)

    def _copy(self):
        terminal_open = True
        try:
            while True:
                # Snapshot completion *before* reading. If completion races
                # with an empty read, retry once after observing it so the
                # final flushed bytes cannot be lost.
                finished = self.done.is_set()
                if finished and time.monotonic() >= self.deadline:
                    with self.lock:
                        self.errors.add('drain')
                    break
                try:
                    data = os.read(self.read_fd, 65536)
                except BlockingIOError:
                    if finished:
                        break
                    self.done.wait(0.02)
                    continue
                if not data:
                    break
                with self.lock:
                    try:
                        _write_all(self.log_fd, data)
                    except OSError:
                        self.errors.add('write')
                if terminal_open:
                    try:
                        _write_all(self.saved, data)
                    except OSError:
                        # A closed terminal consumer must not stop file capture.
                        terminal_open = False
        except OSError:
            with self.lock:
                self.errors.add('read')

    def restore(self):
        # Restoring fd 1/2 closes the corresponding pipe writer and signals
        # EOF once any synchronous child process exits.
        if self.redirected:
            os.dup2(self.saved, self.target, inheritable=self.inheritable)
            self.redirected = False
        self.deadline = time.monotonic() + 3
        self.done.set()

    def close(self):
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join()
        if self.read_fd is not None:
            os.close(self.read_fd)
        if self.saved is not None:
            os.close(self.saved)


def capture_live(run):
    """Tee stdout/stderr to a private retained log; preserve the runner status.

    The live runners emit progress and perform their own interrupt cleanup.
    This wrapper does not catch or replace their exceptions or status codes.
    """
    try:
        log_fd, path = tempfile.mkstemp(prefix='agoge-live-test-', suffix='.log')
    except OSError as error:
        print(f'Could not create the private live test log ({type(error).__name__}); live test was not started.',
              file=sys.stderr, flush=True)
        return 1

    lock = threading.Lock()
    errors = set()
    tees = [_StreamTee(fd, log_fd, lock, errors) for fd in (1, 2)]
    line_buffering = None
    try:
        _flush_streams()
        try:
            for tee in tees:
                tee.start()
        except OSError as error:
            print(f'Could not capture the live test output ({type(error).__name__}); live test was not started.',
                  file=sys.stderr, flush=True)
            return 1
        # A terminal-backed stdout is usually already line-buffered. Preserve
        # that behavior when a caller has started Python with a pipe instead.
        if hasattr(sys.stdout, 'reconfigure') and not sys.stdout.line_buffering:
            line_buffering = sys.stdout.line_buffering
            sys.stdout.reconfigure(line_buffering=True)
        print(f'Live test log: {path}', flush=True)
        try:
            return run()
        except BaseException as error:
            # The test's own log output remains intact; record only the type
            # of unexpected exceptions rather than potentially sensitive SDK
            # arguments. Propagate the original exception unchanged.
            print(f'Live test exited via {type(error).__name__}.', file=sys.stderr, flush=True)
            raise
    finally:
        _flush_streams()
        for tee in tees:
            tee.restore()
        try:
            for tee in tees:
                tee.close()
            try:
                os.fsync(log_fd)
            except OSError:
                errors.add('sync')
        finally:
            os.close(log_fd)
            if line_buffering is not None:
                sys.stdout.reconfigure(line_buffering=line_buffering)
        if errors:
            print('Warning: the retained live test log may be incomplete.', file=sys.stderr, flush=True)
        print(f'Live test log retained: {path}', flush=True)
