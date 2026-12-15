"""Plain helpers shared by tests."""

import contextlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import ClassVar

import psycopg
import pytest
from pydantic import SecretStr

from aemet_antarctic.settings import ApiSettings, LogLevel

REPO = Path(__file__).resolve().parents[1]
# Only what reaching the Docker daemon needs; none of the developer's settings for the app.
DOCKER_VARIABLES = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")


def docker_env() -> dict[str, str]:
    return {name: os.environ[name] for name in DOCKER_VARIABLES if name in os.environ}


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


def docker(*args: str) -> str:
    """Run a docker command; its output, or an AssertionError with Docker's message."""
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        env=docker_env(),
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"docker {args[0]} failed: {result.stderr.strip()}"
    return result.stdout.strip()


@dataclass(frozen=True, slots=True)
class Postgres:
    """The test PostgreSQL server: user and password `test`, reached on a localhost port."""

    IMAGE: ClassVar[str] = "postgres:18"

    container: str
    port: int

    def dsn(self, database: str) -> str:
        """A libpq connection string, for psycopg."""
        return f"postgresql://test:test@127.0.0.1:{self.port}/{database}"

    def url(self, database: str) -> str:
        """A SQLAlchemy URL, as `DATABASE_URL` gives it."""
        return self.dsn(database).replace("postgresql://", "postgresql+psycopg://", 1)

    @contextlib.contextmanager
    def frozen(self) -> Iterator[None]:
        """Stop the server's processes while its kernel still takes connections and packets."""
        docker("pause", self.container)
        try:
            yield
        finally:
            docker("unpause", self.container)

    def new_database(self, name: str) -> str:
        """Create an empty database; its SQLAlchemy URL."""
        with psycopg.connect(self.dsn("postgres"), autocommit=True) as admin:
            admin.execute(
                psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name))
            )
        return self.url(name)


def migrated_database(postgres: Postgres, name: str) -> str:
    """Create a database and run `alembic upgrade head` on it; its SQLAlchemy URL."""
    url = postgres.new_database(name)
    result = run_alembic(url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    return url


def run_alembic(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the `alembic` command from the repository root with only `DATABASE_URL` set."""
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        capture_output=True,
        text=True,
        cwd=REPO,
        env={"DATABASE_URL": database_url},
        timeout=120,
        check=False,
    )


def api_settings(database_url: str) -> ApiSettings:
    """The API's settings for tests: every field given, so nothing comes from the shell."""
    return ApiSettings(
        log_level=LogLevel.INFO,
        database_url=SecretStr(database_url),
        history_start=date(2025, 1, 1),
        raw_limit_days=31,
        hourly_limit_days=366,
        daily_limit_days=3653,
    )
