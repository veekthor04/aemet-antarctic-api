"""Download bodies are decoded, validated, clipped to the window and deduplicated."""

from datetime import UTC, datetime
from typing import Any

import pytest

from aemet_antarctic.adapters.aemet.errors import AemetContractError
from aemet_antarctic.adapters.aemet.payload import parse_download
from aemet_antarctic.core.observations import MonthWindow, Observation, StationId
from tests.unit.aemet.builders import body, fixture, row

JANUARY = MonthWindow.of(2026, 1)
BOTH = frozenset(StationId)
JCI = StationId.JUAN_CARLOS_I


def observation(at: datetime, temperature: float | None = 1.0) -> Observation:
    return Observation(JCI, at, temperature, 2.0, 3.0)


def test_drops_row_at_window_end() -> None:
    download = body(row(fhora="2026-01-31T23:50:00Z"), row(fhora="2026-02-01T00:00:00Z"))

    observations, _ = parse_download(download, JANUARY, BOTH)

    assert observations == (observation(datetime(2026, 1, 31, 23, 50, tzinfo=UTC)),)


def test_rejects_row_before_window_start() -> None:
    download = body(row(fhora="2025-12-31T23:50:00Z"), row(fhora="2026-01-01T00:00:00Z"))

    with pytest.raises(AemetContractError, match="fhora"):
        parse_download(download, JANUARY, BOTH)


@pytest.mark.parametrize(
    "rows",
    [
        [row(fhora="2026-01-31T23:50:00Z"), row(fhora="2026-02-01T00:10:00Z")],
        [row(fhora="2026-03-10T00:00:00Z"), row(fhora="2026-03-10T00:10:00Z")],
    ],
    ids=["one slot after the end", "only a later month"],
)
def test_rejects_row_after_window_end(rows: list[dict[str, Any]]) -> None:
    with pytest.raises(AemetContractError, match=r"download row \d fhora") as failure:
        parse_download(body(*rows), JANUARY, BOTH)

    assert "2026-0" not in str(failure.value)  # the field is named, its value never quoted


def test_keeps_duplicate_with_matching_values_once() -> None:
    download = body(
        row(fhora="2026-01-10T00:00:00Z", temp="NaN"),
        row(fhora="2026-01-10T00:00:00Z", temp=None),
    )

    observations, _ = parse_download(download, JANUARY, BOTH)

    assert observations == (observation(datetime(2026, 1, 10, tzinfo=UTC), None),)


def test_rejects_duplicate_with_conflicting_values() -> None:
    download = body(
        row(fhora="2026-01-10T00:00:00Z", temp=1.0),
        row(fhora="2026-01-10T00:00:00Z", temp=1.5),
    )

    with pytest.raises(AemetContractError, match="duplicate"):
        parse_download(download, JANUARY, BOTH)


@pytest.mark.parametrize(
    ("bad_row", "field"),
    [
        pytest.param(row(temp=float("inf")), "temp", id="infinite"),
        pytest.param(row(pres=float("nan")), "pres", id="nan-number"),
        pytest.param(row(temp="abc"), "temp", id="text"),
        pytest.param(row(vel="Infinity"), "vel", id="infinity-text"),
        pytest.param(row(temp=True), "temp", id="boolean"),
        pytest.param(row(fhora="2026-01-10T00:05:00Z"), "fhora", id="off-grid"),
        pytest.param(row(fhora="2026-01-10T00:00:00"), "fhora", id="naive"),
        pytest.param(row(fhora="2026-01-10T00:00:00+00:00"), "fhora", id="offset-not-z"),
        pytest.param(row(fhora="2026-01-10T00:00:00.0000001Z"), "fhora", id="sub-microsecond"),
        pytest.param(row(fhora="2026-01-10T00:00:00.000Z"), "fhora", id="fraction"),
        pytest.param(row(fhora="2026-01-10 00:00:00Z"), "fhora", id="space"),
        pytest.param(row(fhora="2026-01-10T00:00Z"), "fhora", id="no-seconds"),
        pytest.param(row(station="89064R"), "identificacion", id="unrequested-station"),
        pytest.param(row(nombre=None), "nombre", id="no-name"),
    ],
)
def test_rejects_row_breaking_the_contract(bad_row: dict[str, Any], field: str) -> None:
    with pytest.raises(AemetContractError, match=field):
        parse_download(body(row(fhora="2026-01-09T00:00:00Z"), bad_row), JANUARY, BOTH)


def test_rejects_station_not_requested_in_this_call() -> None:
    download = body(row(station="89070", nombre="GdC Estacion meteorologica"))

    with pytest.raises(AemetContractError, match="identificacion"):
        parse_download(download, JANUARY, frozenset({JCI}))


def test_rejects_two_names_for_one_station() -> None:
    download = body(
        row(fhora="2026-01-10T00:00:00Z"), row(fhora="2026-01-10T00:10:00Z", nombre="JCI")
    )

    with pytest.raises(AemetContractError, match="nombre"):
        parse_download(download, JANUARY, BOTH)


@pytest.mark.parametrize(
    "missing", [{"temp": "NaN"}, {"temp": None}, {}], ids=["nan-text", "null", "absent"]
)
def test_missing_marker_becomes_none(missing: dict[str, Any]) -> None:
    source = row() | missing
    if not missing:
        del source["temp"]

    observations, _ = parse_download(body(source), JANUARY, BOTH)

    assert observations == (observation(datetime(2026, 1, 10, tzinfo=UTC), None),)


def test_recorded_outage_rows_have_no_values() -> None:
    observations, _ = parse_download(fixture("download_89070_2026-01-10.json"), JANUARY, BOTH)

    outage = [o for o in observations if o.temperature is None]
    assert len(outage) == 15
    assert outage[0] == Observation(
        StationId.GABRIEL_DE_CASTILLA, datetime(2026, 1, 10, 12, 10, tzinfo=UTC), None, None, None
    )
