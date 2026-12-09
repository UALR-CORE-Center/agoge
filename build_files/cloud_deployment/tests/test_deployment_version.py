import subprocess

import pytest

from cloud_deployment.operations.app_install_updates import deployment_version as source
from common.exceptions import AgogeValidationError


def test_exact_clean_release_and_unlabelled_commit(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("-c", "user.name=Agoge Test", "-c", "user.email=test@example.org",
        "commit", "--allow-empty", "-qm", "release")
    git("tag", "v2027.01")
    commit = git("rev-parse", "HEAD")
    monkeypatch.setattr(source, "REPOSITORY", tmp_path)
    assert source.DeploymentVersion.from_checkout() == source.DeploymentVersion(commit[:12], commit)
    assert source.DeploymentVersion.from_checkout("v2027.01") == source.DeploymentVersion(
        "v2027.01", commit, "v2027.01",
    )

    (tmp_path / "local-change").touch()
    assert source.DeploymentVersion.from_checkout().version == f"{commit[:12]}-dirty"
    with pytest.raises(AgogeValidationError, match="clean checkout"):
        source.DeploymentVersion.from_checkout("v2027.01")
    (tmp_path / "local-change").unlink()

    git("-c", "user.name=Agoge Test", "-c", "user.email=test@example.org",
        "commit", "--allow-empty", "-qm", "next")
    with pytest.raises(AgogeValidationError, match="exact Git tag"):
        source.DeploymentVersion.from_checkout("v2027.01")
    with pytest.raises(AgogeValidationError, match="existing Git tag"):
        source.DeploymentVersion.from_checkout("missing")
