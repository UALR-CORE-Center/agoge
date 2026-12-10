"""Identify the source checkout used for a tenant deployment."""

from dataclasses import dataclass
from pathlib import Path
import subprocess

from common.exceptions import AgogeValidationError
from .release_version import exact_version_tag


REPOSITORY = Path(__file__).resolve().parents[4]


@dataclass(frozen=True)
class DeploymentVersion:
    version: str
    git_commit: str
    release_tag: str | None = None

    @classmethod
    def from_checkout(cls, release: str | None = None, *, detect_tag: bool = False) -> "DeploymentVersion":
        def git(*args):
            return subprocess.check_output(
                ["git", "--no-optional-locks", *args], cwd=REPOSITORY,
                stderr=subprocess.DEVNULL, text=True,
            ).strip()

        try:
            commit = git("rev-parse", "--verify", "HEAD^{commit}")
            dirty = bool(git("status", "--porcelain"))
        except (OSError, subprocess.CalledProcessError) as exc:
            raise AgogeValidationError("Deploy from a Git checkout to record the source version.") from exc
        if release:
            ref = f"refs/tags/{release}"
            try:
                git("check-ref-format", ref)
                target = git("rev-parse", "--verify", f"{ref}^{{commit}}")
            except (OSError, subprocess.CalledProcessError) as exc:
                raise AgogeValidationError("The designated release must be an existing Git tag.") from exc
            if dirty or target != commit:
                raise AgogeValidationError("The designated release requires a clean checkout at its exact Git tag.")
            return cls(release, commit, release)
        if detect_tag and not dirty and (tag := exact_version_tag(commit)):
            return cls(tag, commit, tag)
        return cls(f"{commit[:12]}{'-dirty' if dirty else ''}", commit)
