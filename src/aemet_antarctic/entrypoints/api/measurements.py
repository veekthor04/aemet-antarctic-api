"""`GET /v1/measurements`: raw ten-minute values or Madrid-calendar means from the store.

A row is a `dict`, not a model: it carries `datetime` and exactly the requested fields, nulls
included, and a model with every field optional would either add unrequested keys or, with unset
fields excluded, need `response_model_exclude_unset` on the route instead of the return annotation.
"""

import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated, Final, Literal, get_origin

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict, WithJsonSchema, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from aemet_antarctic.adapters.db.reads import (
    read_ledgers,
    read_names,
    read_observations,
    read_snapshot,
)
from aemet_antarctic.core.aggregation import Bucket, Period, aggregate, madrid_months
from aemet_antarctic.core.coverage import DataNotReadyError, check_supported, missing_windows
from aemet_antarctic.core.local_time import (
    AmbiguousLocalTimeError,
    NonexistentLocalTimeError,
    TimeInputError,
    TimeRange,
    to_madrid,
    to_utc,
)
from aemet_antarctic.core.observations import STATION_NAMES, Field, StationId
from aemet_antarctic.entrypoints.api.dependencies import Engine, Now, Settings
from aemet_antarctic.entrypoints.api.problems import PROBLEM_RESPONSES
from aemet_antarctic.settings import ApiSettings

router = APIRouter(prefix="/v1", tags=["measurements"])

# One exact form, so every caller's instant is unambiguous; re.ASCII keeps `\d` to 0-9.
INSTANT: Final = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:(Z)|([+-])(\d{2}):(\d{2}))?", re.ASCII
)
# An unencoded `+` in a query string arrives as a space.
UNENCODED_PLUS: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} \d{2}:\d{2}", re.ASCII)
# Documented as a string, not `date-time`: RFC 3339 needs an offset, and Madrid time has none.
INSTANT_SCHEMA: Final = {
    "type": "string",
    "pattern": f"^{INSTANT.pattern}$",
    "description": "YYYY-MM-DDTHH:MM:SS followed by Z, +HH:MM or -HH:MM; with no offset it is"
    " Europe/Madrid local time. Send the + of an offset as %2B.",
}
# Raw values, or one of the core's bucket periods.
type Aggregation = Literal["none"] | Period
AGGREGATIONS: Final = ("none", *Period)
STATIONS_BY_KEY: Final = {station.value: station for station in StationId} | {
    name.casefold(): station for station, name in STATION_NAMES.items()
}


def _entries(values: list[str]) -> list[str]:
    """Repeated and comma-separated values, trimmed; an empty entry is invalid."""
    entries = [entry.strip() for value in values for entry in value.split(",")]
    if "" in entries:
        raise ValueError("an entry is empty")
    return entries


def _parse_instant(match: re.Match[str]) -> datetime:
    """The datetime the exact form names, field by field.

    Not `datetime.fromisoformat`: it reads `T24:00:00` as the next midnight and folds an offset's
    `:60` minutes into its hour, so the API would answer for an instant the caller didn't write.
    """
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    local = datetime(year, month, day, hour, minute, second)  # noqa: DTZ001  # zone added below
    utc, sign, offset_hours, offset_minutes = match.groups()[6:]
    if utc:
        return local.replace(tzinfo=UTC)
    if sign is None:
        return local  # Madrid local time
    if int(offset_hours) > 23 or int(offset_minutes) > 59:
        raise ValueError(f"offset {sign}{offset_hours}:{offset_minutes} is not a valid offset")
    offset = timedelta(hours=int(offset_hours), minutes=int(offset_minutes))
    return local.replace(tzinfo=timezone(-offset if sign == "-" else offset))


def _offset(offset: timedelta) -> str:
    return f"+{offset // timedelta(hours=1):02}:00"  # Madrid's offsets: whole hours, east of UTC


class MeasurementsQuery(BaseModel):
    """The query parameters; `start` and `end` hold aware UTC instants once validated."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Documented as strings: the validator takes names too, which the id enum's schema would refuse.
    station: Annotated[
        tuple[StationId, ...],
        WithJsonSchema(
            {
                "type": "array",
                "items": {"type": "string"},
                "description": "Station ids (89064, 89070) or names (Juan Carlos I, Gabriel de"
                " Castilla) in any case; repeated or comma-separated.",
            }
        ),
    ]
    start: Annotated[AwareDatetime, WithJsonSchema(INSTANT_SCHEMA)]
    end: Annotated[AwareDatetime, WithJsonSchema(INSTANT_SCHEMA)]
    aggregation: Aggregation = "none"
    fields: Annotated[
        tuple[Field, ...],
        WithJsonSchema(
            {
                "type": "array",
                "items": {"enum": list(Field)},
                "description": "Any of temperature, pressure, wind_speed; repeated or"
                " comma-separated. All three when left out.",
            }
        ),
    ] = tuple(Field)

    @field_validator("station", mode="before")
    @classmethod
    def _stations(cls, values: list[str]) -> tuple[StationId, ...]:
        stations = []
        for entry in _entries(values):
            if (station := STATIONS_BY_KEY.get(entry.casefold())) is None:
                raise ValueError(f"unknown station {entry!r}: give a station id or name")
            stations.append(station)
        return tuple(dict.fromkeys(stations))

    @field_validator("aggregation", mode="before")
    @classmethod
    def _aggregation(cls, value: str) -> str:
        # One message listing every mode; the union alone would give one error per branch.
        if value not in AGGREGATIONS:
            listed = ", ".join(f"'{mode}'" for mode in AGGREGATIONS[:-1])
            raise ValueError(f"Input should be {listed} or '{AGGREGATIONS[-1]}'")
        return value

    @field_validator("fields", mode="before")
    @classmethod
    def _fields(cls, values: list[str]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(_entries(values)))

    @field_validator("start", "end", mode="before")
    @classmethod
    def _instant(cls, value: str) -> datetime:
        if UNENCODED_PLUS.fullmatch(value):
            raise ValueError("encode the '+' of an offset as %2B")
        if not (match := INSTANT.fullmatch(value)):
            raise ValueError(
                "expected YYYY-MM-DDTHH:MM:SS followed by Z, +HH:MM, -HH:MM"
                " or nothing (Madrid time)"
            )
        local = _parse_instant(match)
        try:
            instant = to_utc(local)
        except AmbiguousLocalTimeError as error:
            earlier, later = (_offset(offset) for offset in error.offsets)
            raise ValueError(
                f"{value} happens twice in Europe/Madrid: give an explicit offset, {earlier} or "
                f"{later}"
            ) from error
        except NonexistentLocalTimeError as error:
            raise ValueError(
                f"{error}: it falls in the spring gap, when clocks go forward"
            ) from error
        except TimeInputError as error:
            raise ValueError(str(error)) from error
        try:
            to_madrid(instant)  # every instant the API answers with is shown in Madrid time
        except OverflowError as error:
            raise ValueError(f"{value} is out of range") from error
        return instant


# Every parameter that isn't a list: FastAPI hands the model only the last of repeated values.
SINGLE_VALUED: Final = tuple(
    name
    for name, field in MeasurementsQuery.model_fields.items()
    if get_origin(field.annotation) is not tuple
)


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


async def _single_values_given_once(request: Request) -> None:
    """Refuse a repeated single-valued parameter, which the query model would read as the last."""
    repeated = [name for name in SINGLE_VALUED if len(request.query_params.getlist(name)) > 1]
    if repeated:
        raise RequestValidationError(
            [
                {"type": "value_error", "loc": ("query", name), "msg": "given more than once"}
                for name in repeated
            ]
        )


def _limit(aggregation: Aggregation, settings: ApiSettings) -> timedelta:
    """The longest range `aggregation` may ask for: D11's limit per mode."""
    match aggregation:
        case "none":
            days = settings.raw_limit_days
        case Period.HOURLY:
            days = settings.hourly_limit_days
        case Period.DAILY | Period.MONTHLY:
            days = settings.daily_limit_days
    return timedelta(days=days)


@router.get(
    "/measurements", responses=PROBLEM_RESPONSES, dependencies=[Depends(_single_values_given_once)]
)
async def measurements(
    query: Annotated[MeasurementsQuery, Query()],
    engine: Engine,
    now: Now,
    settings: Settings,
    response: Response,
) -> Measurements:
    """Raw values or means for the stations over `[start, end)`, read in one snapshot of the store.

    Every input check runs before a connection is taken, so a refusal needs no database.
    """
    # Only a success is cached (D17); problems replace this response and carry `no-store`.
    response.headers["Cache-Control"] = "public, max-age=300"
    response.headers["Vary"] = "Accept-Encoding"
    time_range = TimeRange(query.start, query.end)
    check_supported(
        time_range,
        history_start=settings.history_start,
        now=now,
        limit=_limit(query.aggregation, settings),
    )
    async with read_snapshot(engine) as conn:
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
