"""The test harness fails a run that reaches the network, skips a test or warns."""

from pathlib import Path

import pytest

from tests.helpers import run_child_pytest

OUTSIDE_CONNECTION = """
import socket

def test_probe() -> None:
    with socket.socket() as sock:
        sock.settimeout(1)
        sock.connect(("192.0.2.1", 80))
"""

OUTSIDE_LOOKUP = """
import socket

def test_probe() -> None:
    socket.getaddrinfo("example.com", 443)
"""

HOST_BY_NAME = """
import socket

def test_probe() -> None:
    socket.gethostbyname("example.com")
"""

HOST_BY_NAME_EX = """
import socket

def test_probe() -> None:
    socket.gethostbyname_ex("example.com")
"""

HOST_BY_ADDRESS = """
import socket

def test_probe() -> None:
    socket.gethostbyaddr("192.0.2.1")
"""

DATAGRAM = """
import socket

def test_probe() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"probe", ("192.0.2.1", 9))
"""

# Numeric flags: even unguarded, this probe sends nothing; the guard must still refuse it.
NAME_INFO = """
import socket

def test_probe() -> None:
    socket.getnameinfo(("192.0.2.1", 9), socket.NI_NUMERICHOST | socket.NI_NUMERICSERV)
"""

MESSAGE = """
import socket

def test_probe() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendmsg([b"probe"], [], 0, ("192.0.2.1", 9))
"""

SKIP_MARK = """
import pytest

@pytest.mark.skip(reason="probe")
def test_probe() -> None:
    pass
"""

XFAIL = """
import pytest

@pytest.mark.xfail(reason="probe")
def test_probe() -> None:
    assert sum([1, 1]) == 3
"""

XPASS = """
import pytest

@pytest.mark.xfail(reason="probe", strict=False)
def test_probe() -> None:
    pass
"""

STRICT_XPASS = """
import pytest

@pytest.mark.xfail(reason="probe", strict=True)
def test_probe() -> None:
    pass
"""

MODULE_SKIP = """
import pytest

pytest.skip("probe", allow_module_level=True)

def test_probe() -> None:
    pass
"""

DEPRECATION = """
import warnings

def test_probe() -> None:
    warnings.warn("probe", DeprecationWarning, stacklevel=1)
"""

LOCALHOST = """
import socket

def test_probe() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        socket.create_connection(("localhost", port), timeout=1).close()
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
"""


@pytest.mark.parametrize(
    ("source", "cause"),
    [
        pytest.param(OUTSIDE_CONNECTION, "blocked connection to ('192.0.2.1', 80)", id="connect"),
        pytest.param(OUTSIDE_LOOKUP, "blocked name lookup of 'example.com'", id="lookup"),
        pytest.param(HOST_BY_NAME, "blocked name lookup of 'example.com'", id="gethostbyname"),
        pytest.param(
            HOST_BY_NAME_EX, "blocked name lookup of 'example.com'", id="gethostbyname-ex"
        ),
        pytest.param(HOST_BY_ADDRESS, "blocked name lookup of '192.0.2.1'", id="gethostbyaddr"),
        pytest.param(DATAGRAM, "blocked send to ('192.0.2.1', 9)", id="sendto"),
        pytest.param(NAME_INFO, "blocked name lookup of ('192.0.2.1', 9)", id="getnameinfo"),
        pytest.param(MESSAGE, "blocked send to ('192.0.2.1', 9)", id="sendmsg"),
        pytest.param(SKIP_MARK, "skipped tests fail the run: probe", id="skip-mark"),
        pytest.param(XFAIL, "expected failures fail the run: probe", id="xfail"),
        pytest.param(XPASS, "expected failures fail the run: probe", id="xpass"),
        pytest.param(STRICT_XPASS, "[XPASS(strict)] probe", id="strict-xpass"),
        pytest.param(MODULE_SKIP, "skipped tests fail the run: probe", id="module-skip"),
        pytest.param(DEPRECATION, "DeprecationWarning: probe", id="deprecation"),
    ],
)
def test_child_run_fails_naming_its_cause(source: str, cause: str, tmp_path: Path) -> None:
    result = run_child_pytest(source, tmp_path)

    assert result.returncode != 0
    assert cause in result.stdout


def test_child_run_may_reach_localhost(tmp_path: Path) -> None:
    result = run_child_pytest(LOCALHOST, tmp_path)

    assert result.returncode == 0, result.stdout


# A numeric lookup never leaves this machine, yet the guard refuses it: a probe for the guard.
LIVE = """
import socket

import pytest

@pytest.mark.live
def test_probe() -> None:
    socket.getaddrinfo("192.0.2.1", 443, flags=socket.AI_NUMERICHOST)
"""


def test_child_run_deselects_live_tests(tmp_path: Path) -> None:
    result = run_child_pytest(LIVE, tmp_path)

    assert "1 deselected" in result.stdout
    assert "skipped" not in result.stdout


def test_live_run_may_reach_the_network(tmp_path: Path) -> None:
    result = run_child_pytest(LIVE, tmp_path, "-m", "live")

    assert result.returncode == 0, result.stdout


LIBPQ_ENVIRONMENT = """
import os

def test_probe() -> None:
    assert [name for name in os.environ if name.startswith("PG")] == []
"""


def test_run_ignores_the_shells_libpq_variables(tmp_path: Path) -> None:
    result = run_child_pytest(
        LIBPQ_ENVIRONMENT,
        tmp_path,
        env={"PGOPTIONS": "-c timezone=Asia/Tokyo", "PGHOST": "elsewhere.invalid"},
    )

    assert result.returncode == 0, result.stdout


API_SETTINGS = """
from datetime import date

from tests.helpers import api_settings

def test_probe() -> None:
    settings = api_settings("postgresql+psycopg://test:test@127.0.0.1/store")
    assert (settings.history_start, settings.raw_limit_days) == (date(2025, 1, 1), 31)
    assert settings.log_level == "INFO"
"""


def test_api_test_settings_ignore_the_shell(tmp_path: Path) -> None:
    result = run_child_pytest(
        API_SETTINGS,
        tmp_path,
        env={"RAW_LIMIT_DAYS": "7", "HISTORY_START": "2030-01", "LOG_LEVEL": "DEBUG"},
    )

    assert result.returncode == 0, result.stdout
