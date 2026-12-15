"""`GET /v1/measurements`: raw ten-minute values or Madrid-calendar means from the store.

A row is a `dict`, not a model: it carries `datetime` and exactly the requested fields, nulls
included, and a model with every field optional would either add unrequested keys or, with unset
fields excluded, need `response_model_exclude_unset` on the route instead of the return annotation.
"""

import asyncio
from datetime import timedelta
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from aemet_antarctic.adapters.db.reads import (
    read_ledgers,
    read_names,
    read_observations,
    read_snapshot,
)
from aemet_antarctic.core.aggregation import Bucket, Period, aggregate, madrid_months
from aemet_antarctic.core.coverage import DataNotReadyError, check_supported, missing_windows
from aemet_antarctic.core.local_time import TimeRange, to_madrid
from aemet_antarctic.core.observations import Field, StationId
from aemet_antarctic.entrypoints.api.dependencies import Engine, Now, Settings
from aemet_antarctic.entrypoints.api.problems import PROBLEM_RESPONSES
from aemet_antarctic.entrypoints.api.query import (
    Aggregation,
    MeasurementsQuery,
    single_values_given_once,
)
from aemet_antarctic.settings import ApiSettings

router = APIRouter(prefix="/v1", tags=["measurements"])

# For all of a request's reads: the heaviest allowed query took 38 seconds behind 39 others, so a
# slow but working database still answers.
READ_DEADLINE: Final = timedelta(seconds=60)

# A raw row's values, or an aggregated row's means, `expected` and per-field `samples`.
type RowValue = AwareDatetime | float | int | dict[str, int] | None


class StationMeasurements(BaseModel):
    """One station's rows; `station` is AEMET's name, null before any reading arrived."""

    station_id: StationId
    station: str | None
    data: list[dict[str, RowValue]]


class Measurements(BaseModel):
    """The answer: the resolved range in Madrid time and each station's rows in time order."""

    aggregation: Aggregation
    start: AwareDatetime
    end: AwareDatetime
    fields: tuple[Field, ...]
    results: tuple[StationMeasurements, ...]


def _limit(aggregation: Aggregation, settings: ApiSettings) -> timedelta:
    """The longest range `aggregation` may ask for, before the extra hour that
    `check_supported` allows for a month with the autumn clock change."""
    match aggregation:
        case "none":
            days = settings.raw_limit_days
        case Period.HOURLY:
            days = settings.hourly_limit_days
        case Period.DAILY | Period.MONTHLY:
            days = settings.daily_limit_days
    return timedelta(days=days)


@router.get(
    "/measurements", responses=PROBLEM_RESPONSES, dependencies=[Depends(single_values_given_once)]
)
async def measurements(
    query: Annotated[MeasurementsQuery, Query()],
    engine: Engine,
    now: Now,
    settings: Settings,
    response: Response,
) -> Measurements:
    """Readings from AEMET's two Antarctic stations, from `start` up to but not including `end`.

    With `aggregation=none`, each row is a ten-minute reading. Otherwise each row is the mean of an
    hour, day or month in Europe/Madrid time, with how many readings it should hold (`expected`)
    and how many had a value (`samples`). Times in the answer are in Europe/Madrid time.
    """
    # Only a success is cached: a problem, once cached, would outlive its cause. Problems replace
    # this response and carry `no-store`.
    response.headers["Cache-Control"] = "public, max-age=300"
    response.headers["Vary"] = "Accept-Encoding"
    # Every input check runs before a connection is taken, so a refusal needs no database.
    time_range = TimeRange(query.start, query.end)
    check_supported(
        time_range,
        history_start=settings.history_start,
        now=now,
        limit=_limit(query.aggregation, settings),
    )
    # PostgreSQL enforces its own statement timeout, so a frozen one would never end the wait.
    async with asyncio.timeout(READ_DEADLINE.total_seconds()), read_snapshot(engine) as conn:
        ledgers = await read_ledgers(conn, query.station, time_range)
        if missing := missing_windows(time_range, ledgers):
            raise DataNotReadyError(missing)
        names = await read_names(conn, query.station)
        results = [
            StationMeasurements(
                station_id=station,
                station=names.get(station),
                data=await _rows(conn, station, time_range, query),
            )
            for station in query.station
        ]
    return Measurements(
        aggregation=query.aggregation,
        start=to_madrid(time_range.start),
        end=to_madrid(time_range.end),
        fields=query.fields,
        results=results,
    )


async def _rows(
    conn: AsyncConnection, station: StationId, time_range: TimeRange, query: MeasurementsQuery
) -> list[dict[str, RowValue]]:
    """The station's rows for the query: raw values, or one row per Madrid bucket."""
    period = query.aggregation
    if period == "none":
        return [
            {"datetime": to_madrid(row.observed_at)} | {f: getattr(row, f) for f in query.fields}
            for row in await read_observations(conn, station, time_range, query.fields)
        ]
    data: list[dict[str, RowValue]] = []
    # One Madrid month per read: no bucket spans two reads, memory holds one month's rows, and
    # each await lets other requests run.
    for month in madrid_months(time_range):
        readings = await read_observations(conn, station, month, query.fields)
        data.extend(_bucket_row(b) for b in aggregate(readings, month, period, query.fields))
        del readings  # released before the next month's read, so one month is held at most
    return data


def _bucket_row(bucket: Bucket) -> dict[str, RowValue]:
    """A bucket as a row: its Madrid start, each field's mean, `expected` and `samples`."""
    # Copied pair by pair: to the type checker a `Field`-keyed mapping isn't a `str`-keyed one.
    return {
        "datetime": to_madrid(bucket.start),
        **{field: mean for field, mean in bucket.means.items()},
        "expected": bucket.expected,
        "samples": {field: count for field, count in bucket.samples.items()},
    }
