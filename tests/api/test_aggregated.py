"""`GET /v1/measurements?aggregation=hourly|daily|monthly`: Madrid-calendar means from the store.

Expected labels, counts and means are written by hand from the brief and the design's DST table.
"""

import math
import random
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.db.reads import read_observations
from aemet_antarctic.core.aggregation import Period, aggregate
from aemet_antarctic.core.local_time import TimeRange, to_madrid
from aemet_antarctic.core.observations import Field, MonthWindow, Observation, StationId
from aemet_antarctic.entrypoints.api import measurements
from aemet_antarctic.settings import ApiSettings
from tests.api.builders import NO_DATABASE, PATH, app_at_now, problem, save, serving, window
from tests.helpers import api_settings

pytestmark = pytest.mark.anyio

JCI = StationId.JUAN_CARLOS_I
GDC = StationId.GABRIEL_DE_CASTILLA
JCI_NAME = "JCI Estacion meteorologica"
TEN_MINUTES = timedelta(minutes=10)
MARCH_2026 = MonthWindow.of(2026, 3)
OCTOBER_2026 = MonthWindow.of(2026, 10)
NOVEMBER_2025 = MonthWindow.of(2025, 11)
# The autumn change: 23:00Z to 03:00Z is 01:00+02:00 to 04:00+01:00, with 02:00 twice.
AUTUMN_HOURS = (
    "station=89064&start=2026-10-24T23:00:00Z&end=2026-10-25T03:00:00Z"
    "&aggregation=hourly&fields=temperature"
)


def reading(
    observed_at: datetime,
    temperature: float | None = 1.0,
    pressure: float | None = 990.0,
    wind_speed: float | None = 5.0,
    station: StationId = JCI,
) -> Observation:
    return Observation(station, observed_at, temperature, pressure, wind_speed)


def every_ten_minutes(first: datetime, count: int) -> list[datetime]:
    return [first + index * TEN_MINUTES for index in range(count)]


def with_rows(
    observations: list[Observation], empty: frozenset[StationId] = frozenset()
) -> MonthFetch:
    return MonthFetch(tuple(observations), {JCI: JCI_NAME}, empty, None)


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


FROM_2005 = date(2005, 1, 1)
SUPPORTED_FROM_2005 = {"start": "2005-01-01T00:00:00+01:00", "end": "2026-12-14T13:00:00+01:00"}


def from_2005(database_url: str) -> ApiSettings:
    """The tests' settings with history from 2005-01, so a ten-year range fits."""
    return api_settings(database_url).model_copy(update={"history_start": FROM_2005})


async def get(settings: ApiSettings, query: str) -> httpx.Response:
    async with serving(app_at_now(settings)) as client:
        return await client.get(f"{PATH}?{query}")


@pytest.mark.parametrize(
    ("aggregation", "longest_start", "over_start", "days"),
    [
        ("hourly", "2025-12-12T23:00:00Z", "2025-12-12T22:59:59Z", 366),
        ("daily", "2016-12-12T23:00:00Z", "2016-12-12T22:59:59Z", 3653),
        ("monthly", "2016-12-12T23:00:00Z", "2016-12-12T22:59:59Z", 3653),
    ],
)
@pytest.mark.usefixtures("store")
async def test_each_mode_has_its_range_limit(
    api_database: str, aggregation: str, longest_start: str, over_start: str, days: int
) -> None:
    end = "end=2026-12-14T00:00:00Z"

    longest = await get(
        from_2005(api_database),
        f"station=89064&aggregation={aggregation}&start={longest_start}&{end}",
    )
    over = await get(
        from_2005(NO_DATABASE), f"station=89064&aggregation={aggregation}&start={over_start}&{end}"
    )

    problem(longest, 503, "data_not_ready")  # past the bounds check, to coverage
    body = problem(over, 422, "unsupported_range")
    assert body["detail"].startswith(f"the range is longer than {days} days")
    assert body["supported"] == SUPPORTED_FROM_2005


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        *(
            (
                f"aggregation={value}",
                "aggregation: Input should be 'none', 'hourly', 'daily' or 'monthly'",
            )
            for value in ("weekly", "Hourly", "")
        ),
        ("aggregation=hourly&aggregation=daily", "aggregation: given more than once"),
    ],
    ids=["weekly", "case", "empty", "twice"],
)
async def test_unknown_or_repeated_aggregation_is_invalid(query: str, detail: str) -> None:
    response = await get(
        from_2005(NO_DATABASE),
        f"station=89064&start=2026-10-24T23:00:00Z&end=2026-10-25T03:00:00Z&{query}",
    )

    assert problem(response, 422, "invalid_input")["detail"] == detail


async def test_openapi_lists_the_aggregation_modes() -> None:
    async with serving(app_at_now(from_2005(NO_DATABASE))) as client:
        document: dict[str, Any] = (await client.get("/openapi.json")).json()

    def listed(schema: dict[str, Any]) -> list[str]:
        """The values a schema allows, following `$ref`, `anyOf`, `const` and `enum`."""
        if "$ref" in schema:
            return listed(document["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]])
        if "anyOf" in schema:
            return [value for option in schema["anyOf"] for value in listed(option)]
        return [schema["const"]] if "const" in schema else list(schema["enum"])

    parameters = document["paths"]["/v1/measurements"]["get"]["parameters"]
    schema = next(p for p in parameters if p["name"] == "aggregation")["schema"]
    assert listed(schema) == ["none", "hourly", "daily", "monthly"]


def row(label: str, temperature: float | None, expected: int, samples: int) -> dict[str, Any]:
    return {
        "datetime": label,
        "temperature": temperature,
        "expected": expected,
        "samples": {"temperature": samples},
    }


@pytest.mark.usefixtures("every_server_zone")
async def test_hourly_crosses_both_dst_changes(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    autumn = every_ten_minutes(utc("2026-10-24T23:00:00Z"), 24)
    await save(
        store,
        with_rows([reading(at, temperature=1.0 + index // 6) for index, at in enumerate(autumn)]),
        OCTOBER_2026,
    )
    spring = every_ten_minutes(utc("2026-03-29T00:00:00Z"), 12)
    await save(store, with_rows([reading(at) for at in spring]), MARCH_2026)

    response = await client.get(f"{PATH}?{AUTUMN_HOURS}")
    spring_response = await client.get(
        f"{PATH}?station=89064&start=2026-03-29T00:00:00Z&end=2026-03-29T02:00:00Z"
        "&aggregation=hourly&fields=temperature"
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "aggregation": "hourly",
        "start": "2026-10-25T01:00:00+02:00",
        "end": "2026-10-25T04:00:00+01:00",
        "fields": ["temperature"],
        "results": [
            {
                "station_id": "89064",
                "station": JCI_NAME,
                "data": [
                    row("2026-10-25T01:00:00+02:00", 1.0, 6, 6),
                    row("2026-10-25T02:00:00+02:00", 2.0, 6, 6),
                    row("2026-10-25T02:00:00+01:00", 3.0, 6, 6),
                    row("2026-10-25T03:00:00+01:00", 4.0, 6, 6),
                ],
            }
        ],
    }
    assert spring_response.status_code == 200, spring_response.text
    assert spring_response.json()["results"][0]["data"] == [
        row("2026-03-29T01:00:00+01:00", 1.0, 6, 6),
        row("2026-03-29T03:00:00+02:00", 1.0, 6, 6),
    ]


@pytest.mark.usefixtures("every_server_zone")
async def test_daily_over_the_long_and_short_days_per_station(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    # 25 October 2026 in Madrid is 22:00Z on the 24th to 23:00Z on the 25th: 25 hours, 150 slots.
    day = every_ten_minutes(utc("2026-10-24T22:00:00Z"), 150)
    inside = [
        reading(
            at,
            temperature=1.0 if index < 75 else 2.0,
            pressure=None if index < 10 else 1000.0,
            wind_speed=3.0 if index % 2 else 5.0,
        )
        for index, at in enumerate(day)
    ]
    outside = [
        reading(utc("2026-10-24T21:50:00Z"), 100.0, 100.0, 100.0),
        reading(utc("2026-10-25T23:00:00Z"), 100.0, 100.0, 100.0),
    ]
    await save(store, with_rows([outside[0], *inside, outside[1]], frozenset({GDC})), OCTOBER_2026)
    await save(store, MonthFetch((), {}, frozenset({JCI}), None), MARCH_2026)

    response = await client.get(
        f"{PATH}?station=89064,89070&start=2026-10-25T00:00:00&end=2026-10-26T00:00:00"
        "&aggregation=daily"
    )
    short_day = await client.get(
        f"{PATH}?station=89064&start=2026-03-29T00:00:00&end=2026-03-30T00:00:00&aggregation=daily"
    )

    assert response.status_code == 200, response.text
    jci, gdc = response.json()["results"]
    assert (jci["station_id"], jci["station"], gdc["station_id"], gdc["station"]) == (
        "89064",
        JCI_NAME,
        "89070",
        None,
    )
    assert jci["data"] == [
        {
            "datetime": "2026-10-25T00:00:00+02:00",
            "temperature": 1.5,
            "pressure": 1000.0,
            "wind_speed": 4.0,
            "expected": 150,
            "samples": {"temperature": 150, "pressure": 140, "wind_speed": 150},
        }
    ]
    assert list(jci["data"][0]) == [
        "datetime", "temperature", "pressure", "wind_speed", "expected", "samples"
    ]  # fmt: skip
    assert list(jci["data"][0]["samples"]) == ["temperature", "pressure", "wind_speed"]
    assert gdc["data"] == [
        {
            "datetime": "2026-10-25T00:00:00+02:00",
            "temperature": None,
            "pressure": None,
            "wind_speed": None,
            "expected": 150,
            "samples": {"temperature": 0, "pressure": 0, "wind_speed": 0},
        }
    ]
    assert short_day.status_code == 200, short_day.text
    assert [
        (row["datetime"], row["expected"]) for row in short_day.json()["results"][0]["data"]
    ] == [("2026-03-29T00:00:00+01:00", 138)]


@pytest.mark.usefixtures("every_server_zone")
async def test_monthly_partial_month_counts_only_the_request(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    await save(
        store,
        with_rows(
            [
                reading(utc("2025-11-10T12:00:00Z"), temperature=50.0),
                reading(utc("2025-11-20T12:00:00Z"), temperature=2.0),
            ]
        ),
        NOVEMBER_2025,
    )

    response = await client.get(
        f"{PATH}?station=89064&start=2025-11-15T00:00:00&end=2025-12-01T00:00:00"
        "&aggregation=monthly&fields=temperature"
    )

    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["data"] == [row("2025-11-01T00:00:00+01:00", 2.0, 2304, 1)]


async def test_the_first_supported_year_is_whole(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    december_2024 = MonthWindow.of(2024, 12)
    first = reading(utc("2024-12-31T23:00:00Z"), temperature=2.0)  # 2025's first instant in Madrid
    await save(store, with_rows([first]), december_2024)
    for month in range(1, 13):
        await save(store, MonthFetch((), {}, frozenset({JCI}), None), MonthWindow.of(2025, month))

    response = await client.get(
        f"{PATH}?station=89064&start=2025-01-01T00:00:00&end=2026-01-01T00:00:00"
        "&aggregation=monthly&fields=temperature"
    )

    assert response.status_code == 200, response.text
    data = response.json()["results"][0]["data"]
    assert len(data) == 12
    assert data[0] == row("2025-01-01T00:00:00+01:00", 2.0, 4464, 1)


async def test_aggregated_unknown_acquisition_is_data_not_ready(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get(f"{PATH}?{AUTUMN_HOURS}")

    assert problem(response, 503, "data_not_ready")["windows"] == [
        window("89064", "2026-10-25T01:00:00+02:00", "2026-10-25T04:00:00+01:00")
    ]


def irregular(station: StationId, first: datetime, last: datetime, seed: int) -> list[Observation]:
    """Ten-minute readings from `first` to `last` with gaps, all-null rows and missing fields.

    Every Madrid and UTC month start keeps its reading, so a row lost at a month edge shows.
    """
    chance = random.Random(seed)  # noqa: S311  # test data, not security
    readings = []
    for observed_at in every_ten_minutes(first, (last - first) // TEN_MINUTES):
        edge = observed_at.minute == 0 and to_madrid(observed_at).day == 1
        if not edge and chance.random() < 0.1:
            continue  # a gap

        def value(low: float, high: float) -> float | None:
            return None if chance.random() < 0.05 else round(chance.uniform(low, high), 1)

        if chance.random() < 0.02:
            readings.append(reading(observed_at, None, None, None, station))
        else:
            readings.append(
                reading(observed_at, value(-30, 10), value(940, 1010), value(0, 40), station)
            )
    return readings


async def test_month_reads_match_one_pass_over_the_whole_range(
    client: httpx.AsyncClient, store: AsyncEngine
) -> None:
    first, last = utc("2026-02-01T00:00:00Z"), utc("2026-05-01T00:00:00Z")
    stored = {
        JCI: irregular(JCI, first, last, seed=1),
        GDC: irregular(GDC, first, last, seed=2),
    }
    for month in (MonthWindow.of(2026, 2), MARCH_2026, MonthWindow.of(2026, 4)):
        await save(
            store,
            MonthFetch(
                tuple(
                    o
                    for rows in stored.values()
                    for o in rows
                    if month.start <= o.observed_at < month.end
                ),
                {},
                frozenset(),
                None,
            ),
            month,
        )
    whole = TimeRange(utc("2026-02-15T00:00:00+01:00"), utc("2026-04-15T00:00:00+02:00"))

    response = await client.get(
        f"{PATH}?station=89064,89070&start=2026-02-15T00:00:00&end=2026-04-15T00:00:00"
        "&aggregation=daily"
    )

    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert [result["station_id"] for result in results] == ["89064", "89070"]
    for result in results:
        station = StationId(result["station_id"])
        one_pass = list(aggregate(stored[station], whole, Period.DAILY, tuple(Field)))
        assert len(result["data"]) == len(one_pass) == 59
        for row, bucket in zip(result["data"], one_pass, strict=True):
            assert row["datetime"] == to_madrid(bucket.start).isoformat()
            assert (row["expected"], row["samples"]) == (bucket.expected, dict(bucket.samples))
            for field, mean in bucket.means.items():
                assert (row[field] is None) == (mean is None), (row, field)
                if mean is not None:
                    assert math.isclose(row[field], mean, rel_tol=0, abs_tol=1e-12), (row, field)


async def test_month_reads_share_one_snapshot(
    client: httpx.AsyncClient, store: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    months = (MonthWindow.of(2026, 1), MonthWindow.of(2026, 2), MARCH_2026)
    for month in months:
        await save(store, MonthFetch((), {}, frozenset({JCI}), None), month)
    late = reading(utc("2026-03-10T12:00:00Z"))
    reads: list[TimeRange] = []

    async def committing_after_the_first_read(
        conn: AsyncConnection, station: StationId, time_range: TimeRange, fields: Sequence[Field]
    ) -> Sequence[Row[Any]]:
        rows = await read_observations(conn, station, time_range, fields)
        reads.append(time_range)
        if len(reads) == 1:
            await save(store, with_rows([late]), MARCH_2026)
        return rows

    monkeypatch.setattr(measurements, "read_observations", committing_after_the_first_read)
    query = (
        f"{PATH}?station=89064&start=2026-01-15T00:00:00&end=2026-03-15T00:00:00"
        "&aggregation=daily&fields=temperature"
    )

    during = await client.get(query)
    after = await client.get(query)

    assert during.status_code == after.status_code == 200, during.text
    assert len(reads) == 6  # three Madrid months, two requests
    assert sum(row["samples"]["temperature"] for row in during.json()["results"][0]["data"]) == 0
    assert sum(row["samples"]["temperature"] for row in after.json()["results"][0]["data"]) == 1


@pytest.mark.parametrize(
    ("aggregation", "start"),
    [
        ("hourly", "2026-12-06T00:00:00Z"),  # 8 days, past a 7-day limit
        ("daily", "2026-11-13T22:59:59Z"),  # a second over a 30-day limit and its extra hour
        ("monthly", "2026-11-13T22:59:59Z"),
    ],
)
async def test_lowered_limits_are_enforced(aggregation: str, start: str) -> None:
    settings = from_2005(NO_DATABASE).model_copy(
        update={"hourly_limit_days": 7, "daily_limit_days": 30}
    )

    response = await get(
        settings,
        f"station=89064&aggregation={aggregation}&start={start}&end=2026-12-14T00:00:00Z",
    )

    days = 7 if aggregation == "hourly" else 30
    assert problem(response, 422, "unsupported_range")["detail"].startswith(
        f"the range is longer than {days} days"
    )
