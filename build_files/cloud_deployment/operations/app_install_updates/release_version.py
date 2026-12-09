"""Resolve release labels without attributing an ancestor's tag to a newer build."""

import re
import subprocess
from pathlib import Path
from typing import NamedTuple

from common.constants.project_constants import CURRENT_VERSION


REPOSITORY = Path(__file__).resolve().parents[4]
VERSION_TAG = re.compile(r'v[0-9]+\.[0-9]+(?:\.[0-9]+)?')


class Release(NamedTuple):
    version: str
    source: str
    commit: str | None


def _git(*args: str) -> str | None:
    try:
        return subprocess.check_output(
            ['git', *args], cwd=REPOSITORY, stderr=subprocess.DEVNULL, text=True, timeout=15,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        # Setup may also run from a source archive without a Git checkout.
        return None


def git_commit(short: bool = False) -> str | None:
    root = _git('rev-parse', '--show-toplevel')
    if not root or Path(root).resolve() != REPOSITORY:
        return None
    return _git('rev-parse', *(['--short'] if short else []), 'HEAD')


def exact_version_tag(commit: str | None) -> str | None:
    """Return an exact numeric release tag, including annotated and patch tags."""
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-fA-F]{7,64}', commit):
        return None
    full = _git('rev-parse', '--verify', f'{commit}^{{commit}}')
    if not full or not full.startswith(commit.lower()):
        return None
    refs = _git('tag', '--points-at', full, '--sort=-version:refname')
    return next((ref for ref in (refs or '').splitlines() if VERSION_TAG.fullmatch(ref)), None)


def deployment_release(commit: str | None) -> Release:
    # An exact tag is meaningful only for clean deployable source. Ignore local
    # documentation and scratch files outside the application source trees.
    tag = exact_version_tag(commit)
    if tag and _git('status', '--porcelain', '--untracked-files=normal', '--',
                    'api', 'frontend', 'common', 'cloud_functions') == '':
        return Release(tag, 'tag', commit)
    return Release(CURRENT_VERSION, 'source', commit)
