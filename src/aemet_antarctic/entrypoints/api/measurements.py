"""`GET /v1/measurements`: raw ten-minute values from the store, in Europe/Madrid time.

A row is a `dict`, not a model: it carries `datetime` and exactly the requested fields, nulls
included, and a model with every field optional would either add unrequested keys or, with unset
fields excluded, need `response_model_exclude_unset` on the route instead of the return annotation.
"""

import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated, Final, Literal, get_origin

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict, WithJsonSchema, field_validator

from aemet_antarctic.adapters.db.reads import (
    read_ledgers,
    read_names,
    read_observations,
    read_snapshot,
)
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
    aggregation: Literal["none"] = "none"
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


class StationMeasurements(BaseModel):
    """One station's rows; `station` is AEMET's name, null before any reading arrived."""

    station_id: StationId
    station: str | None
    data: list[dict[str, AwareDatetime | float | None]]


class Measurements(BaseModel):
    """The answer: the resolved range in Madrid time and each station's rows in time order."""

    aggregation: Literal["none"]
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


@router.get(
    "/measurements", responses=PROBLEM_RESPONSES, dependencies=[Depends(_single_values_given_once)]
)
async def measurements(
    query: Annotated[MeasurementsQuery, Query()],
    engine: Engine,
    now: Now,
    settings: Settings,
) -> Measurements:
    """Raw values for the stations over `[start, end)`, read in one snapshot of the store.

    Every input check runs before a connection is taken, so a refusal needs no database.
    """
    time_range = TimeRange(query.start, query.end)
    check_supported(
        time_range,
        history_start=settings.history_start,
        now=now,
        limit=timedelta(days=settings.raw_limit_days),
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
                data=[
                    {"datetime": to_madrid(row["observed_at"])} | {f: row[f] for f in query.fields}
                    for row in await read_observations(conn, station, time_range, query.fields)
                ],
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
