"""AEMET's envelope and download bodies, validated at the edge and mapped to core values.

Bodies are decoded as ISO-8859-15 whatever the headers say, then read with `json.loads`, which
turns `Infinity` and `NaN` tokens into floats so validation rejects them by field name.
"""

import json
import re
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Annotated, Final, Literal

from pydantic import (
    BaseModel,
    FiniteFloat,
    Strict,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from aemet_antarctic.adapters.aemet.errors import AemetContractError
from aemet_antarctic.core.observations import MonthWindow, Observation, StationId

ENCODING: Final = "iso-8859-15"
_FHORA: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")

# AEMET marks a missing value with the string "NaN"; null and an absent key mean the same.
type _Value = Annotated[FiniteFloat, Strict()] | Literal["NaN"] | None


class Envelope(BaseModel):
    """The first response: AEMET's own status and, on success, the link to the data."""

    estado: StrictInt
    datos: StrictStr | None = None


class _Row(BaseModel):
    identificacion: StrictStr
    nombre: StrictStr
    fhora: datetime
    temp: _Value = None
    pres: _Value = None
    vel: _Value = None

    @field_validator("fhora", mode="before")
    @classmethod
    def _recorded_format(cls, value: object) -> object:
        # Checked before parsing: datetime parsing accepts other shapes and truncates fractions.
        if not (isinstance(value, str) and _FHORA.fullmatch(value)):
            raise ValueError("must be YYYY-MM-DDTHH:MM:SSZ")
        return value

    @field_validator("fhora")
    @classmethod
    def _on_grid(cls, value: datetime) -> datetime:
        if value.minute % 10 or value.second:
            raise ValueError("must be on the 10-minute grid")
        return value.astimezone(UTC)


_ENVELOPE: Final = TypeAdapter(Envelope)
_ROWS: Final = TypeAdapter(list[_Row])


def parse_envelope(body: bytes) -> Envelope:
    """Validate the envelope body."""
    return _validate(_ENVELOPE, body, "envelope")


def parse_download(
    body: bytes, window: MonthWindow, stations: Collection[StationId]
) -> tuple[tuple[Observation, ...], Mapping[StationId, str]]:
    """Map a download to observations sorted by station then time, and each station's name.

    AEMET's end bound is inclusive, so a row at the window's end is dropped; it belongs to the
    next window. A row after the end is a contract error, like one before the start. Rows repeated
    with the same values are kept once.
    """
    names: dict[StationId, str] = {}
    kept: dict[tuple[StationId, datetime], Observation] = {}
    rows = _validate(_ROWS, body, "download")
    for index, row in enumerate(rows):
        where = f"download row {index}"
        if row.identificacion not in stations:
            raise AemetContractError(f"{where} identificacion: not a requested station")
        station = StationId(row.identificacion)
        if names.setdefault(station, row.nombre) != row.nombre:
            raise AemetContractError(f"{where} nombre: a second name for station {station}")
        if row.fhora < window.start:
            raise AemetContractError(f"{where} fhora: before the requested window")
        if row.fhora > window.end:  # another month's answer; dropping it would read as "no data"
            raise AemetContractError(f"{where} fhora: after the requested window")
        if row.fhora == window.end:
            continue
        observation = Observation(
            station, row.fhora, _number(row.temp), _number(row.pres), _number(row.vel)
        )
        if kept.setdefault((station, row.fhora), observation) != observation:
            raise AemetContractError(f"{where}: duplicate of {station} at {row.fhora:%FT%TZ}")
    observations = tuple(kept[key] for key in sorted(kept))
    return observations, {o.station_id: names[o.station_id] for o in observations}


def _number(value: float | str | None) -> float | None:
    return value if isinstance(value, float) else None


def _validate[T](adapter: TypeAdapter[T], body: bytes, what: str) -> T:
    """Parse and validate a body; the message names the failing field, never its value."""
    try:
        return adapter.validate_python(json.loads(body.decode(ENCODING)))
    except ValidationError as error:
        first = error.errors()[0]
        field = ".".join(str(part) for part in first["loc"])
        raise AemetContractError(f"{what} {field}: {first['msg']}") from None
    except ValueError:  # bad JSON; ValidationError is a ValueError too, so it is caught first
        raise AemetContractError(f"{what} is not JSON") from None
