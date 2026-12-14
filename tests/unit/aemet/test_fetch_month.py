"""`fetch_month` makes AEMET's two requests and maps every answer to rows or a typed failure."""

import json
import logging
import threading
import traceback
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anyio
import httpx
import pytest

from aemet_antarctic.adapters.aemet import client as aemet_client
from aemet_antarctic.adapters.aemet.client import MonthFetch, fetch_month, new_client
from aemet_antarctic.adapters.aemet.errors import (
    AemetAuthError,
    AemetContractError,
    AemetError,
    AemetRateLimitedError,
    AemetUnavailableError,
)
from aemet_antarctic.core.observations import MonthWindow, Observation, StationId
from tests.unit.aemet.builders import body, fixture, row

KEY = "test-key-not-real"
DATOS = "https://opendata.aemet.es/opendata/sh/00000000"  # as in envelope_success.json
NOW = datetime(2026, 1, 15, 12, tzinfo=UTC)
JANUARY = MonthWindow.of(2026, 1)
BOTH = frozenset(StationId)
JCI = StationId.JUAN_CARLOS_I
GDC = StationId.GABRIEL_DE_CASTILLA

type Answer = httpx.Response | Callable[[httpx.Request], httpx.Response]


def envelope(estado: int = 200, datos: str | None = DATOS) -> bytes:
    body: dict[str, object] = {"descripcion": "probe", "estado": estado}
    if datos is not None:
        body["datos"] = datos
    return json.dumps(body).encode()


def ok(content: bytes, **headers: str) -> httpx.Response:
    return httpx.Response(200, content=content, headers=headers)


def timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def aemet(
    envelope_answer: Answer, download_answer: Answer | None = None
) -> tuple[list[httpx.Request], httpx.MockTransport]:
    """A fake AEMET: the envelope for the API path, the download for anything else."""
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        api = request.url.path.startswith("/opendata/api/")
        answer = envelope_answer if api else download_answer
        assert answer is not None, f"unexpected request to {request.url}"
        return answer(request) if callable(answer) else answer

    return requests, httpx.MockTransport(handle)


async def fetch(transport: httpx.MockTransport, window: MonthWindow = JANUARY) -> MonthFetch:
    async with new_client(transport) as client:
        return await fetch_month(client, KEY, window, BOTH, now=NOW)


@pytest.mark.anyio
async def test_requests_one_combined_month_and_sends_key_only_to_aemet() -> None:
    requests, transport = aemet(
        ok(fixture("envelope_success.json")), ok(fixture("download_89064_2026-01-10.json"))
    )

    await fetch(transport)

    assert len(requests) == 2
    envelope_request, download_request = requests
    assert str(envelope_request.url) == (
        "https://opendata.aemet.es/opendata/api/antartida/datos"
        "/fechaini/2026-01-01T00:00:00UTC/fechafin/2026-02-01T00:00:00UTC/estacion/89064,89070"
    )
    assert envelope_request.headers["api_key"] == KEY
    assert str(download_request.url) == DATOS
    assert all(KEY not in value for value in download_request.headers.values())


@pytest.mark.anyio
async def test_maps_recorded_month() -> None:
    _, transport = aemet(
        ok(fixture("envelope_success.json")),
        ok(fixture("download_89064_89070_2025-10-26.json")),
    )

    result = await fetch(transport, MonthWindow.of(2025, 10))

    observations = result.observations
    assert len(observations) == 302
    assert observations[0] == Observation(
        JCI, datetime(2025, 10, 25, 22, tzinfo=UTC), -2.0, 1006.5, 3.9
    )
    assert observations[150] == Observation(
        JCI, datetime(2025, 10, 26, 23, tzinfo=UTC), -0.6, 1006.6, 6.2
    )
    assert observations[151] == Observation(
        GDC, datetime(2025, 10, 25, 22, tzinfo=UTC), -2.2, 1007.0, 8.2
    )
    assert observations[-1] == Observation(
        GDC, datetime(2025, 10, 26, 23, tzinfo=UTC), -0.5, 1005.3, 19.3
    )
    assert all(o.observed_at.tzinfo is UTC for o in observations)
    assert list(observations) == sorted(observations, key=lambda o: (o.station_id, o.observed_at))
    assert result.names == {
        JCI: "JCI Estacion meteorologica",
        GDC: "GdC Estacion meteorologica",
    }
    assert result.empty == frozenset()


@pytest.mark.anyio
async def test_absent_station_is_empty() -> None:
    _, transport = aemet(
        ok(fixture("envelope_success.json")), ok(fixture("download_89064_2026-01-10.json"))
    )

    result = await fetch(transport)

    assert result.empty == {GDC}
    assert type(result.empty) is frozenset
    assert {o.station_id for o in result.observations} == {JCI}
    assert len(result.observations) == 145
    assert result.names == {JCI: "JCI Estacion meteorologica"}


@pytest.mark.anyio
async def test_station_whose_only_row_is_at_the_window_end_is_empty() -> None:
    download = body(
        row(fhora="2026-01-31T23:50:00Z"),
        row(station="89070", fhora="2026-02-01T00:00:00Z", nombre="GdC Estacion meteorologica"),
    )
    _, transport = aemet(ok(fixture("envelope_success.json")), ok(download))

    result = await fetch(transport)

    assert result.empty == {GDC}
    assert result.names == {JCI: "JCI Estacion meteorologica"}


@pytest.mark.anyio
async def test_decodes_iso_8859_15_whatever_the_header_says() -> None:
    download = body(row(nombre="Antártico €"))
    _, transport = aemet(
        ok(fixture("envelope_success.json")),
        ok(download, **{"content-type": "application/json; charset=utf-8"}),
    )

    result = await fetch(transport)

    assert result.names == {JCI: "Antártico €"}


@pytest.mark.anyio
async def test_no_data_envelope_is_empty() -> None:
    requests, transport = aemet(ok(fixture("envelope_404_no_data.json")))

    result = await fetch(transport)

    assert result == MonthFetch((), {}, BOTH, None)
    assert len(requests) == 1


@pytest.mark.anyio
async def test_success_reports_the_longest_wait_asked_for() -> None:
    _, transport = aemet(
        ok(fixture("envelope_success.json"), **{"Retry-After": "60"}),
        ok(fixture("download_89064_2026-01-10.json"), **{"Retry-After": "30"}),
    )

    result = await fetch(transport)

    assert len(result.observations) == 145
    assert result.retry_after == timedelta(seconds=60)


@pytest.mark.parametrize(
    ("envelope_answer", "download_answer", "error", "retry_after"),
    [
        pytest.param(httpx.Response(401), None, AemetAuthError, None, id="http-401"),
        pytest.param(ok(envelope(403, None)), None, AemetAuthError, None, id="estado-403"),
        pytest.param(
            httpx.Response(429, headers={"Retry-After": "120"}),
            None,
            AemetRateLimitedError,
            timedelta(seconds=120),
            id="http-429",
        ),
        pytest.param(
            ok(envelope(429, None), **{"Retry-After": "Thu, 15 Jan 2026 12:02:30 GMT"}),
            None,
            AemetRateLimitedError,
            timedelta(seconds=150),
            id="estado-429-date",
        ),
        pytest.param(
            ok(envelope(429, None), **{"Retry-After": "Thu, 15 Jan 2026 11:59:00 GMT"}),
            None,
            AemetRateLimitedError,
            None,
            id="estado-429-past-date",
        ),
        pytest.param(
            ok(envelope(429, None), **{"Retry-After": "soon"}),
            None,
            AemetRateLimitedError,
            None,
            id="estado-429-unreadable-wait",
        ),
        pytest.param(
            httpx.Response(429, headers={"Retry-After": "300000000000"}),
            None,
            AemetRateLimitedError,
            timedelta(seconds=300000000000),
            id="http-429-wait-past-the-calendar",
        ),
        pytest.param(
            httpx.Response(429, headers={"Retry-After": "9" * 30}),
            None,
            AemetRateLimitedError,
            timedelta(days=999999999, seconds=86399),  # the longest whole-second timedelta
            id="http-429-wait-past-timedelta",
        ),
        pytest.param(
            ok(envelope()),
            httpx.Response(429, headers={"Retry-After": "5"}),
            AemetRateLimitedError,
            timedelta(seconds=5),
            id="download-429",
        ),
        pytest.param(httpx.Response(503), None, AemetUnavailableError, None, id="http-503"),
        pytest.param(ok(envelope(500, None)), None, AemetUnavailableError, None, id="estado-500"),
        pytest.param(timeout, None, AemetUnavailableError, None, id="envelope-timeout"),
        pytest.param(ok(envelope()), timeout, AemetUnavailableError, None, id="download-timeout"),
        pytest.param(
            ok(envelope()), httpx.Response(403), AemetUnavailableError, None, id="download-403"
        ),
        pytest.param(
            httpx.Response(503, headers={"Retry-After": "3600"}),
            None,
            AemetUnavailableError,
            timedelta(hours=1),
            id="http-503-with-wait",
        ),
        pytest.param(
            ok(envelope(), **{"Retry-After": "60"}),
            timeout,
            AemetUnavailableError,
            timedelta(seconds=60),
            id="envelope-wait-then-download-timeout",
        ),
        pytest.param(
            ok(envelope(), **{"Retry-After": "60"}),
            httpx.Response(503),
            AemetUnavailableError,
            timedelta(seconds=60),
            id="envelope-wait-then-download-503",
        ),
        pytest.param(
            ok(envelope(), **{"Retry-After": "60"}),
            ok(b"{}"),
            AemetContractError,
            timedelta(seconds=60),
            id="envelope-wait-then-broken-download",
        ),
        pytest.param(
            ok(envelope()),
            ok(b"[" + b" " * 50 * 1024 * 1024 + b"]", **{"Retry-After": "30"}),
            AemetContractError,
            timedelta(seconds=30),
            id="oversized-download-with-wait",
        ),
    ],
)
@pytest.mark.anyio
async def test_maps_failures(
    envelope_answer: Answer,
    download_answer: Answer | None,
    error: type[AemetError],
    retry_after: timedelta | None,
) -> None:
    _, transport = aemet(envelope_answer, download_answer)

    with pytest.raises(AemetError) as raised:
        await fetch(transport)

    assert type(raised.value) is error
    assert raised.value.retry_after == retry_after


EVIL = "https://evil.example/opendata/sh/00000000"


@pytest.mark.parametrize(
    ("envelope_answer", "download_answer"),
    [
        pytest.param(ok(b"<html>busy</html>"), None, id="envelope-not-json"),
        pytest.param(ok(envelope(400, None)), None, id="estado-400"),
        pytest.param(httpx.Response(404), None, id="http-404"),
        pytest.param(ok(envelope(datos=None)), None, id="no-datos"),
        pytest.param(ok(envelope(datos="http://opendata.aemet.es/sh/1")), None, id="http-link"),
        pytest.param(ok(envelope(datos=EVIL)), None, id="other-host"),
        pytest.param(ok(envelope(datos="https://opendata.aemet.es:8443/sh/1")), None, id="port"),
        pytest.param(ok(envelope(datos="https://u:p@opendata.aemet.es/sh/1")), None, id="userinfo"),
        pytest.param(ok(envelope(datos="https://[::1/sh/1")), None, id="not-a-url"),
        pytest.param(
            ok(envelope()),
            httpx.Response(302, headers={"Location": EVIL}),
            id="redirect",
        ),
        pytest.param(ok(envelope()), ok(b"[" + b" " * 50 * 1024 * 1024 + b"]"), id="over-50-mib"),
        pytest.param(ok(envelope()), ok(b'{"estado": 200}'), id="download-not-a-list"),
    ],
)
@pytest.mark.anyio
async def test_rejects_broken_contract(
    envelope_answer: Answer,
    download_answer: Answer | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    requests, transport = aemet(envelope_answer, download_answer)

    with caplog.at_level(logging.DEBUG), pytest.raises(AemetContractError) as raised:
        await fetch(transport)

    assert {request.url.host for request in requests} == {"opendata.aemet.es"}
    for secret in (KEY, "/sh/"):
        assert secret not in str(raised.value)
        assert secret not in caplog.text


@pytest.mark.anyio
async def test_logs_no_key_or_signed_link(caplog: pytest.LogCaptureFixture) -> None:
    _, transport = aemet(
        ok(fixture("envelope_success.json")), ok(fixture("download_89064_2026-01-10.json"))
    )

    with caplog.at_level(logging.DEBUG):
        await fetch(transport)

    assert KEY not in caplog.text
    assert DATOS not in caplog.text


@pytest.mark.anyio
async def test_new_client_bounds_connect_and_read() -> None:
    async with new_client() as client:
        assert (client.timeout.connect, client.timeout.read) == (5.0, 30.0)


SIGNED = "https://opendata.aemet.es/opendata/sh/signature-not-real"


class _RedirectingAemet(BaseHTTPRequestHandler):
    """A local AEMET whose envelope points at a signed link that answers with a redirect."""

    def do_GET(self) -> None:
        if self.path.startswith("/opendata/api/"):
            body = envelope(datos=SIGNED)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(302)
            self.send_header("Location", SIGNED)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Silent: the test reads only the client's log records."""


class _ToLocalServer(httpx.AsyncBaseTransport):
    """Sends every request over a real connection to the local server, keeping its path."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._transport = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=self._port)
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self._transport.aclose()


@pytest.fixture
def local_aemet() -> Iterator[int]:
    with ThreadingHTTPServer(("127.0.0.1", 0), _RedirectingAemet) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield server.server_address[1]
        server.shutdown()
        thread.join()


@pytest.mark.anyio
async def test_debug_logs_of_a_real_connection_hold_no_key_or_signed_link(
    local_aemet: int, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG), pytest.raises(AemetContractError):
        async with new_client(_ToLocalServer(local_aemet)) as client:
            await fetch_month(client, KEY, JANUARY, BOTH, now=NOW)

    messages = [record.getMessage() for record in caplog.records]
    assert not [m for m in messages if KEY in m or "signature-not-real" in m]


async def trickle() -> AsyncIterator[bytes]:
    """A download that keeps sending a byte every 50 ms for 2 s, well inside the read timeout."""
    for _ in range(40):
        yield b" "
        await anyio.sleep(0.05)
    yield b"[]"


@pytest.mark.anyio
async def test_slow_download_runs_into_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aemet_client, "DEADLINE_SECONDS", 0.3)
    _, transport = aemet(
        ok(envelope(), **{"Retry-After": "60"}),
        httpx.Response(200, content=trickle(), headers={"Retry-After": "90"}),
    )

    with pytest.raises(AemetUnavailableError) as raised:
        await fetch(transport)

    assert raised.value.retry_after == timedelta(seconds=90)


@pytest.mark.anyio
async def test_malformed_key_is_rejected_before_any_request() -> None:
    requests, transport = aemet(ok(fixture("envelope_404_no_data.json")))

    with pytest.raises(AemetAuthError):
        async with new_client(transport) as client:
            await fetch_month(client, "synthetic-key-with-newline\n", JANUARY, BOTH, now=NOW)

    assert requests == []


@pytest.mark.anyio
async def test_empty_station_selection_is_refused_before_any_request() -> None:
    requests, transport = aemet(ok(fixture("envelope_success.json")))

    async with new_client(transport) as client:
        with pytest.raises(ValueError, match="at least one station"):
            await fetch_month(client, KEY, JANUARY, (), now=NOW)

    assert requests == []


@pytest.mark.anyio
async def test_transport_error_traceback_holds_no_key() -> None:
    def leak(request: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(f"Illegal header value {KEY!r}", request=request)

    _, transport = aemet(leak)

    with pytest.raises(AemetUnavailableError) as raised:
        await fetch(transport)

    assert KEY not in "".join(traceback.format_exception(raised.value))


@pytest.mark.anyio
async def test_body_of_a_failed_response_is_never_read() -> None:
    read: list[bytes] = []

    async def unread_body() -> AsyncIterator[bytes]:
        read.append(b"read")
        yield b"<html>busy</html>"

    _, transport = aemet(httpx.Response(503, content=unread_body()))

    with pytest.raises(AemetUnavailableError):
        await fetch(transport)

    assert read == []


AT_NOON = datetime(2026, 1, 10, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("observations", "names", "empty", "refusal"),
    [
        ((Observation(JCI, AT_NOON, 1.0, 2.0, 3.0),), {JCI: "JCI"}, frozenset({JCI}), "both empty"),
        ((), {GDC: "GdC"}, frozenset({JCI}), "a name is given for a station without rows"),
        ((), {}, frozenset({"89099"}), "supported StationId"),
        ((), {}, frozenset(), "no station"),
    ],
    ids=["empty and with rows", "name without rows", "unsupported station", "no station"],
)
def test_month_fetch_refuses_inconsistent_stations(
    observations: tuple[Observation, ...],
    names: dict[StationId, str],
    empty: frozenset[StationId],
    refusal: str,
) -> None:
    with pytest.raises(ValueError, match=refusal):
        MonthFetch(observations, names, empty, None)


def test_month_fetch_keeps_its_names_when_the_callers_dict_changes() -> None:
    names = {JCI: "JCI"}
    fetch = MonthFetch((Observation(JCI, AT_NOON, 1.0, 2.0, 3.0),), names, frozenset({GDC}), None)

    names[GDC] = "GdC"

    assert dict(fetch.names) == {JCI: "JCI"}
