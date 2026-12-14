"""`GET /v1/measurements` answers raw values from PostgreSQL, in Madrid time, or a problem.

Expected instants and values are written by hand from the brief and the recorded October 2025
download (`tests/fixtures/aemet/download_89064_89070_2025-10-26.json`).
"""

import dataclasses
import json
import re
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import RowMapping, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.aemet.payload import parse_download
from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.models import ObservationRow, Station, StationMonth
from aemet_antarctic.adapters.db.reads import read_observations
from aemet_antarctic.adapters.db.store import save_month
from aemet_antarctic.core.local_time import TimeRange
from aemet_antarctic.core.observations import Field, MonthWindow, Observation, StationId
from aemet_antarctic.entrypoints.api import measurements
from aemet_antarctic.entrypoints.api.app import create_app
from aemet_antarctic.entrypoints.api.dependencies import get_now
from tests.helpers import Postgres, api_settings, migrated_database
from tests.unit.aemet.builders import fixture

pytestmark = pytest.mark.anyio

JCI = StationId.JUAN_CARLOS_I
GDC = StationId.GABRIEL_DE_CASTILLA
SEPTEMBER = MonthWindow.of(2025, 9)
OCTOBER = MonthWindow.of(2025, 10)
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
PATH = "/v1/measurements"
# 02:00+02:00 to 03:00+01:00 on 2025-10-26: the repeated hour, both times (00:00Z to 02:00Z).
REPEATED_HOUR = "start=2025-10-26T02:00:00%2B02:00&end=2025-10-26T03:00:00%2B01:00"
DAY = "start=2025-10-26T00:00:00Z&end=2025-10-27T00:00:00Z"
JCI_NAME = "JCI Estacion meteorologica"
GDC_NAME = "GdC Estacion meteorologica"
LABELS = [f"2025-10-26T02:{minute}0:00+02:00" for minute in range(6)] + [
    f"2025-10-26T02:{minute}0:00+01:00" for minute in range(6)
]
# (temperature, pressure, wind_speed) at 00:00Z to 01:50Z, as recorded.
JCI_VALUES = [
    (-2.3, 1007.3, 3.0), (-2.2, 1007.4, 3.0), (-2.2, 1007.4, 3.0), (-2.2, 1007.4, 3.2),
    (-2.3, 1007.5, 2.9), (-2.3, 1007.5, 2.2), (-2.3, 1007.6, 2.0), (-2.3, 1007.5, 3.5),
    (-2.3, 1007.5, 3.1), (-2.3, 1007.5, 4.6), (-2.3, 1007.6, 4.5), (-2.4, 1007.6, 3.6),
]  # fmt: skip
GDC_VALUES = [
    (-2.4, 1007.3, 11.0), (-2.5, 1007.1, 12.1), (-2.5, 1007.3, 11.6), (-2.3, 1007.3, 11.6),
    (-2.3, 1007.2, 12.3), (-2.3, 1007.1, 13.1), (-2.3, 1007.1, 13.2), (-2.3, 1007.0, 13.4),
    (-2.3, 1007.1, 11.9), (-2.3, 1007.2, 12.0), (-2.4, 1007.2, 12.5), (-2.5, 1007.1, 13.1),
]  # fmt: skip


def rows(values: list[tuple[float, float, float]]) -> list[dict[str, Any]]:
    return [
        {"datetime": label, "temperature": t, "pressure": p, "wind_speed": w}
        for label, (t, p, w) in zip(LABELS, values, strict=True)
    ]


REPEATED_HOUR_BODY = {
    "aggregation": "none",
    "start": "2025-10-26T02:00:00+02:00",
    "end": "2025-10-26T03:00:00+01:00",
    "fields": ["temperature", "pressure", "wind_speed"],
    "results": [
        {"station_id": "89070", "station": GDC_NAME, "data": rows(GDC_VALUES)},
        {"station_id": "89064", "station": JCI_NAME, "data": rows(JCI_VALUES)},
    ],
}


def recorded_october() -> MonthFetch:
    observations, names = parse_download(
        fixture("download_89064_89070_2025-10-26.json"), OCTOBER, set(StationId)
    )
    return MonthFetch(observations, names, frozenset(), None)


def reading(text: str, station: StationId = JCI) -> Observation:
    return Observation(station, datetime.fromisoformat(text), 1.0, 950.0, 3.0)


async def save(
    engine: AsyncEngine,
    fetch: MonthFetch,
    window: MonthWindow = OCTOBER,
    checked_until: datetime | None = None,
) -> None:
    """Commit a month and its coverage, checked to the window's end unless told otherwise."""
    async with engine.begin() as conn:
        await save_month(conn, window, fetch, checked_until=checked_until or window.end, now=NOW)


@pytest.fixture(scope="module")
def api_database(postgres: Postgres) -> str:
    return migrated_database(postgres, "api")


@pytest.fixture
async def store(api_database: str) -> AsyncIterator[AsyncEngine]:
    """The API's database, emptied of every reading, name and ledger row first."""
    engine = new_engine(api_database)
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(ObservationRow))
            await conn.execute(delete(StationMonth))
            await conn.execute(update(Station).values(name=None))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def app(api_database: str) -> FastAPI:
    """The app with `now` fixed and history from 2025-01."""
    app = create_app(api_settings(api_database))
    app.dependency_overrides[get_now] = lambda: NOW
    return app


@pytest.fixture
async def client(store: AsyncEngine, app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client for the app, its lifespan running."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
            trust_env=False,
        ) as client,
    ):
        yield client


def window(station_id: str, start: str, end: str) -> dict[str, str]:
    return {"station_id": station_id, "start": start, "end": end}


def problem(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    """The problem body, after checking its status, media type and code."""
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert (body["status"], body["code"], body["type"]) == (status, code, "about:blank")
    assert body["title"] == {422: "Unprocessable Content", 503: "Service Unavailable"}[status]
    return body


async def test_raw_rows_cross_the_repeated_hour_in_madrid_time(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    await save(store, recorded_october())

    response = await client.get(f"{PATH}?station=89070&station=89064&{REPEATED_HOUR}")

    assert response.status_code == 200, response.text
    assert response.json() == REPEATED_HOUR_BODY


async def test_only_requested_fields_and_nulls_are_returned(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    fetch = recorded_october()
    blank = datetime(2025, 10, 26, 0, 10, tzinfo=UTC)
    observations = tuple(
        dataclasses.replace(o, temperature=None, pressure=None, wind_speed=None)
        if (o.station_id, o.observed_at) == (JCI, blank)
        else o
        for o in fetch.observations
    )
    await save(store, dataclasses.replace(fetch, observations=observations))

    chosen = await client.get(
        f"{PATH}?station=89064&{REPEATED_HOUR}&fields=wind_speed,temperature,wind_speed"
    )
    every = await client.get(f"{PATH}?station=89064&{REPEATED_HOUR}")

    assert chosen.json()["fields"] == ["wind_speed", "temperature"]
    first, second = chosen.json()["results"][0]["data"][:2]
    assert list(first.items()) == [
        ("datetime", "2025-10-26T02:00:00+02:00"),
        ("wind_speed", 3.0),
        ("temperature", -2.3),
    ]
    assert second == {
        "datetime": "2025-10-26T02:10:00+02:00",
        "wind_speed": None,
        "temperature": None,
    }
    assert every.json()["fields"] == ["temperature", "pressure", "wind_speed"]
    assert list(every.json()["results"][0]["data"][1].items()) == [
        ("datetime", "2025-10-26T02:10:00+02:00"),
        ("temperature", None),
        ("pressure", None),
        ("wind_speed", None),
    ]
    assert len(every.json()["results"][0]["data"]) == 12


@pytest.mark.parametrize(
    ("stations", "expected"),
    [
        ("station=juan carlos i, 89070", ["89064", "89070"]),
        ("station=GABRIEL DE CASTILLA&station=89064", ["89070", "89064"]),
        ("station=89064,89064", ["89064"]),
    ],
)
async def test_stations_by_id_or_name_in_any_case(
    client: httpx.AsyncClient, store: AsyncEngine, stations: str, expected: list[str]
) -> None:
    await save(store, recorded_october())

    response = await client.get(f"{PATH}?{stations}&{REPEATED_HOUR}")

    assert response.status_code == 200, response.text
    assert [result["station_id"] for result in response.json()["results"]] == expected


@pytest.mark.parametrize(
    "stations", ["station=89999&", "station=&", "station=89064,&", ""], ids=repr
)
async def test_unknown_empty_or_missing_station_is_invalid(
    client: httpx.AsyncClient, stations: str
) -> None:
    response = await client.get(f"{PATH}?{stations}{REPEATED_HOUR}")

    assert problem(response, 422, "invalid_input")["detail"].startswith("station: ")


async def test_naive_time_is_madrid_local_time(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    await save(store, recorded_october())

    response = await client.get(
        f"{PATH}?station=89064&start=2025-10-26T01:00:00&end=2025-10-26T01:10:00Z"
    )

    assert response.status_code == 200, response.text
    assert response.json()["start"] == "2025-10-26T01:00:00+02:00"
    # 2025-10-25T23:00:00Z, the first recorded row in range.
    assert response.json()["results"][0]["data"][0]["datetime"] == "2025-10-26T01:00:00+02:00"
    assert response.json()["results"][0]["data"][0]["temperature"] == -2.2


START_AND_END = "start=2025-10-26T00:00:00Z&end=2025-10-26T01:00:00Z"


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        (
            "start=2025-10-26T02:30:00&end=2025-10-26T04:00:00Z",
            "start: 2025-10-26T02:30:00 happens twice in Europe/Madrid: give an explicit offset,"
            " +02:00 or +01:00",
        ),
        (
            "start=2025-03-30T02:30:00&end=2025-03-30T04:00:00Z",
            "start: 2025-03-30T02:30:00 does not exist in Europe/Madrid: it falls in the spring"
            " gap, when clocks go forward",
        ),
        (
            "start=2025-10-26T02:00:00%2B01:00&end=2025-10-26T01:00:00Z",
            "end: 2025-10-26T02:00:00+01:00 does not follow start 2025-10-26T02:00:00+01:00",
        ),
        (
            "start=0001-01-01T00:30:00Z&end=0001-01-01T00:10:00Z",
            # Madrid's local mean time (-00:14:44) puts 00:10Z before year 1; 00:30Z fits.
            "end: 0001-01-01T00:10:00Z is out of range",
        ),
        (
            "start=9999-12-31T23:59:00Z&end=9999-12-31T23:30:00Z",
            "start: 9999-12-31T23:59:00Z is out of range",
        ),
        ("start=2025-10-26T01:00&end=2025-10-26T04:00:00Z", "start: expected YYYY-MM-DD"),
        ("start=0001-01-01T00:00:00%2B01:00&end=2025-10-26T04:00:00Z", "start: 0001-01-01"),
        (f"{START_AND_END}&aggregation=hourly", "aggregation: "),
        (f"{START_AND_END}&fields=humidity", "fields: "),
        (f"{START_AND_END}&fields=Temperature", "fields: "),
        (f"{START_AND_END}&fields=", "fields: an entry is empty"),
        (f"{START_AND_END}&feilds=temperature", "feilds: unknown parameter"),
        ("start=2025-10-26T02:30:00.5Z&end=2025-10-26T04:00:00Z", "start: expected YYYY-MM-DD"),
        ("start=2025-10-26 02:30:00Z&end=2025-10-26T04:00:00Z", "start: expected YYYY-MM-DD"),
        ("start=20251026T023000&end=2025-10-26T04:00:00Z", "start: expected YYYY-MM-DD"),
        ("start=2025-10-26&end=2025-10-26T04:00:00Z", "start: expected YYYY-MM-DD"),
        ("start=1761444000&end=2025-10-26T04:00:00Z", "start: expected YYYY-MM-DD"),
        ("start=2025-10-26T02:00:00%2B01:60&end=2025-10-26T04:00:00Z", "start: "),
        ("start=2025-10-26T02:00:00%2B24:00&end=2025-10-27T04:00:00Z", "start: "),
        ("start=2025-10-26T02:00:00-99:00&end=2025-10-27T04:00:00Z", "start: "),
        ("start=2025-10-25T24:00:00Z&end=2025-10-27T04:00:00Z", "start: "),
        (
            "start=2025-10-26T02:00:00+02:00&end=2025-10-26T04:00:00Z",
            "start: encode the '+' of an offset as %2B",
        ),
        ("start=2025-10-26T00:00:00Z", "end: Field required"),
        (f"{START_AND_END}&start=2025-10-26T00:30:00Z", "start: given more than once"),
        (f"{START_AND_END}&end=2025-10-26T00:30:00Z", "end: given more than once"),
        (
            f"{START_AND_END}&aggregation=hourly&aggregation=none",
            "aggregation: given more than once",
        ),
    ],
    ids=[
        "ambiguous", "spring gap", "empty", "year one empty", "year 9999 empty", "no seconds",
        "year one", "hourly", "unknown field",
        "field case", "empty fields", "unknown parameter", "fraction", "space", "basic form",
        "date only", "unix", "offset minute 60", "offset hour 24", "offset hour 99", "hour 24",
        "unencoded plus", "no end", "start twice", "end twice",
        "aggregation twice",
    ],
)  # fmt: skip
async def test_time_and_parameter_errors_are_422_problems(
    client: httpx.AsyncClient, query: str, detail: str
) -> None:
    response = await client.get(f"{PATH}?station=89064&{query}")

    assert detail in problem(response, 422, "invalid_input")["detail"]


@pytest.mark.parametrize(
    "query",
    [
        "start=2024-12-31T23:59:59Z&end=2025-01-01T01:00:00Z",
        "start=2026-12-14T11:00:00Z&end=2026-12-14T12:00:01Z",
        "start=2025-03-01T00:00:00Z&end=2025-04-01T00:00:01Z",
    ],
    ids=["before history", "after now", "over 31 days"],
)
async def test_ranges_outside_the_supported_bounds_are_refused(
    client: httpx.AsyncClient, query: str
) -> None:
    response = await client.get(f"{PATH}?station=89064&{query}")

    assert problem(response, 422, "unsupported_range")["supported"] == {
        "start": "2025-01-01T01:00:00+01:00",
        "end": "2026-12-14T13:00:00+01:00",
    }


async def test_a_range_of_exactly_the_limit_passes_the_bounds(client: httpx.AsyncClient) -> None:
    response = await client.get(
        f"{PATH}?station=89064&start=2025-03-01T00:00:00Z&end=2025-04-01T00:00:00Z"
    )

    problem(response, 503, "data_not_ready")  # past the bounds check, to coverage


async def test_unknown_acquisition_is_data_not_ready(
    client: httpx.AsyncClient, store: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = recorded_october()
    cutoff = datetime(2025, 10, 26, 12, 0, tzinfo=UTC)
    jci_morning = tuple(
        o for o in fetch.observations if o.station_id == JCI and o.observed_at < cutoff
    )
    await save(
        store, MonthFetch(jci_morning, {JCI: JCI_NAME}, frozenset(), None), checked_until=cutoff
    )
    reads: list[StationId] = []

    async def recording_read(
        conn: AsyncConnection, station: StationId, time_range: TimeRange, fields: Sequence[Field]
    ) -> Sequence[RowMapping]:
        reads.append(station)
        return []

    monkeypatch.setattr(measurements, "read_observations", recording_read)

    response = await client.get(
        f"{PATH}?station=89064,89070&start=2025-10-26T00:00:00Z&end=2025-10-26T14:00:00Z"
    )

    assert problem(response, 503, "data_not_ready")["windows"] == [
        window("89064", "2025-10-26T13:00:00+01:00", "2025-10-26T15:00:00+01:00"),
        window("89070", "2025-10-26T02:00:00+02:00", "2025-10-26T15:00:00+01:00"),
    ]
    assert "retry-after" not in response.headers
    assert reads == []


async def test_acquired_morning_is_served(client: httpx.AsyncClient, store: AsyncEngine) -> None:
    fetch = recorded_october()
    cutoff = datetime(2025, 10, 26, 12, 0, tzinfo=UTC)
    morning = tuple(o for o in fetch.observations if o.observed_at < cutoff)
    await save(store, MonthFetch(morning, fetch.names, frozenset(), None), checked_until=cutoff)

    response = await client.get(
        f"{PATH}?station=89064,89070&start=2025-10-26T00:00:00Z&end=2025-10-26T12:00:00Z"
    )

    assert response.status_code == 200, response.text
    assert [len(result["data"]) for result in response.json()["results"]] == [72, 72]


async def test_checked_empty_is_an_empty_success(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    await save(store, MonthFetch((), {}, frozenset({GDC}), None))

    response = await client.get(f"{PATH}?station=89070&{DAY}")

    assert response.status_code == 200, response.text
    assert response.json()["results"] == [{"station_id": "89070", "station": None, "data": []}]


async def test_a_range_across_two_months(client: httpx.AsyncClient, store: AsyncEngine) -> None:
    query = f"{PATH}?station=89064&start=2025-09-30T22:00:00Z&end=2025-10-01T02:00:00Z"
    await save(
        store, MonthFetch((reading("2025-10-01T00:10:00Z"),), {JCI: JCI_NAME}, frozenset(), None)
    )

    not_ready = await client.get(query)
    await save(
        store,
        MonthFetch((reading("2025-09-30T23:50:00Z"),), {JCI: JCI_NAME}, frozenset(), None),
        window=SEPTEMBER,
    )
    ready = await client.get(query)

    assert problem(not_ready, 503, "data_not_ready")["windows"] == [
        window("89064", "2025-10-01T00:00:00+02:00", "2025-10-01T02:00:00+02:00"),
    ]
    assert ready.status_code == 200, ready.text
    assert [row["datetime"] for row in ready.json()["results"][0]["data"]] == [
        "2025-10-01T01:50:00+02:00",
        "2025-10-01T02:10:00+02:00",
    ]


async def test_route_reads_in_one_read_only_repeatable_read_snapshot(
    client: httpx.AsyncClient, store: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save(store, recorded_october())
    settings: list[tuple[str, str]] = []

    async def inspecting_read(
        conn: AsyncConnection, station: StationId, time_range: TimeRange, fields: Sequence[Field]
    ) -> Sequence[RowMapping]:
        current = (
            await conn.scalar(select(func.current_setting("transaction_isolation"))),
            await conn.scalar(select(func.current_setting("transaction_read_only"))),
        )
        settings.append((str(current[0]), str(current[1])))
        return await read_observations(conn, station, time_range, fields)

    monkeypatch.setattr(measurements, "read_observations", inspecting_read)

    response = await client.get(f"{PATH}?station=89064&{REPEATED_HOUR}")

    assert response.status_code == 200, response.text
    assert settings == [("repeatable read", "on")]


@pytest.mark.usefixtures("every_server_zone")
async def test_response_is_the_same_in_any_server_zone(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    await save(store, recorded_october())

    response = await client.get(f"{PATH}?station=89070&station=89064&{REPEATED_HOUR}")

    assert response.content == json.dumps(REPEATED_HOUR_BODY, separators=(",", ":")).encode()


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ("station=89999&start=2025-10-26T00:00:00Z&end=2025-10-26T01:00:00Z", "invalid_input"),
        ("station=89064&start=2025-10-26T01:00:00Z&end=2025-10-26T00:00:00Z", "invalid_input"),
        ("station=89064&start=2024-10-26T00:00:00Z&end=2024-10-26T01:00:00Z", "unsupported_range"),
    ],
    ids=["unknown station", "empty range", "before history"],
)
async def test_refusals_need_no_database(query: str, code: str) -> None:
    # Nothing listens on port 1: any connection attempt fails, so a 422 proves none was made.
    app = create_app(api_settings("postgresql+psycopg://test:test@127.0.0.1:1/none"))
    app.dependency_overrides[get_now] = lambda: NOW
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
            trust_env=False,
        ) as client,
    ):
        response = await client.get(f"{PATH}?{query}")

    problem(response, 422, code)


async def test_supported_end_can_be_sent_back_as_end(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    app.dependency_overrides[get_now] = lambda: datetime(2026, 12, 14, 12, 0, 0, 123456, tzinfo=UTC)

    refused = await client.get(
        f"{PATH}?station=89064&start=2026-12-14T11:00:00Z&end=2026-12-15T00:00:00Z"
    )
    supported_end = problem(refused, 422, "unsupported_range")["supported"]["end"]
    resent = await client.get(
        PATH,
        params={"station": "89064", "start": "2026-12-14T11:00:00Z", "end": supported_end},
    )

    assert supported_end == "2026-12-14T13:00:00+01:00"
    problem(resent, 503, "data_not_ready")  # accepted as `end` and inside the bounds


async def test_openapi_documents_the_problem_responses(client: httpx.AsyncClient) -> None:
    document = (await client.get("/openapi.json")).json()

    responses = document["paths"]["/v1/measurements"]["get"]["responses"]
    for status in ("422", "503"):
        assert list(responses[status]["content"]) == ["application/problem+json"]
        schema = responses[status]["content"]["application/problem+json"]["schema"]
        assert schema["title"] == "Problem"
        assert {"type", "title", "status", "detail", "code"} <= schema["properties"].keys()


async def query_parameters(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    """The OpenAPI document's query parameters for `/v1/measurements`, by name."""
    document = (await client.get("/openapi.json")).json()
    parameters = document["paths"]["/v1/measurements"]["get"]["parameters"]
    return {parameter["name"]: parameter for parameter in parameters}


async def test_openapi_documents_stations_by_id_or_name(client: httpx.AsyncClient) -> None:
    station = (await query_parameters(client))["station"]

    assert station["schema"]["items"] == {"type": "string"}
    assert "Juan Carlos I" in station["schema"]["description"]


async def test_openapi_documents_fields_comma_separated(client: httpx.AsyncClient) -> None:
    fields = (await query_parameters(client))["fields"]

    assert "comma-separated" in fields["schema"].get("description", "")


@pytest.mark.parametrize("name", ["start", "end"])
async def test_openapi_documents_the_exact_time_form(client: httpx.AsyncClient, name: str) -> None:
    schema = (await query_parameters(client))[name]["schema"]
    assert {"pattern", "description"} <= schema.keys(), schema
    pattern = re.compile(schema["pattern"])

    assert (schema["type"], "format" in schema) == ("string", False)
    assert [
        bool(pattern.search(value))
        for value in (
            "2025-10-26T01:00:00",
            "2025-10-26T01:00:00Z",
            "2025-10-26T01:00:00+02:00",
            "2025-10-26T01:00:00-03:30",
            "2025-10-26T01:00:00.5Z",
            "2025-10-26 01:00:00Z",
            "2025-10-26",
            "x2025-10-26T01:00:00Z",
        )
    ] == [True, True, True, True, False, False, False, False]
    assert "Europe/Madrid" in schema["description"]
    assert "%2B" in schema["description"]


@pytest.mark.parametrize("fields", [None, ["temperature,pressure"]], ids=["default", "given"])
def test_parsed_query_holds_read_only_collections(fields: list[str] | None) -> None:
    given = {"fields": fields} if fields else {}

    query = measurements.MeasurementsQuery.model_validate(
        {"station": ["89064"], "start": "2025-10-26T00:00:00Z", "end": "2025-10-26T01:00:00Z"}
        | given
    )

    assert (type(query.station), type(query.fields)) == (tuple, tuple)
