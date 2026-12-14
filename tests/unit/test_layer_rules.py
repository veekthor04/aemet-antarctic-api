"""Ruff keeps the core pure: no framework, driver or outer layer (TID251)."""

import pytest

from tests.helpers import ruff_codes

CORE_PROBE = "src/aemet_antarctic/core/probe.py"


@pytest.mark.parametrize(
    "statement",
    [
        "import fastapi",
        "from fastapi.routing import APIRouter",
        "import starlette",
        "import httpx",
        "import psycopg",
        "import sqlalchemy",
        "import aemet_antarctic.adapters",
        "from aemet_antarctic.entrypoints import api",
    ],
)
def test_core_import_is_banned(statement: str) -> None:
    source = f'"""Probe."""\n\n{statement}  # noqa: F401\n'

    assert "TID251" in ruff_codes(source, CORE_PROBE)


def test_entrypoint_may_import_framework() -> None:
    source = '"""Probe."""\n\nfrom fastapi import FastAPI\n\nAPP = FastAPI()\n'

    assert ruff_codes(source, "src/aemet_antarctic/entrypoints/probe.py") == set()
