"""The query of `GET /v1/measurements`: its parameters, their rules and their documentation."""

import re
from datetime import datetime, timedelta
from typing import Annotated, Final, Literal, get_origin

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict, WithJsonSchema, field_validator
from pydantic import Field as Parameter  # the core's `Field` names the measured fields

from aemet_antarctic.core.aggregation import Period
from aemet_antarctic.core.local_time import (
    AmbiguousLocalTimeError,
    NonexistentLocalTimeError,
    TimeInputError,
    to_madrid,
    to_utc,
)
from aemet_antarctic.core.observations import STATION_NAMES, Field, StationId

# One exact form, so every caller's instant is unambiguous; re.ASCII keeps `\d` to 0-9.
INSTANT: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})?", re.ASCII)
# An unencoded `+` in a query string arrives as a space.
UNENCODED_PLUS: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} \d{2}:\d{2}", re.ASCII)
# Documented as a string, not `date-time`: RFC 3339 needs an offset, and Madrid time has none.
INSTANT_SCHEMA: Final = {"type": "string", "pattern": f"^{INSTANT.pattern}$"}
INSTANT_FORM: Final = (
    "`YYYY-MM-DDTHH:MM:SS`, then `Z`, `+HH:MM` or `-HH:MM`; with no offset it is Europe/Madrid"
    " local time. In a URL, write the `+` of an offset as `%2B`."
)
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


def _parse_instant(value: str) -> datetime:
    """The datetime `value` names: aware with an offset, naive (Madrid time) without one.

    The exact form comes first: `strptime` alone also takes `+0200` and one-digit fields.
    """
    if not (match := INSTANT.fullmatch(value)):
        raise ValueError(
            "expected YYYY-MM-DDTHH:MM:SS followed by Z, +HH:MM, -HH:MM or nothing (Madrid time)"
        )
    zone = "%z" if match[1] else ""
    try:
        return datetime.strptime(value, f"%Y-%m-%dT%H:%M:%S{zone}")  # noqa: DTZ007  # naive: Madrid
    except ValueError:
        raise ValueError(f"{value} is not a valid date and time") from None


def _offset(offset: timedelta) -> str:
    return f"+{offset // timedelta(hours=1):02}:00"  # Madrid's offsets: whole hours, east of UTC


class MeasurementsQuery(BaseModel):
    """The query parameters; `start` and `end` hold aware UTC instants once validated."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Documented as strings: the validator takes names too, which the id enum's schema would refuse.
    station: Annotated[
        tuple[StationId, ...],
        WithJsonSchema({"type": "array", "items": {"type": "string"}}),
        Parameter(
            description="Station ids (`89064`, `89070`) or names (`Juan Carlos I`,"
            " `Gabriel de Castilla`) in any case; repeated or comma-separated."
        ),
    ]
    start: Annotated[
        AwareDatetime,
        WithJsonSchema(INSTANT_SCHEMA),
        Parameter(description=f"The start, included in the range. {INSTANT_FORM}"),
    ]
    end: Annotated[
        AwareDatetime,
        WithJsonSchema(INSTANT_SCHEMA),
        Parameter(description=f"The end, not included in the range. {INSTANT_FORM}"),
    ]
    # Documented as one `enum`: Swagger UI shows the union's own schema as a free text box.
    aggregation: Annotated[
        Aggregation,
        WithJsonSchema({"type": "string", "enum": AGGREGATIONS}),
        Parameter(
            description="`none` for ten-minute readings, or means over `hourly`, `daily` or"
            " `monthly` buckets in Europe/Madrid time."
        ),
    ] = "none"
    fields: Annotated[
        tuple[Field, ...],
        WithJsonSchema({"type": "array", "items": {"enum": list(Field)}}),
        Parameter(
            description="Any of `temperature`, `pressure` and `wind_speed`; repeated or"
            " comma-separated. All three when left out."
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
        parsed = _parse_instant(value)
        try:
            instant = to_utc(parsed)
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


async def single_values_given_once(request: Request) -> None:
    """Refuse a repeated single-valued parameter, which the query model would read as the last."""
    repeated = [name for name in SINGLE_VALUED if len(request.query_params.getlist(name)) > 1]
    if repeated:
        raise RequestValidationError(
            [
                {"type": "value_error", "loc": ("query", name), "msg": "given more than once"}
                for name in repeated
            ]
        )
