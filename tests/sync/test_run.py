"""One sync run: what it fetches, how gently, what it commits and how it ends (all times UTC)."""

import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.lock import check_session
from aemet_antarctic.adapters.db.store import save_month
from aemet_antarctic.core.observations import MonthWindow, Observation, StationId
from aemet_antarctic.entrypoints import sync
from aemet_antarctic.entrypoints.sync import Ended, from_refusal, main
from aemet_antarctic.logging import JsonFormatter
from tests.api.builders import PATH, app_at_now, problem, serving, window
from tests.helpers import Postgres, api_settings, clear_environment
from tests.sync.builders import (
    KEY,
    NO_DATA,
    START,
    Clock,
    FakeAemet,
    cooldown,
    ledger,
    names,
    new_store,
    ok,
    run,
    status,
    stored_rows,
    success_envelope,
)
from tests.unit.aemet.builders import body, fixture, row

pytestmark = pytest.mark.anyio

SEPTEMBER = datetime(2025, 9, 1, tzinfo=UTC)
OCTOBER = datetime(2025, 10, 1, tzinfo=UTC)
NOVEMBER = datetime(2025, 11, 1, tzinfo=UTC)
DECEMBER = datetime(2025, 12, 1, tzinfo=UTC)


@pytest.fixture
async def engine(postgres: Postgres) -> AsyncIterator[AsyncEngine]:
    engine = new_engine(new_store(postgres))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def aemet() -> FakeAemet:
    return FakeAemet(Clock())


def october_download(aemet: FakeAemet) -> None:
    aemet.envelopes["2025-10"] = [success_envelope("2025-10")]
    aemet.downloads["2025-10"] = ok(fixture("download_89064_89070_2025-10-26.json"))


async def test_first_run_fills_the_store_and_the_next_finds_nothing_due(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    october_download(aemet)

    first = await run(engine, aemet)
    first_months = aemet.months.copy()
    second = await run(engine, aemet)

    assert first is not None
    assert (first.ended, first.exit_status, first.checked) == (Ended.COMPLETE, 0, 3)
    assert first_months == ["2025-11", "2025-10", "2025-09"]
    rows = await stored_rows(engine)
    assert len(rows) == 302
    assert {station for station, _ in rows} == {"89064", "89070"}
    october_checked_at = START + timedelta(seconds=10)  # the next envelope attempt, paced
    september_checked_at = START + timedelta(seconds=20)
    assert await ledger(engine) == [
        ("89064", SEPTEMBER, OCTOBER, september_checked_at),
        ("89064", OCTOBER, NOVEMBER, october_checked_at),
        ("89064", NOVEMBER, START, START),
        ("89070", SEPTEMBER, OCTOBER, september_checked_at),
        ("89070", OCTOBER, NOVEMBER, october_checked_at),
        ("89070", NOVEMBER, START, START),
    ]
    assert second is not None
    assert (second.ended, second.exit_status, second.checked) == (Ended.COMPLETE, 0, 0)
    assert aemet.months == first_months


async def test_a_first_load_covers_the_first_madrid_midnight(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    await run(engine, aemet, history_start=date(2025, 10, 1))

    url = engine.url.render_as_string(hide_password=False)
    settings = api_settings(url).model_copy(update={"history_start": date(2025, 10, 1)})
    async with serving(app_at_now(settings)) as client:
        response = await client.get(
            f"{PATH}?station=89064,89070&start=2025-10-01T00:00:00&end=2025-10-02T00:00:00"
        )

    assert "2025-09" in aemet.months
    assert response.status_code == 200, response.text


async def test_rows_count_only_what_the_store_wrote(engine: AsyncEngine, aemet: FakeAemet) -> None:
    october_download(aemet)

    first = await run(engine, aemet)
    again = await run(engine, aemet, start=date(2025, 10, 1))  # the same October, unchanged

    assert aemet.months == ["2025-11", "2025-10", "2025-09", "2025-10", "2025-11"]
    assert first is not None
    assert first.rows == 302
    assert again is not None
    assert (again.checked, again.rows) == (2, 0)


async def test_hourly_runs_recheck_the_recent_months_every_time(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    await run(engine, aemet)
    aemet.clock.now = START + timedelta(hours=1)  # the next scheduled run

    second = await run(engine, aemet)

    assert aemet.months == ["2025-11", "2025-10", "2025-09", "2025-11", "2025-10"]
    assert second is not None
    assert second.checked == 2


async def test_open_month_covers_only_its_cutoff(engine: AsyncEngine, aemet: FakeAemet) -> None:
    async def envelope_while_time_passes(request: httpx.Request) -> httpx.Response:
        aemet.clock.advance(timedelta(minutes=5))
        return success_envelope("2025-11")

    aemet.envelopes["2025-11"] = [envelope_while_time_passes]
    aemet.downloads["2025-11"] = ok(
        body(
            row("89064", "2025-11-15T11:50:00Z"),
            row("89064", "2025-11-15T12:00:00Z"),
            row("89070", "2025-11-15T12:00:00Z", nombre="GdC Estacion meteorologica"),
        )
    )

    summary = await run(engine, aemet)

    assert summary is not None
    assert summary.ended is Ended.COMPLETE
    assert await stored_rows(engine) == [("89064", datetime(2025, 11, 15, 11, 50, tzinfo=UTC))]
    november = [entry for entry in await ledger(engine) if entry[1] == NOVEMBER]
    assert november == [("89064", NOVEMBER, START, START), ("89070", NOVEMBER, START, START)]
    assert await names(engine) == {"89064": "JCI Estacion meteorologica", "89070": None}


async def test_open_month_coverage_ends_on_a_whole_second_the_api_accepts(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    aemet.clock.now = datetime(2025, 11, 15, 12, 0, 30, 537474, tzinfo=UTC)

    await run(engine, aemet)
    settings = api_settings(engine.url.render_as_string(hide_password=False))
    query = {"station": "89064", "start": "2025-11-15T10:00:00Z", "end": "2025-11-15T13:00:00Z"}
    async with serving(app_at_now(settings)) as client:
        not_ready = await client.get(PATH, params=query)
        [missing] = problem(not_ready, 503, "data_not_ready")["windows"]
        resent = await client.get(PATH, params=query | {"end": missing["start"]})

    november = [entry[2] for entry in await ledger(engine) if entry[1] == NOVEMBER]
    assert november == [datetime(2025, 11, 15, 12, 0, 30, tzinfo=UTC)] * 2
    assert missing == window("89064", "2025-11-15T13:00:30+01:00", "2025-11-15T14:00:00+01:00")
    assert resent.status_code == 200, resent.text


async def test_run_in_a_months_first_second_leaves_that_month_to_the_next(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    earlier = datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
    async with engine.begin() as conn:
        for month in (9, 10):
            older = MonthWindow.of(2026, month)
            fetch = MonthFetch((), {}, frozenset(StationId), None)
            await save_month(conn, older, fetch, checked_until=older.end, now=earlier)
    aemet.clock.now = datetime(2026, 12, 1, 0, 0, 0, 400000, tzinfo=UTC)

    summary = await run(engine, aemet, history_start=date(2026, 10, 1))

    assert summary is not None
    assert (summary.ended, summary.exit_status, summary.checked) == (Ended.COMPLETE, 0, 1)
    assert aemet.months == ["2026-11"]
    november_end = datetime(2026, 12, 1, tzinfo=UTC)
    assert [e[2] for e in await ledger(engine) if e[1] >= datetime(2026, 11, 1, tzinfo=UTC)] == [
        november_end
    ] * 2


async def test_envelope_attempts_are_paced_with_retries(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    aemet.envelopes["2025-11"] = [status(503), status(503), success_envelope("2025-11")]
    aemet.envelopes["2025-10"] = [success_envelope("2025-10", **{"Retry-After": "30"})]
    aemet.downloads["2025-11"] = ok(body(row("89064", "2025-11-15T11:00:00Z")))
    aemet.downloads["2025-10"] = ok(fixture("download_89064_89070_2025-10-26.json"))

    summary = await run(engine, aemet, history_start=date(2025, 9, 1))

    assert aemet.months == ["2025-11", "2025-11", "2025-11", "2025-10", "2025-09", "2025-08"]
    gaps = [later - earlier for earlier, later in zip(aemet.times, aemet.times[1:], strict=False)]
    assert all(gap >= timedelta(seconds=10) for gap in gaps)
    assert gaps[0] >= timedelta(seconds=10)
    assert gaps[1] >= timedelta(seconds=20)
    assert gaps[3] >= timedelta(seconds=30)
    assert summary is not None
    assert (summary.ended, summary.checked) == (Ended.COMPLETE, 4)
    assert {entry[1] for entry in await ledger(engine)} == {
        datetime(2025, 8, 1, tzinfo=UTC),
        SEPTEMBER,
        OCTOBER,
        NOVEMBER,
    }


async def test_repeated_unavailability_stops_the_run(engine: AsyncEngine, aemet: FakeAemet) -> None:
    aemet.envelopes["2025-11"] = [status(503)]

    summary = await run(engine, aemet)

    assert aemet.months == ["2025-11"] * 4
    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.OUTAGE, 1)
    assert summary.first_unprocessed == MonthWindow.of(2025, 11)
    assert await ledger(engine) == []
    assert await stored_rows(engine) == []


async def test_long_pause_is_stored_and_honoured(engine: AsyncEngine, aemet: FakeAemet) -> None:
    aemet.envelopes["2025-11"] = [status(429, **{"Retry-After": "3600"})]

    summary = await run(engine, aemet)
    aemet.clock.advance(timedelta(minutes=30))
    second = await run(engine, aemet)

    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.PAUSED, 0)
    assert await cooldown(engine) == datetime(2025, 11, 15, 13, 0, tzinfo=UTC)
    assert second is None
    assert aemet.months == ["2025-11"]


async def test_stored_pause_is_capped_at_a_day(
    engine: AsyncEngine, aemet: FakeAemet, caplog: pytest.LogCaptureFixture
) -> None:
    aemet.envelopes["2025-11"] = [status(429, **{"Retry-After": "86400000"})]  # 1000 days

    summary = await run(engine, aemet)

    assert summary is not None
    assert summary.ended is Ended.PAUSED
    assert await cooldown(engine) == datetime(2025, 11, 16, 12, 0, tzinfo=UTC)
    assert any(
        r.levelno == logging.WARNING
        and "1000 days" in r.getMessage()  # what AEMET asked for
        and "2025-11-16" in r.getMessage()  # what was stored
        for r in caplog.records
    )


async def test_pause_to_the_end_of_the_calendar_is_capped_without_overflow(
    engine: AsyncEngine, aemet: FakeAemet, caplog: pytest.LogCaptureFixture
) -> None:
    async def to_the_end_of_time(request: httpx.Request) -> httpx.Response:
        aemet.clock.advance(timedelta(seconds=5))  # the pause is stored a little later
        return status(429, **{"Retry-After": "Fri, 31 Dec 9999 23:59:59 GMT"})

    aemet.envelopes["2025-11"] = [to_the_end_of_time]
    caplog.set_level(logging.INFO)

    summary = await run(engine, aemet)

    assert summary is not None
    assert summary.ended is Ended.PAUSED
    assert await cooldown(engine) == datetime(2025, 11, 16, 12, 0, 5, tzinfo=UTC)
    assert any(getattr(r, "ended", None) == "paused" for r in caplog.records)


async def test_short_pause_is_waited_out_in_the_same_run(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    aemet.envelopes["2025-11"] = [status(429, **{"Retry-After": "30"}), NO_DATA]

    summary = await run(engine, aemet)

    assert aemet.months[:2] == ["2025-11", "2025-11"]
    assert aemet.times[1] - aemet.times[0] >= timedelta(seconds=30)
    assert summary is not None
    assert (summary.ended, summary.checked) == (Ended.COMPLETE, 3)
    assert await cooldown(engine) is None


async def test_successful_fetch_with_a_long_pause_is_committed_first(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    aemet.envelopes["2025-11"] = [success_envelope("2025-11")]
    aemet.downloads["2025-11"] = ok(
        body(row("89064", "2025-11-15T11:00:00Z")), **{"Retry-After": "3600"}
    )

    summary = await run(engine, aemet)

    assert aemet.months == ["2025-11"]
    assert await stored_rows(engine) == [("89064", datetime(2025, 11, 15, 11, 0, tzinfo=UTC))]
    assert await cooldown(engine) == datetime(2025, 11, 15, 13, 0, tzinfo=UTC)
    assert summary is not None
    assert (summary.ended, summary.checked, summary.exit_status) == (Ended.PAUSED, 1, 0)
    assert summary.first_unprocessed == MonthWindow.of(2025, 10)


async def test_auth_failure_stops_and_bad_month_is_skipped(
    engine: AsyncEngine, aemet: FakeAemet, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    aemet.envelopes["2025-11"] = [status(401)]

    summary = await run(engine, aemet)

    assert aemet.months == ["2025-11"]
    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.AUTH_FAILED, 1)
    assert await ledger(engine) == []
    assert any(
        r.levelno == logging.ERROR and getattr(r, "ended", None) == "auth_failed"
        for r in caplog.records
    )
    assert KEY not in caplog.text


async def test_malformed_month_is_skipped_and_later_months_continue(
    engine: AsyncEngine, aemet: FakeAemet, caplog: pytest.LogCaptureFixture
) -> None:
    earlier = datetime(2025, 11, 15, 10, 0, tzinfo=UTC)
    reading = Observation(StationId.JUAN_CARLOS_I, datetime(2025, 11, 2, tzinfo=UTC), 1.0, 2.0, 3.0)
    async with engine.begin() as conn:
        fetch = MonthFetch((reading,), {StationId.JUAN_CARLOS_I: "JCI"}, frozenset(), None)
        await save_month(conn, MonthWindow.of(2025, 11), fetch, checked_until=earlier, now=earlier)
    aemet.envelopes["2025-11"] = [success_envelope("2025-11")]
    aemet.downloads["2025-11"] = ok(body(row("89064", "2025-11-15T11:05:00Z")))  # off the grid
    october_download(aemet)

    summary = await run(engine, aemet)

    assert aemet.months == ["2025-11", "2025-10", "2025-09"]
    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.COMPLETE, 1)
    assert summary.failed == (MonthWindow.of(2025, 11),)
    assert any(r.levelno == logging.WARNING and "2025-11" in r.getMessage() for r in caplog.records)
    rows = await stored_rows(engine)
    assert [r for r in rows if r[1] >= NOVEMBER] == [("89064", reading.observed_at)]
    assert len(rows) == 303
    assert [e for e in await ledger(engine) if e[1] == NOVEMBER] == [
        ("89064", NOVEMBER, earlier, earlier)
    ]


async def test_wrong_month_answer_fails_the_month_and_keeps_its_coverage(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    earlier = datetime(2025, 11, 15, 10, 0, tzinfo=UTC)
    async with engine.begin() as conn:
        fetch = MonthFetch((), {}, frozenset(StationId), None)
        await save_month(conn, MonthWindow.of(2025, 10), fetch, checked_until=NOVEMBER, now=earlier)
    for month in ("2025-10", "2025-09"):  # one checked before, one never
        aemet.envelopes[month] = [success_envelope(month)]
        aemet.downloads[month] = ok(body(row("89064", "2026-01-10T00:00:00Z")))

    summary = await run(engine, aemet)

    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.COMPLETE, 1)
    assert summary.failed == (MonthWindow.of(2025, 10), MonthWindow.of(2025, 9))
    assert await stored_rows(engine) == []
    assert await ledger(engine) == [
        ("89064", OCTOBER, NOVEMBER, earlier),
        ("89064", NOVEMBER, START, START),
        ("89070", OCTOBER, NOVEMBER, earlier),
        ("89070", NOVEMBER, START, START),
    ]


async def test_sync_logs_are_json_with_summary_fields(
    engine: AsyncEngine, aemet: FakeAemet, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    aemet.envelopes["2025-11"] = [success_envelope("2025-11")]
    aemet.downloads["2025-11"] = ok(body(row("89064", "2025-11-15T11:05:00Z")))  # off the grid
    october_download(aemet)

    await run(engine, aemet)

    formatter = JsonFormatter()
    lines = [formatter.format(record) for record in caplog.records]
    assert all("\n" not in line for line in lines)
    entries = [json.loads(line) for line in lines]
    [summary] = [entry for entry in entries if "ended" in entry]
    assert summary["ended"] == "complete"
    assert (summary["checked"], summary["not_started"]) == (2, 0)
    assert summary["rows"] == 302  # October's recorded readings, both stations
    [run_id] = {entry.get("run_id") for entry in entries if entry["logger"] == sync.__name__}
    assert isinstance(run_id, str)
    assert re.fullmatch(r"[0-9a-f]{32}", run_id)
    assert summary["failed"] == ["2025-11"]
    assert summary["first_unprocessed"] is None
    assert isinstance(summary["elapsed_seconds"], float)
    assert summary["elapsed_seconds"] >= 0
    assert "complete" not in summary["message"]
    assert all(KEY not in line and "opendata.aemet.es/sh/" not in line for line in lines)


@pytest.mark.usefixtures("restored_root_logger")
def test_sync_main_logs_json(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_environment(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody:none@db.invalid:5432/none")
    monkeypatch.setenv("AEMET_API_KEY", KEY)
    monkeypatch.setenv("LOG_LEVEL", "debug")

    async def no_run(*_: object) -> None:
        return None

    monkeypatch.setattr(sync, "_run", no_run)

    assert main(["once"]) == 0
    root = logging.getLogger()
    assert root.level == logging.DEBUG
    assert [type(handler.formatter) for handler in root.handlers] == [JsonFormatter]


async def test_deadline_stops_new_work_and_the_next_run_resumes(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    async def slow_no_data(request: httpx.Request) -> httpx.Response:
        aemet.clock.advance(timedelta(minutes=20))
        return NO_DATA

    for month in ("2025-07", "2025-08", "2025-09", "2025-10", "2025-11"):
        aemet.envelopes[month] = [slow_no_data]
    history = date(2025, 8, 1)  # July, the month before, is fetched as well

    summary = await run(engine, aemet, history_start=history)
    first_months = aemet.months.copy()
    resumed = await run(engine, aemet, history_start=history)

    assert first_months == ["2025-11", "2025-10", "2025-09"]
    assert summary is not None
    assert (summary.ended, summary.exit_status, summary.checked) == (Ended.DEADLINE, 0, 3)
    assert (summary.not_started, summary.first_unprocessed) == (2, MonthWindow.of(2025, 8))
    assert aemet.months[3:] == ["2025-11", "2025-08", "2025-07"]
    assert resumed is not None
    assert (resumed.ended, resumed.checked) == (Ended.COMPLETE, 3)


async def test_no_month_starts_after_the_deadline_even_after_a_wait(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    async def slow_envelope(request: httpx.Request) -> httpx.Response:
        aemet.clock.advance(timedelta(minutes=49, seconds=30))
        return success_envelope("2025-11")

    aemet.envelopes["2025-11"] = [slow_envelope]
    aemet.downloads["2025-11"] = ok(
        body(row("89064", "2025-11-15T11:00:00Z")), **{"Retry-After": "60"}
    )

    summary = await run(engine, aemet)

    assert aemet.months == ["2025-11"]
    assert summary is not None
    assert (summary.ended, summary.checked, summary.not_started) == (Ended.DEADLINE, 1, 2)
    assert summary.first_unprocessed == MonthWindow.of(2025, 10)


def slow_first_session_checks(monkeypatch: pytest.MonkeyPatch, clock: Clock, slow: int) -> None:
    """The run's first `slow` liveness checks each take 8 s by the injected clock."""
    calls = 0

    async def slow_check(conn: AsyncConnection) -> None:
        nonlocal calls
        calls += 1
        if calls <= slow:
            clock.advance(timedelta(seconds=8))
        await check_session(conn)

    monkeypatch.setattr(sync, "check_session", slow_check)


async def test_slow_session_check_never_shortens_the_gap_between_envelopes(
    engine: AsyncEngine, aemet: FakeAemet, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow_first_session_checks(monkeypatch, aemet.clock, slow=1)

    await run(engine, aemet)

    assert aemet.months == ["2025-11", "2025-10", "2025-09"]
    assert aemet.times[1] - aemet.times[0] >= timedelta(seconds=10)


async def test_slow_session_check_never_starts_a_month_after_the_deadline(
    engine: AsyncEngine, aemet: FakeAemet, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow_envelope(request: httpx.Request) -> httpx.Response:
        aemet.clock.advance(timedelta(minutes=49, seconds=47))  # ends at 49:55, after an 8 s check
        return NO_DATA

    aemet.envelopes["2025-11"] = [slow_envelope]
    slow_first_session_checks(monkeypatch, aemet.clock, slow=2)

    summary = await run(engine, aemet)

    assert aemet.months == ["2025-11"]
    assert summary is not None
    assert (summary.ended, summary.not_started) == (Ended.DEADLINE, 2)


async def test_malformed_month_with_a_long_pause_still_counts_as_failed(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    aemet.envelopes["2025-11"] = [success_envelope("2025-11")]
    aemet.downloads["2025-11"] = ok(
        body(row("89064", "2025-11-15T11:05:00Z")), **{"Retry-After": "120"}
    )

    summary = await run(engine, aemet)

    assert summary is not None
    assert (summary.ended, summary.failed) == (Ended.PAUSED, (MonthWindow.of(2025, 11),))
    assert summary.exit_status == 1
    assert summary.first_unprocessed == MonthWindow.of(2025, 10)
    assert await cooldown(engine) == START + timedelta(seconds=120)


async def test_interrupted_repair_names_the_first_unprocessed_month(
    engine: AsyncEngine, aemet: FakeAemet
) -> None:
    async def slower_no_data(request: httpx.Request) -> httpx.Response:
        aemet.clock.advance(timedelta(minutes=30))
        return NO_DATA

    for month in ("2025-09", "2025-10", "2025-11"):
        aemet.envelopes[month] = [slower_no_data]

    summary = await run(engine, aemet, history_start=date(2025, 7, 1), start=date(2025, 9, 1))

    assert aemet.months == ["2025-09", "2025-10"]
    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.DEADLINE, 0)
    assert (summary.not_started, summary.first_unprocessed) == (1, MonthWindow.of(2025, 11))


@pytest.mark.parametrize(
    ("start", "reason"),
    [
        ("2025-06", "before HISTORY_START (2025-07)"),
        ("2025-13", "expected a month as YYYY-MM"),
        ("2099-01", "after the current UTC month"),
    ],
)
def test_from_outside_the_history_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], start: str, reason: str
) -> None:
    clear_environment(monkeypatch)
    # Unreachable on purpose: a usage error must come before any connection or request.
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody:none@db.invalid:5432/none")
    monkeypatch.setenv("AEMET_API_KEY", KEY)
    monkeypatch.setenv("HISTORY_START", "2025-07")

    with pytest.raises(SystemExit) as exit_info:
        main(["once", "--from", start])

    assert exit_info.value.code == 2
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize(
    ("now", "refused"),
    [
        (datetime(2025, 11, 1, 0, 0, 0, tzinfo=UTC), True),  # nothing in November to check yet
        (datetime(2025, 11, 1, 0, 0, 0, 400000, tzinfo=UTC), True),  # coverage is whole seconds
        (datetime(2025, 11, 1, 0, 0, 1, tzinfo=UTC), False),
    ],
)
def test_from_the_current_month_waits_for_its_first_second_to_pass(
    now: datetime, refused: bool
) -> None:
    refusal = from_refusal(date(2025, 11, 1), date(2025, 7, 1), now)

    assert (refusal is not None) == refused
