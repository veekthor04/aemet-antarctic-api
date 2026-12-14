"""Test harness: network only to localhost, no skips, a server time zone fixture, Hypothesis.

Child pytest runs load this module with `-p tests.conftest` to get the same guards. The opt-in
live run (`-m live`) is the one run allowed past localhost.
"""

import ipaddress
import socket
import sys
import time
import zoneinfo
from collections.abc import Callable, Generator, Iterator
from typing import Any

import pytest
from hypothesis import settings

settings.register_profile("repository", deadline=None, print_blob=True)
settings.load_profile("repository")


class NetworkAccessBlockedError(RuntimeError):
    """A test reached for a host other than localhost."""


def _refuse_unless_local(host: object, action: str) -> None:
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    if host == "localhost":
        return
    try:
        if isinstance(host, str) and ipaddress.ip_address(host.split("%")[0]).is_loopback:
            return
    except ValueError:  # a name other than localhost
        pass
    raise NetworkAccessBlockedError(f"blocked {action}: tests reach only localhost")


def _is_internet_socket(sock: socket.socket) -> bool:
    return sock.family in (socket.AF_INET, socket.AF_INET6)


def _guard_network(event: str, args: tuple[Any, ...]) -> None:
    """Refuse every socket audit event that would reach or name a host other than localhost.

    The other socket.* events (__new__, bind, gethostname, sethostname, getservbyname,
    getservbyport) stay on this machine.
    """
    match event, args:
        case (("socket.connect" | "socket.sendto" | "socket.sendmsg"), (sock, address)):
            if address is not None and _is_internet_socket(sock):
                action = "connection to" if event == "socket.connect" else "send to"
                _refuse_unless_local(address[0], f"{action} {address!r}")
        case (("socket.getaddrinfo"), (host, *_)) if host is not None:  # None: wildcard address
            _refuse_unless_local(host, f"name lookup of {host!r}")
        case (("socket.gethostbyname" | "socket.gethostbyaddr"), (host,)):
            _refuse_unless_local(host, f"name lookup of {host!r}")
        case "socket.getnameinfo", (address,):
            _refuse_unless_local(address[0], f"name lookup of {address!r}")


def pytest_configure(config: pytest.Config) -> None:
    """Guard the network for the whole run, collection included, except the opt-in live run.

    An audit hook can't be removed, so it is installed once per process and stays for its life.
    """
    if config.option.markexpr != "live":
        sys.addaudithook(_guard_network)


def _fail_if_skipped[R: (pytest.TestReport, pytest.CollectReport)](report: R) -> R:
    if report.skipped:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome = "failed"
        report.longrepr = f"skipped tests fail the run: {str(reason).removeprefix('Skipped: ')}"
    return report


def _fail_if_expected_to_fail(report: pytest.TestReport) -> pytest.TestReport:
    # pytest counts a report carrying `wasxfail` as xfailed or xpassed, never as failed,
    # so the attribute goes too, whether the test failed or passed and however strict.
    if hasattr(report, "wasxfail"):
        reason = report.wasxfail
        del report.wasxfail
        report.outcome = "failed"
        report.longrepr = f"expected failures fail the run: {reason}"
    return report


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport() -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Turn a skipped, xfailed or xpassed test into a failure."""
    return _fail_if_skipped(_fail_if_expected_to_fail((yield)))


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report() -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    """Turn a module skipped at collection into a collection error."""
    return _fail_if_skipped((yield))


@pytest.fixture
def server_tz() -> Iterator[Callable[[str], None]]:
    """Set the process time zone (`TZ`, then `time.tzset()`) for one test; restored afterwards."""
    with pytest.MonkeyPatch.context() as patch:

        def set_zone(name: str) -> None:
            zoneinfo.ZoneInfo(name)  # an unknown name would silently mean UTC
            patch.setenv("TZ", name)
            time.tzset()

        yield set_zone
    time.tzset()


@pytest.fixture(params=["UTC", "Pacific/Auckland"])
def every_server_zone(request: pytest.FixtureRequest, server_tz: Callable[[str], None]) -> None:
    """Run the test once per server time zone; a module opts in with `usefixtures`."""
    server_tz(request.param)
