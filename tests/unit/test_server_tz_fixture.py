"""`server_tz` sets the process time zone for one test and restores it afterwards."""

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.helpers import run_child_pytest

# 2024-01-15T00:00:00Z, southern summer: Chatham is on daylight time, UTC+13:45.
SUMMER_INSTANT = 1_705_276_800
CHATHAM_SUMMER_OFFSET = 13 * 3600 + 45 * 60

RESTORE_PROBE = f"""
import os
import time

BEFORE = (os.environ.get("TZ"), time.tzname, time.localtime({SUMMER_INSTANT}).tm_gmtoff)

def test_a_changes_zone(server_tz) -> None:
    server_tz("Pacific/Chatham")
    assert time.localtime({SUMMER_INSTANT}).tm_gmtoff == {CHATHAM_SUMMER_OFFSET}

def test_b_sees_earlier_zone() -> None:
    assert (os.environ.get("TZ"), time.tzname, time.localtime({SUMMER_INSTANT}).tm_gmtoff) == BEFORE
"""


def test_server_tz_sets_local_offset(server_tz: Callable[[str], None]) -> None:
    server_tz("Pacific/Chatham")

    assert time.localtime(SUMMER_INSTANT).tm_gmtoff == CHATHAM_SUMMER_OFFSET
    assert time.tzname == ("+1245", "+1345")  # set only by time.tzset(), unlike localtime()


@pytest.mark.parametrize("earlier_env", [{}, {"TZ": "Europe/Madrid"}], ids=["unset", "madrid"])
def test_server_tz_restores_zone_for_next_test(earlier_env: dict[str, str], tmp_path: Path) -> None:
    result = run_child_pytest(RESTORE_PROBE, tmp_path, env=earlier_env)

    assert result.returncode == 0, result.stdout
    assert "2 passed" in result.stdout
