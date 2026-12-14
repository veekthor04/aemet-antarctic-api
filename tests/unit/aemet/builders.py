"""Plain builders for AEMET download rows and bodies."""

import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "aemet"


def row(
    station: str = "89064",
    fhora: str = "2026-01-10T00:00:00Z",
    nombre: str | None = "JCI Estacion meteorologica",
    **values: Any,
) -> dict[str, Any]:
    """One download row; `temp`, `pres` and `vel` default to 1.0, 2.0 and 3.0 unless given."""
    return {
        "identificacion": station,
        "nombre": nombre,
        "fhora": fhora,
        "temp": 1.0,
        "pres": 2.0,
        "vel": 3.0,
        "hr": 90.0,
    } | values


def body(*rows: dict[str, Any]) -> bytes:
    """A download body as AEMET sends it: a JSON list in ISO-8859-15."""
    return json.dumps(list(rows), ensure_ascii=False).encode("iso-8859-15")


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()
