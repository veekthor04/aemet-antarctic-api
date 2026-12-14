"""Fetch one UTC month from AEMET's two-step Antarctic endpoint: an envelope, then a download.

`new_client` lowers the `httpx` and `httpcore` loggers to WARNING for the whole process: httpx logs
every request URL at INFO and httpcore logs response headers (a redirect's `Location`) at DEBUG,
and the download URL is a signed link. It lives here so every process using the client gets it.
"""

import logging
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from types import MappingProxyType
from typing import Final, NoReturn

import anyio
import httpx

from aemet_antarctic.adapters.aemet.errors import (
    AemetAuthError,
    AemetContractError,
    AemetError,
    AemetRateLimitedError,
    AemetUnavailableError,
)
from aemet_antarctic.adapters.aemet.payload import parse_download, parse_envelope
from aemet_antarctic.core.observations import MonthWindow, Observation, StationId

AEMET_HOST: Final = "opendata.aemet.es"
ENVELOPE_URL: Final = f"https://{AEMET_HOST}/opendata/api/antartida/datos"
AEMET_TIME: Final = "%Y-%m-%dT%H:%M:%SUTC"
TIMEOUT: Final = httpx.Timeout(30.0, connect=5.0)
MAX_ENVELOPE_BYTES: Final = 64 * 1024
MAX_DOWNLOAD_BYTES: Final = 50 * 1024 * 1024  # about ten times the largest month seen
HEADER_VALUE: Final = re.compile(r"[!-~]+")
LONGEST_SECONDS: Final = timedelta.max // timedelta(seconds=1)
DEADLINE_SECONDS: Final = 120.0  # the whole call; about 100 times a full month's download


@dataclass(frozen=True, slots=True)
class MonthFetch:
    """One month's answer: rows, names of stations with rows, stations without, and AEMET's wait."""

    observations: tuple[Observation, ...]
    names: Mapping[StationId, str]
    empty: frozenset[StationId]
    retry_after: timedelta | None

    def __post_init__(self) -> None:
        # A read-only copy: the caller's dict could change after the checks below.
        object.__setattr__(self, "names", MappingProxyType(dict(self.names)))
        with_rows = {o.station_id for o in self.observations}
        if with_rows & self.empty:
            raise ValueError("a station is both empty and with rows")
        if not self.names.keys() <= with_rows:
            raise ValueError("a name is given for a station without rows")
        if not all(isinstance(station, StationId) for station in self.stations):
            raise ValueError("every station must be a supported StationId")
        if not self.stations:
            raise ValueError("the fetch covers no station")

    @property
    def stations(self) -> frozenset[StationId]:
        """Every station the fetch answers for, with rows or checked and empty."""
        return frozenset(o.station_id for o in self.observations) | self.empty


def new_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The process's one AEMET client, with explicit timeouts; it never follows redirects."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, transport=transport)


async def fetch_month(
    client: httpx.AsyncClient,
    api_key: str,
    window: MonthWindow,
    stations: Collection[StationId],
    *,
    now: datetime,
) -> MonthFetch:
    """Fetch `window` for `stations` in one combined request, or raise an `AemetError`.

    `now` is the caller's aware UTC time, used only to turn an HTTP-date `Retry-After` into a wait.
    A requested station absent from a successful answer is reported as empty.
    """
    if not stations:  # refused before any request, which would spend a quota slot
        raise ValueError("fetch_month needs at least one station")
    if not HEADER_VALUE.fullmatch(api_key):  # httpx would quote a bad value, key and all
        raise AemetAuthError("the API key is not a valid header value (visible ASCII only)")
    ids = ",".join(station for station in StationId if station in stations)
    url = (
        f"{ENVELOPE_URL}/fechaini/{window.start:{AEMET_TIME}}"
        f"/fechafin/{window.end:{AEMET_TIME}}/estacion/{ids}"
    )
    waits: list[timedelta] = []
    try:
        with anyio.fail_after(DEADLINE_SECONDS):
            response, body = await _get(
                client, url, {"api_key": api_key}, MAX_ENVELOPE_BYTES, "envelope", now, waits
            )
            if response.status_code != httpx.codes.OK:
                _raise_for(response.status_code, "envelope HTTP status")
            envelope = parse_envelope(body)
            if envelope.estado == httpx.codes.NOT_FOUND:  # AEMET's "no data for these criteria"
                return MonthFetch((), {}, frozenset(stations), _longest(waits))
            if envelope.estado != httpx.codes.OK:
                _raise_for(envelope.estado, "envelope estado")

            download_url = _download_url(envelope.datos)
            response, body = await _get(
                client, download_url, {}, MAX_DOWNLOAD_BYTES, "download", now, waits
            )
            if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
                raise AemetRateLimitedError("AEMET rate limited the download")
            if response.is_redirect:
                raise AemetContractError("AEMET redirected the download")
            if response.status_code != httpx.codes.OK:
                raise AemetUnavailableError(f"AEMET download answered HTTP {response.status_code}")
            observations, names = parse_download(body, window, stations)
    except TimeoutError:
        message = f"AEMET did not finish within {DEADLINE_SECONDS:.0f} s"
        raise AemetUnavailableError(message, _longest(waits)) from None
    except AemetError as error:
        # Every failure carries the longest wait read so far, so the sync obeys it either way.
        error.retry_after = _longest(waits)
        raise
    return MonthFetch(observations, names, frozenset(stations).difference(names), _longest(waits))


async def _get(
    client: httpx.AsyncClient,
    url: str | httpx.URL,
    headers: dict[str, str],
    limit: int,
    what: str,
    now: datetime,
    waits: list[timedelta],
) -> tuple[httpx.Response, bytes]:
    """GET `url`, reading the body only on a 200, up to `limit` bytes.

    The response's `Retry-After` goes into `waits` as soon as its headers arrive, so it survives
    any failure that follows.
    """
    try:
        async with client.stream("GET", url, headers=headers) as response:
            if (wait := _retry_after(response, now)) is not None:
                waits.append(wait)
            body = bytearray()
            if response.status_code == httpx.codes.OK:
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise AemetContractError(f"AEMET {what} is larger than {limit} bytes")
            return response, bytes(body)
    except httpx.RequestError as error:
        # Not chained: httpx messages can quote request data, the key included.
        raise AemetUnavailableError(f"AEMET {what} failed: {type(error).__name__}") from None


def _raise_for(status: int, what: str) -> NoReturn:
    """Map a failed HTTP status or `estado` to its typed error."""
    if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
        raise AemetAuthError(f"AEMET rejected the API key ({what} {status})")
    if status == httpx.codes.TOO_MANY_REQUESTS:
        raise AemetRateLimitedError(f"AEMET rate limited the request ({what} {status})")
    if status >= httpx.codes.INTERNAL_SERVER_ERROR:
        raise AemetUnavailableError(f"AEMET failed ({what} {status})")
    raise AemetContractError(f"AEMET answered an unexpected {what} {status}")


def _longest(waits: list[timedelta]) -> timedelta | None:
    return max(waits, default=None)


def _download_url(datos: str | None) -> httpx.URL:
    """The envelope's data link, only if it is https on AEMET's host; the link is never shown."""
    if datos is None:
        raise AemetContractError("envelope datos: missing")
    try:
        url = httpx.URL(datos)
    except httpx.InvalidURL:
        raise AemetContractError("envelope datos: not a URL") from None
    if (
        url.scheme != "https"
        or url.host != AEMET_HOST
        or url.port not in (None, 443)
        or url.userinfo
    ):
        raise AemetContractError(f"envelope datos: not an https link on {AEMET_HOST}")
    return url


def _retry_after(response: httpx.Response, now: datetime) -> timedelta | None:
    """The wait a `Retry-After` header asks for, in seconds or as an HTTP-date; past means none."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        wait = (
            # Too long for a timedelta is still a (very) long wait, not an unreadable one.
            timedelta(seconds=min(int(value), LONGEST_SECONDS))
            if value.isdigit()
            else parsedate_to_datetime(value) - now
        )
    except TypeError, ValueError, OverflowError:  # unreadable: RFC 9110 lets us ignore it
        return None
    return wait if wait > timedelta(0) else None
