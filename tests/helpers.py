"""Plain helpers shared by tests."""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def run_child_pytest(
    source: str, directory: Path, *args: str, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run `source` as a test module in a child pytest with this repository's configuration.

    Tests run in file order (pytest-randomly off) so a test can observe what an earlier one left.
    """
    probe = directory / "test_probe.py"
    probe.write_text(source)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            "pyproject.toml",
            "--rootdir",
            ".",
            "-p",
            "tests.conftest",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            *args,
            str(probe),
        ],
        capture_output=True,
        text=True,
        cwd=REPO,
        env=dict(env or {}),
        check=False,
        timeout=60,
    )


def clear_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every environment variable for this test, so the developer's shell can't leak in."""
    for name in list(os.environ):
        monkeypatch.delenv(name)


def ruff_codes(source: str, path: str = "src/aemet_antarctic/probe.py") -> set[str]:
    """Ruff's rule codes for `source` checked as if it lived at `path` in this repository."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--no-cache",
            "--output-format=json",
            "--stdin-filename",
            path,
            "-",
        ],
        input=source,
        capture_output=True,
        text=True,
        cwd=REPO,
        check=False,
    )
    return {finding["code"] for finding in json.loads(result.stdout)}


def git_env(**extra: str) -> dict[str, str]:
    """An environment for git in a throwaway repository: no user or system git config."""
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],  # uv's and prek's caches live under it
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        **extra,
    }


def git(repository: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repository, env=git_env(), capture_output=True, text=True, check=True
    )
    return result.stdout


def copy_repository(destination: Path) -> Path:
    """Copy this working tree (tracked and untracked files, nothing ignored) into a new repository
    with one commit, so scripts and hooks can be tried without touching the real one."""
    listed = git(REPO, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for name in filter(None, listed.split("\0")):
        source = REPO / name
        if source.is_symlink() or source.is_file():  # a tracked file deleted in the tree is skipped
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
    git(destination, "init", "--quiet", "--initial-branch=main")
    git(destination, "add", "--all")
    git(destination, "commit", "--quiet", "--message=Base")
    return destination


def at(text: str) -> datetime:
    """A datetime written as ISO 8601 text; naive unless the text has an offset."""
    return datetime.fromisoformat(text)
