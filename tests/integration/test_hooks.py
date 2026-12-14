"""The git hooks guard commits and pushes in a throwaway copy of this repository.

The copy runs the real hook configuration. Its push hooks are stubbed (gate.sh, and `uv audit`
through a fake `uv` first on PATH) so a push can't recurse into this test or reach the network.
"""

import os
import re
import shutil
import string
import subprocess
from pathlib import Path

import pytest

from tests.helpers import copy_repository, git, git_env

FAILING_TEST = '''"""Probe."""


def test_fails_on_purpose() -> None:
    assert sum([1, 1]) == 3
'''


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    repository = copy_repository(tmp_path / "repository")
    subprocess.run(["prek", "install"], cwd=repository, env=git_env(), check=True)
    return repository


def commit(repository: Path, path: str, content: str) -> subprocess.CompletedProcess[str]:
    (repository / path).write_text(content)
    git(repository, "add", path)
    return subprocess.run(
        ["git", "commit", "--message=Probe"],
        cwd=repository,
        env=git_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def test_clean_commit_is_accepted(repository: Path) -> None:
    result = commit(repository, "docs/notes.md", "Plain notes.\n")

    assert result.returncode == 0, result.stdout + result.stderr


def test_commit_with_failing_test_is_rejected(repository: Path) -> None:
    result = commit(repository, "tests/unit/test_probe.py", FAILING_TEST)

    assert result.returncode != 0
    assert "test_fails_on_purpose" in result.stdout + result.stderr


def test_commit_with_secret_is_rejected(repository: Path) -> None:
    # Built at run time so this file itself holds no token-shaped string.
    token = "ghp_" + (string.ascii_letters + string.digits)[7:43]

    result = commit(repository, "docs/notes.md", f"token = {token}\n")

    assert result.returncode != 0
    assert re.search(
        r"secret scan \(gitleaks, staged files\)\.+Failed", result.stdout + result.stderr
    )


def test_push_runs_gate_then_audit_and_audit_failure_rejects(
    repository: Path, tmp_path: Path
) -> None:
    log = tmp_path / "hooks.log"
    (repository / "scripts/gate.sh").write_text(f'#!/usr/bin/env bash\necho gate >> "{log}"\n')
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "uv").write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ "$1" == audit ]]; then echo audit >> "{log}"; echo "1 vulnerability"; exit 1; fi\n'
        f'exec {shutil.which("uv")} "$@"\n'
    )
    (fake_bin / "uv").chmod(0o755)
    subprocess.run(["git", "init", "--bare", "--quiet", tmp_path / "remote.git"], check=True)
    git(repository, "remote", "add", "origin", str(tmp_path / "remote.git"))

    result = subprocess.run(
        ["git", "push", "origin", "main"],
        cwd=repository,
        env=git_env(PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}"),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert result.returncode != 0
    assert re.search(r"dependency audit \(uv audit\)\.+Failed", result.stdout + result.stderr)
    assert log.read_text().split() == ["gate", "audit"]
