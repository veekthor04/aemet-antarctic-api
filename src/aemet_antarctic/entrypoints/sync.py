"""Sync AEMET into the store: `python -m aemet_antarctic.entrypoints.sync once [--from YYYY-MM]`.

One bounded, resumable run: it takes the session lock, respects AEMET's stored cooldown, fetches
the due station-months in the design's order, paced and with bounded retries, and commits each
success with its coverage. The next run resumes from the ledger.
"""

import argparse
import logging
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Final, TypeGuard

import anyio
import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from aemet_antarctic.adapters.aemet.client import MonthFetch, fetch_month, new_client
from aemet_antarctic.adapters.aemet.errors import (
    AemetAuthError,
    AemetContractError,
    AemetError,
    AemetRateLimitedError,
    AemetUnavailableError,
)
from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.lock import check_session, session_lock
from aemet_antarctic.adapters.db.reads import read_cooldown, read_success_times
from aemet_antarctic.adapters.db.store import save_cooldown, save_month
from aemet_antarctic.core.observations import MonthWindow
from aemet_antarctic.core.plan import MonthWork, configured_months, plan_from, plan_run
from aemet_antarctic.logging import configure_logging
from aemet_antarctic.settings import SyncSettings, parse_month

RUN_BUDGET: Final = timedelta(minutes=50)  # no month starts after this; runs are hourly
ATTEMPT_SPACING: Final = timedelta(seconds=10)  # six envelope attempts a minute, retries included
# The waits before attempts 2, 3 and 4 of a month; their count bounds the attempts.
BACKOFFS: Final = (timedelta(seconds=10), timedelta(seconds=20), timedelta(seconds=40))
LONGEST_WAIT_IN_RUN: Final = timedelta(seconds=60)  # a longer Retry-After pauses the source
LONGEST_STORED_PAUSE: Final = timedelta(hours=24)  # Q3: a bad header cannot stop syncing for good

log = logging.getLogger(__name__)
# The current run's ID, put on every line this module logs while the run lasts.
_run_id: ContextVar[str] = ContextVar("sync_run_id")


def _add_run_id(record: logging.LogRecord) -> bool:
    if (run_id := _run_id.get(None)) is not None:
        record.run_id = run_id
    return True


log.addFilter(_add_run_id)

type Clock = Callable[[], datetime]
type Sleep = Callable[[float], Awaitable[None]]


class Ended(StrEnum):
    """How a run ended."""

    COMPLETE = "complete"
    DEADLINE = "deadline"
    PAUSED = "paused"
    AUTH_FAILED = "auth_failed"
    OUTAGE = "outage"
    ABORTED = "aborted"


NEEDS_A_PERSON: Final = frozenset({Ended.AUTH_FAILED, Ended.OUTAGE, Ended.ABORTED})


@dataclass(frozen=True, slots=True)
class RunSummary:
    """What a run did, for its one summary line and its exit status."""

    ended: Ended
    checked: int
    rows: int  # readings the run wrote, new or changed
    failed: tuple[MonthWindow, ...]
    not_started: int
    first_unprocessed: MonthWindow | None
    elapsed: timedelta

    @property
    def exit_status(self) -> int:
        """`1` when a person should look: a month failed, or the run could not go on."""
        return 1 if self.failed or self.ended in NEEDS_A_PERSON else 0


@dataclass(slots=True)
class _Pacer:
    """When the next envelope attempt may start: spacing, backoff and AEMET's own short waits."""

    clock: Clock
    sleep: Sleep
    next_at: datetime

    async def wait_turn(self) -> None:
        """Sleep until the next slot."""
        if (wait := self.next_at - self.clock()) > timedelta(0):
            await self.sleep(wait.total_seconds())

    def start(self) -> datetime:
        """Take the slot now: the attempt's start, and the next slot after the spacing."""
        now = self.clock()
        self.next_at = now + ATTEMPT_SPACING
        return now

    def hold(self, wait: timedelta | None) -> None:
        """Start nothing sooner than `wait` from now."""
        if wait is not None:
            self.next_at = max(self.next_at, self.clock() + wait)


@dataclass(slots=True)
class _Progress:
    """A run's work list and how far it got, kept even when the store fails mid-run."""

    plan: tuple[MonthWork, ...] = ()
    started: int = 0
    checked: list[MonthWindow] = field(default_factory=list)
    failed: list[MonthWindow] = field(default_factory=list)
    rows: int = 0

    def summary(self, ended: Ended, elapsed: timedelta) -> RunSummary:
        processed = len(self.checked) + len(self.failed)
        return RunSummary(
            ended=ended,
            checked=len(self.checked),
            rows=self.rows,
            failed=tuple(self.failed),
            not_started=len(self.plan) - self.started,
            first_unprocessed=self.plan[processed].window if processed < len(self.plan) else None,
            elapsed=elapsed,
        )


async def run_once(
    engine: AsyncEngine,
    client: httpx.AsyncClient,
    api_key: str,
    *,
    history_start: date,
    start: date | None,
    clock: Clock,
    sleep: Sleep,
) -> RunSummary | None:
    """Run one sync; its summary, or `None` when it did nothing (lock held, cooldown active).

    `start` is `--from`'s month: every month from it on is rechecked, due or not.
    """
    token = _run_id.set(uuid.uuid4().hex)
    try:
        started_at = clock()
        progress = _Progress()
        try:
            async with session_lock(engine) as conn:
                if conn is None:
                    log.info("another sync holds the lock; nothing to do")
                    return None
                async with conn.begin():
                    not_before = await read_cooldown(conn)
                    ledger = await read_success_times(conn)
                if not_before is not None and not_before > clock():
                    log.info(
                        "AEMET asked for a pause until %s; nothing to do", not_before.isoformat()
                    )
                    return None
                months = configured_months(history_start, started_at)
                if start is None:
                    progress.plan = plan_run(months, ledger, started_at)
                else:
                    progress.plan = plan_from(months, MonthWindow.of(start.year, start.month))
                pacer = _Pacer(clock, sleep, started_at)
                ended = await _work_through(conn, client, api_key, pacer, progress, started_at)
        except SQLAlchemyError, ValueError:
            # The store is the one thing a run can't work around; a bad value for it is a bug.
            log.exception("the store failed; the run stops and commits nothing more")
            ended = Ended.ABORTED
        summary = progress.summary(ended, clock() - started_at)
        _log_summary(summary)
        return summary
    finally:
        _run_id.reset(token)


async def _work_through(
    conn: AsyncConnection,
    client: httpx.AsyncClient,
    api_key: str,
    pacer: _Pacer,
    progress: _Progress,
    started_at: datetime,
) -> Ended:
    """Fetch and commit the planned months in order until done or a stop; how the run ended."""
    clock = pacer.clock
    for work in progress.plan:
        first_slot = await _next_attempt(conn, pacer)
        if first_slot - started_at >= RUN_BUDGET:  # after every wait, just before the request
            return Ended.DEADLINE
        progress.started += 1
        try:
            fetch, cutoff = await _fetch_with_retries(
                conn, client, api_key, work, pacer, first_slot
            )
        except AemetError as error:
            log.warning("%s failed: %s", _label(work.window), error)
            if isinstance(error, AemetContractError):  # failed, even if a pause stops the run
                progress.failed.append(work.window)
            if _too_long(error.retry_after):
                await _pause(conn, clock(), error.retry_after)
            if (ended := _stop_for(error)) is not None:
                return ended
            pacer.hold(error.retry_after)
            continue
        progress.rows += await _commit(conn, work, fetch, cutoff)
        progress.checked.append(work.window)
        if _too_long(fetch.retry_after):
            await _pause(conn, clock(), fetch.retry_after)
            return Ended.PAUSED
        pacer.hold(fetch.retry_after)
    return Ended.COMPLETE


def _stop_for(error: AemetError) -> Ended | None:
    """How an AEMET error ends the run; `None` when only its month is skipped."""
    match error:
        case AemetAuthError():
            return Ended.AUTH_FAILED
        case _ if _too_long(error.retry_after):
            return Ended.PAUSED
        case AemetContractError():  # this month only: later months continue
            return None
        case _:  # every attempt failed as unavailable or rate limited
            return Ended.OUTAGE


async def _fetch_with_retries(
    conn: AsyncConnection,
    client: httpx.AsyncClient,
    api_key: str,
    work: MonthWork,
    pacer: _Pacer,
    first_slot: datetime,
) -> tuple[MonthFetch, datetime]:
    """The month's fetch and the time its successful attempt started (the cutoff).

    The first attempt starts at `first_slot`, already waited for; each retry waits its turn.
    """
    backoffs = iter(BACKOFFS)
    cutoff = first_slot
    while True:
        try:
            fetch = await fetch_month(client, api_key, work.window, work.stations, now=cutoff)
        except (AemetUnavailableError, AemetRateLimitedError) as error:
            backoff = next(backoffs, None)
            if backoff is None or _too_long(error.retry_after):
                raise
            log.info("%s: retrying after %s", _label(work.window), error)
            pacer.hold(max(backoff, error.retry_after or backoff))
            cutoff = await _next_attempt(conn, pacer)
        else:
            return fetch, cutoff


async def _next_attempt(conn: AsyncConnection, pacer: _Pacer) -> datetime:
    """Wait for the pacing slot, check the session, then start; the time the attempt starts.

    The check comes after the wait, so a session lost while sleeping is caught, and the start
    is taken after the check, so a slow check never shortens the gap between envelopes.
    """
    await pacer.wait_turn()
    await check_session(conn)  # never call AEMET for a session that lost the lock
    return pacer.start()


async def _commit(
    conn: AsyncConnection, work: MonthWork, fetch: MonthFetch, cutoff: datetime
) -> int:
    """Store the month in one transaction; an open month covers only what its cutoff checked.

    Coverage is rounded down to a whole second, so callers can send it back in the API's exact
    time form. The number of readings the store wrote, new or changed.
    """
    checked_until = min(work.window.end, cutoff.replace(microsecond=0))
    kept = tuple(o for o in fetch.observations if o.observed_at < checked_until)
    with_rows = {o.station_id for o in kept}
    covered = MonthFetch(
        kept,
        {station: name for station, name in fetch.names.items() if station in with_rows},
        fetch.stations - with_rows,
        fetch.retry_after,
    )
    async with conn.begin():
        return await save_month(conn, work.window, covered, checked_until=checked_until, now=cutoff)


async def _pause(conn: AsyncConnection, now: datetime, wait: timedelta) -> None:
    """Store AEMET's long pause, at most a day, in its own short transaction."""
    until = now + min(wait, LONGEST_STORED_PAUSE)  # capped first: `now + wait` may overflow
    if wait > LONGEST_STORED_PAUSE:
        log.warning(
            "AEMET asked for a pause of %s; storing until %s, the longest allowed",
            wait,
            until.isoformat(),
        )
    async with conn.begin():
        await save_cooldown(conn, until)


def _too_long(wait: timedelta | None) -> TypeGuard[timedelta]:
    return wait is not None and wait > LONGEST_WAIT_IN_RUN


def _label(window: MonthWindow | None) -> str:
    """A month as `YYYY-MM` in logs; `-` for none."""
    return "-" if window is None else f"{window.start:%Y-%m}"


def _log_summary(summary: RunSummary) -> None:
    """One line whose fields are JSON keys, typed for log queries."""
    first = summary.first_unprocessed
    log.log(
        logging.ERROR if summary.exit_status else logging.INFO,
        "sync run ended",
        extra={
            "ended": str(summary.ended),
            "checked": summary.checked,
            "rows": summary.rows,
            "failed": [_label(window) for window in summary.failed],
            "not_started": summary.not_started,
            "first_unprocessed": None if first is None else _label(first),
            "elapsed_seconds": summary.elapsed.total_seconds(),
        },
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command, read the settings once and run; the process's exit status."""
    parser = argparse.ArgumentParser(prog="sync", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    once = commands.add_parser("once", help="run one sync")
    once.add_argument(
        "--from",
        dest="start",
        type=_month_argument,
        metavar="YYYY-MM",
        help="recheck from this month",
    )
    args = parser.parse_args(argv)
    settings = SyncSettings()
    now = datetime.now(UTC)
    if args.start is not None and (
        refusal := from_refusal(args.start, settings.history_start, now)
    ):
        parser.error(refusal)
    configure_logging(settings.log_level)
    summary = anyio.run(_run, settings, args.start)
    return 0 if summary is None else summary.exit_status


def from_refusal(start: date, history_start: date, now: datetime) -> str | None:
    """Why `--from start` is out of bounds at `now`, or `None` when a run can plan it."""
    if start < history_start:
        return f"--from is before HISTORY_START ({history_start:%Y-%m})"
    # The months a run would plan, so the bound and the plan agree, even in a month's first second.
    if all(month.start.date() != start for month in configured_months(history_start, now)):
        return "--from is after the current UTC month"
    return None


def _month_argument(text: str) -> date:
    """`parse_month` for argparse, which shows an `ArgumentTypeError`'s reason but not others'."""
    try:
        return parse_month(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


async def _run(settings: SyncSettings, start: date | None) -> RunSummary | None:
    engine = new_engine(settings.database_url.get_secret_value())
    try:
        async with new_client() as client:
            return await run_once(
                engine,
                client,
                settings.aemet_api_key.get_secret_value(),
                history_start=settings.history_start,
                start=start,
                clock=lambda: datetime.now(UTC),
                sleep=anyio.sleep,
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
