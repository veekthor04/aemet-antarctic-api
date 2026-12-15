"""The compose stack starts from a clean clone, with no `.env`, migrates, then serves liveness.

Needs Docker and the images `./scripts/prepare.sh` builds; without them it fails, never skips.
"""

import contextlib
import http.server
import json
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from tests.helpers import REPO, docker, docker_env

# The Dockerfile's `deps` stage, built and tagged by ./scripts/prepare.sh with the network.
DEPS_IMAGE = "aemet-antarctic-deps"


def build_offline(context: Path, tag: str) -> None:
    """Build an image with no network: the dependency image `prepare.sh` built stands in for the
    Dockerfile's `deps` stage, so a missing or stale one fails instead of downloading."""
    result = subprocess.run(
        [
            "docker",
            "build",
            "--network=none",
            "--tag",
            tag,
            "--build-context",
            f"deps=docker-image://{DEPS_IMAGE}",
            str(context),
        ],
        capture_output=True,
        text=True,
        env=docker_env(),
        timeout=600,
        check=False,
    )
    assert result.returncode == 0, (
        f"the offline image build failed; if {DEPS_IMAGE} is missing or stale (uv.lock or the "
        f"Dockerfile changed), run ./scripts/prepare.sh:\n{result.stderr}"
    )


class Stack:
    """One throwaway compose project, removed with its volumes afterwards."""

    def __init__(self) -> None:
        self.project = f"aemet-antarctic-test-{uuid.uuid4().hex[:8]}"
        self.env = docker_env()
        self.env["API_PUBLISHED_PORT"] = "0"  # Docker picks a free host port
        self.tags: list[str] = []  # only the image names this run created, so only these go

    def compose(self, *args: str, timeout: float = 60) -> str:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "--project-directory",
                str(REPO),
                "--env-file",
                os.devnull,
                "--project-name",
                self.project,
                *args,
            ],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=timeout,
            check=False,
        )
        assert result.returncode == 0, f"docker compose {' '.join(args)}:\n{result.stderr}"
        return result.stdout.strip()

    def start(self) -> None:
        # One build, under the names compose expects for the three services that share it.
        build_offline(REPO, f"{self.project}-api")
        self.tags.append(f"{self.project}-api")
        for service in ("migrate", "sync"):
            docker("tag", f"{self.project}-api", f"{self.project}-{service}")
            self.tags.append(f"{self.project}-{service}")
        self.compose("up", "--detach", "--no-build", timeout=300)

    def remove(self) -> None:
        """Remove the containers and volumes, then the image names `start` created."""
        self.compose("down", "--volumes", "--remove-orphans", timeout=120)
        if self.tags:
            docker("image", "rm", *self.tags)

    def state(self, service: str, field: str) -> str:
        """A field of the service's container state, such as `ExitCode` or `StartedAt`."""
        container = self.compose("ps", "--all", "--quiet", service)
        assert container, f"the stack has no {service} container"
        return docker("inspect", "--format", f"{{{{.State.{field}}}}}", container)

    def images(self) -> str:
        """The project's images (one per built service) still on the Docker host."""
        result = subprocess.run(
            ["docker", "images", "--quiet", "--filter", f"reference={self.project}-*"],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=60,
            check=True,
        )
        return result.stdout.strip()


@contextlib.contextmanager
def running(stack: Stack) -> Iterator[Stack]:
    """Start the stack; afterwards remove its containers, volumes and built image.

    If starting or the test fails, that error is the one reported, not a failed clean-up's.
    """
    try:
        stack.start()
        yield stack
    except BaseException:
        with contextlib.suppress(AssertionError, subprocess.SubprocessError):
            stack.remove()
        raise
    stack.remove()


@pytest.fixture
def stack() -> Iterator[Stack]:
    with running(Stack()) as stack:
        yield stack


def wait_for_liveness(base_url: str, within_seconds: float) -> httpx.Response:
    deadline = time.monotonic() + within_seconds
    while True:
        try:
            # trust_env=False: the developer's proxy variables must not route localhost elsewhere.
            return httpx.get(f"{base_url}/health/live", timeout=2, trust_env=False)
        except httpx.TransportError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def test_stack_migrates_then_serves_liveness(stack: Stack) -> None:
    host_port = stack.compose("port", "api", "8000")

    response = wait_for_liveness(f"http://{host_port}", within_seconds=30)

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert (stack.state("migrate", "Status"), stack.state("migrate", "ExitCode")) == ("exited", "0")
    migrated = datetime.fromisoformat(stack.state("migrate", "FinishedAt"))
    assert migrated <= datetime.fromisoformat(stack.state("api", "StartedAt"))
    tables = stack.compose(
        "exec", "-T", "db", "psql", "--username", "aemet_antarctic", "--dbname", "aemet_antarctic",
        "--tuples-only", "--no-align",
        "--command", "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1",
    )  # fmt: skip
    assert tables.split() == [
        "alembic_version", "observations", "source_state", "station_months", "stations"
    ]  # fmt: skip
    assert host_port.startswith("127.0.0.1:")
    assert stack.compose("exec", "-T", "api", "id", "-u") != "0"
    assert stack.compose("exec", "-T", "api", "find", "/app", "-name", "test_health.py") == ""


def test_measurements_answers_from_the_store(stack: Stack) -> None:
    base_url = f"http://{stack.compose('port', 'api', '8000')}"
    wait_for_liveness(base_url, within_seconds=30)

    response = httpx.get(
        f"{base_url}/v1/measurements",
        params={"station": "89064", "start": "2025-10-01T00:00:00Z", "end": "2025-10-02T00:00:00Z"},
        timeout=10,
        trust_env=False,
    )

    assert (response.status_code, response.json()["code"]) == (503, "data_not_ready")


def range_settings(
    stack: Stack, names: tuple[str, ...] = ("HISTORY_START", "RAW_LIMIT_DAYS")
) -> dict[str, str | None]:
    """The range settings compose gives the `api` container, from the resolved config."""
    environment = json.loads(stack.compose("config", "--format", "json"))["services"]["api"][
        "environment"
    ]
    return {name: environment.get(name) for name in names}


def test_api_receives_the_operators_range_settings() -> None:
    stack = Stack()
    stack.env |= {"HISTORY_START": "2010-01", "RAW_LIMIT_DAYS": "7"}

    assert range_settings(stack) == {"HISTORY_START": "2010-01", "RAW_LIMIT_DAYS": "7"}


def test_range_settings_default_for_a_quick_local_run() -> None:
    assert range_settings(Stack()) == {"HISTORY_START": "2025-01", "RAW_LIMIT_DAYS": "31"}


AGGREGATE_LIMITS = ("HOURLY_LIMIT_DAYS", "DAILY_LIMIT_DAYS")


def test_api_receives_the_aggregate_limits() -> None:
    lowered = Stack()
    lowered.env |= {"HOURLY_LIMIT_DAYS": "7", "DAILY_LIMIT_DAYS": "30"}

    assert range_settings(lowered, AGGREGATE_LIMITS) == {
        "HOURLY_LIMIT_DAYS": "7",
        "DAILY_LIMIT_DAYS": "30",
    }
    assert range_settings(Stack(), AGGREGATE_LIMITS) == {
        "HOURLY_LIMIT_DAYS": "366",
        "DAILY_LIMIT_DAYS": "3653",
    }


DEFAULT_PASSWORD = "local-development-only"  # noqa: S105  # compose's documented local default


@pytest.mark.parametrize(
    ("given", "used"),
    [({"POSTGRES_PASSWORD": "Chosen123"}, "Chosen123"), ({}, DEFAULT_PASSWORD),
     ({"POSTGRES_PASSWORD": ""}, DEFAULT_PASSWORD)],
    ids=["set", "unset", "empty"],
)  # fmt: skip
def test_database_password_reaches_the_server_and_every_client(
    given: dict[str, str], used: str
) -> None:
    stack = Stack()
    # A `DATABASE_URL` left in the shell by another project must not redirect the migrations.
    stack.env |= given | {"DATABASE_URL": "postgresql+psycopg://other:other@elsewhere:5432/other"}

    services = json.loads(stack.compose("config", "--format", "json"))["services"]

    assert services["db"]["environment"]["POSTGRES_PASSWORD"] == used
    url = f"postgresql+psycopg://aemet_antarctic:{used}@db:5432/aemet_antarctic"
    clients = {"api", "migrate", "sync"}
    assert {name: services[name]["environment"]["DATABASE_URL"] for name in clients} == (
        dict.fromkeys(clients, url)
    )


def sync_settings(stack: Stack) -> dict[str, str | None]:
    """The settings compose gives the `sync` container, from the resolved config."""
    config = json.loads(stack.compose("config", "--format", "json"))
    environment = config["services"].get("sync", {}).get("environment", {})
    return {name: environment.get(name) for name in ("AEMET_API_KEY", "HISTORY_START")}


def test_sync_receives_the_key_and_history_from_the_environment() -> None:
    stack = Stack()
    stack.env |= {"AEMET_API_KEY": "compose-test-key-not-real", "HISTORY_START": "2025-10"}

    assert sync_settings(stack) == {
        "AEMET_API_KEY": "compose-test-key-not-real",
        "HISTORY_START": "2025-10",
    }


def test_sync_without_a_key_gets_an_empty_one_refused_at_startup() -> None:
    assert sync_settings(Stack()) == {"AEMET_API_KEY": "", "HISTORY_START": "2025-01"}


def test_plain_up_starts_every_service() -> None:
    services = json.loads(Stack().compose("config", "--format", "json"))["services"]

    assert set(services) == {"api", "migrate", "db", "sync"}


def wait_for_schedule(stack: Stack, within_seconds: float = 60) -> str:
    """The `sync` container's log once supercronic has taken over from the first run."""
    deadline = time.monotonic() + within_seconds
    while "read crontab" not in (log := stack.compose("logs", "--no-log-prefix", "sync")):
        assert time.monotonic() < deadline, f"supercronic never started:\n{log}"
        time.sleep(0.5)
    return log


def test_without_a_key_the_api_serves_and_the_schedule_waits(stack: Stack) -> None:
    response = wait_for_liveness(
        f"http://{stack.compose('port', 'api', '8000')}", within_seconds=30
    )
    log = wait_for_schedule(stack)

    assert response.status_code == 200
    assert "aemet_api_key" in log.split("read crontab")[0]  # the first run's refusal, then the wait
    assert "sync run ended" not in log  # refused before the run, so AEMET was never called
    assert stack.state("sync", "Status") == "running"


def test_schedule_runs_the_sync_hourly_as_the_app_user(stack: Stack) -> None:
    wait_for_schedule(stack)

    stack.compose("exec", "-T", "sync", "supercronic", "-test", "crontab")  # fails if refused
    crontab = stack.compose("exec", "-T", "sync", "cat", "crontab")
    jobs = [line for line in crontab.splitlines() if line and not line.startswith("#")]
    assert jobs == ["0 * * * * python -m aemet_antarctic.entrypoints.sync once"]
    owners = stack.compose(
        "exec", "-T", "sync", "sh", "-c", "stat -c %U /proc/$(pidof supercronic)"
    )  # fmt: skip
    assert owners == "app"


def test_stack_leaves_no_image_behind() -> None:
    with running(Stack()) as stack:
        assert stack.images() != ""

    assert stack.images() == ""


class FailingStack(Stack):
    """A stack that fails to start and to clean up; Docker is never called."""

    def start(self) -> None:
        raise AssertionError("stack start failed")

    def remove(self) -> None:
        raise AssertionError("stack removal failed")


def test_failed_start_reports_start_error_not_cleanup_error() -> None:
    with pytest.raises(AssertionError, match="stack start failed"), running(FailingStack()):
        pass


def test_image_build_cannot_reach_network(tmp_path: Path) -> None:
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.14-slim\n"
        "RUN python -c \"import socket; socket.create_connection(('192.0.2.1', 9), timeout=2)\"\n"
    )

    with pytest.raises(AssertionError, match=r"run \./scripts/prepare\.sh") as failure:
        build_offline(tmp_path, "aemet-antarctic-test-network-probe")

    assert "Network is unreachable" in str(failure.value)


class LivenessHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status": "ok"}')


def test_liveness_wait_ignores_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.invalid:3128")
    monkeypatch.setenv("NO_PROXY", "")
    with http.server.HTTPServer(("127.0.0.1", 0), LivenessHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            response = wait_for_liveness(f"http://127.0.0.1:{server.server_port}", 5)
        finally:
            server.shutdown()

    assert response.status_code == 200
