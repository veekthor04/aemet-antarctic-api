"""Opt-in check that AEMET still keeps the recorded contract: `uv run --locked pytest -m live`."""

import os
from datetime import UTC, datetime

import pytest

from aemet_antarctic.adapters.aemet.client import MonthFetch, fetch_month, new_client
from aemet_antarctic.core.observations import MonthWindow, StationId

pytestmark = [pytest.mark.live, pytest.mark.anyio]


async def fetch(window: MonthWindow) -> MonthFetch:
    api_key = os.environ.get("AEMET_API_KEY")
    if not api_key:
        pytest.fail("the live check needs AEMET_API_KEY in the environment")
    async with new_client() as client:
        return await fetch_month(client, api_key, window, StationId, now=datetime.now(UTC))


async def test_month_with_data_returns_both_stations() -> None:
    # A disallowed download host would raise AemetContractError before any download.
    result = await fetch(MonthWindow.of(2026, 1))

    assert {o.station_id for o in result.observations} == set(StationId)
    assert result.names.keys() == set(StationId)
    assert result.empty == frozenset()


async def test_month_without_data_is_empty() -> None:
    result = await fetch(MonthWindow.of(2026, 6))

    assert result.observations == ()
    assert result.empty == set(StationId)
