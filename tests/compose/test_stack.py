"""The compose stack starts from a clean clone, with no `.env`, and serves liveness.

Needs Docker and the images `./scripts/prepare.sh` builds; without them it fails, never skips.
"""

import contextlib
import http.server
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.helpers import REPO

# Only what reaching the Docker daemon needs; none of the developer's settings for the app.
DOCKER_VARIABLES = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")
# The Dockerfile's `deps` stage, built and tagged by ./scripts/prepare.sh with the network.
DEPS_IMAGE = "aemet-antarctic-deps"


def docker_env() -> dict[str, str]:
    return {name: os.environ[name] for name in DOCKER_VARIABLES if name in os.environ}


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
        build_offline(REPO, f"{self.project}-api")  # the image compose expects for `api`
        self.compose("up", "--detach", "--no-build", timeout=300)

    def remove(self) -> None:
        """Remove the containers and volumes, then the image `start` built for the project."""
        self.compose("down", "--volumes", "--remove-orphans", timeout=120)
        subprocess.run(
            ["docker", "image", "rm", f"{self.project}-api"],
            capture_output=True,
            env=self.env,
            timeout=60,
            check=True,
        )

    def images(self) -> str:
        """The project's images (its built api image) still on the Docker host."""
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


def test_stack_serves_liveness(stack: Stack) -> None:
    host_port = stack.compose("port", "api", "8000")

    response = wait_for_liveness(f"http://{host_port}", within_seconds=30)

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert host_port.startswith("127.0.0.1:")
    assert stack.compose("exec", "-T", "api", "id", "-u") != "0"
    assert stack.compose("exec", "-T", "api", "find", "/app", "-name", "test_health.py") == ""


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
