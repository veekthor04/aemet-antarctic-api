# F06-sync-once: one bounded, resumable sync run

Status: done
Depends on: F05-raw-endpoint
Build plan step: 4 of `docs/design.html`

## Outcome

For the operator, and through the store for every caller. F01 can fetch a month and F04 can store it, but nothing decides what to fetch or does it. After F06:
- `python -m aemet_antarctic.entrypoints.sync once` runs one sync: it takes the database lock, respects AEMET's stored cooldown, picks the due station-months in the design's order, fetches each at most once with paced, bounded retries, and commits each success through F04's `save_month`.
- `sync once --from YYYY-MM` rechecks that month through the current month.
- A run stops on its own after 50 minutes, an authentication failure, a source-wide outage or a long server-directed pause, and logs an honest summary. The next run resumes from the ledger.

Why it matters: this is what fills the store the API reads, and it is the one process that talks to AEMET, so it carries the "be gentle with AEMET" promise.

Not in scope:
- running it on a schedule: compose's `sync` service and supercronic (the next spec, F07);
- structured JSON logs and request IDs (step 5); this run logs plain lines through `logging`;
- alerts and metrics (deployment notes).

Design doc: the edit in Q2.

### What gets built

- **Settings (`settings.py`):** `SyncSettings`: `database_url` (`SecretStr`), `aemet_api_key` (`SecretStr`), `history_start` and `log_level`, with `history_start`'s rules shared with `ApiSettings` (one definition; Conventions: Reuse).
- **Plan (core, pure):** `plan_run(months, ledger, now) -> tuple[MonthWork, ...]`, where `months` are the configured UTC months (`history_start` to the current month), `ledger` maps `(station, month_start)` to its `last_success_at`, and `MonthWork` is a month with the stations to request for it. Rules (design: First load and ongoing sync):
  - a station-month with no ledger row is unknown and always eligible;
  - the current and previous UTC months are due 55 minutes after `last_success_at`; older months after seven days minus five minutes (an hour and seven days, each with five minutes' slack for scheduler jitter, Q2; at exactly that age they are due);
  - order: due or unknown current and previous months (current first); then older months with any never-acquired station, newest first; then the other due months, oldest `last_success_at` first;
  - each month appears once, requesting only its eligible stations (one combined request, D33).
  `plan_from(months, start)` lists every month from `start` to the current month, oldest first, for both stations, whether due or not.
- **Run (`entrypoints/sync.py`):** `main()` reads `SyncSettings()` once and parses `once [--from YYYY-MM]` with `argparse`; `run_once(...)` does the work and takes the engine, the AEMET client, the key, the plan inputs, a clock and a sleep, so tests inject time and never sleep. In order:
  1. **Lock:** on one connection held for the whole run, `pg_try_advisory_lock` with a fixed key. If another run holds it, log and exit `0` without calling AEMET. The run never reconnects: if that connection fails, the run aborts, so nothing commits through a replacement session (design: Source protection).
  2. **Cooldown:** read `source_state.upstream_not_before`; if it is after now, log and exit `0` without calling AEMET.
  3. **Plan:** read the ledger and build the work list (`plan_run`, or `plan_from` with `--from`).
  4. **Fetch, for each month in order,** while the run is under 50 minutes (no month starts after that): capture `cutoff = now()`, then call F01's `fetch_month` with no transaction open on the connection.
     - **Pacing:** envelope attempts, retries included, start at least 10 s apart (six a minute; design: Source protection).
     - **Retries:** `AemetUnavailableError` and `AemetRateLimitedError` are retried, at most four attempts for the month in all, with backoff: the waits before attempts 2, 3 and 4 are at least 10, 20 and 40 s, and at least the error's `retry_after` (Conventions: HTTP client).
     - **AEMET's wait, on every answer:** a `retry_after` of 60 s or less, from an error or a success, delays the next envelope attempt (retry or next month) by at least that long. One over 60 s is stored as `source_state.upstream_not_before = now + retry_after` in its own short transaction and the run stops (`paused`). A successful fetch that carries it is committed first (step 5): the data is validated and committing makes no AEMET call. *My call.*
     - **Stops the run:** `AemetAuthError` (no retry); a month whose four attempts all failed as unavailable or rate-limited (a source-wide outage).
     - **Skips the month:** `AemetContractError` (logged with its month; later months continue).
  5. **Commit:** for a successful fetch, in one transaction, `save_month(conn, window, fetch, checked_until=..., now=cutoff)`. `checked_until` is the window's end for a closed month and `cutoff` for an open one; observations at or after `cutoff` are dropped first (with a station's name if it has no row left), so an open month covers only what was checked.
  6. **Summary:** one line at the end (`INFO`, or `ERROR` when the exit status is `1`): months checked; failed months, listed; how many planned months were not started; the first planned month not processed (so an interrupted `--from` repair resumes there, design); elapsed time; and how the run ended: `complete`, `deadline`, `paused`, `auth_failed`, `outage` or `aborted`.
  - **Database errors:** any database error, or a `ValueError` from `save_month`, rolls back that month's transaction and aborts the run (`aborted`, exit `1`); the summary is still logged. Losing the lock's connection is one such error. *My call:* the store is the one thing the run can't work around, and a validation error there is a bug, not a bad month.
  - **`--from` bounds:** a malformed month, one before `history_start` or one after the current UTC month is an `argparse` usage error (exit `2`), before the lock or any request. *My call:* refusing is clearer than silently clamping.
- **Exit status:** `0` when the run ended `complete`, `deadline` or `paused`, or did nothing (lock held, cooldown active); `1` when any month failed or the run ended `auth_failed`, `outage` or `aborted`; `2` for a usage error. *My call:* the scheduler should flag a run that needs a person, not one that simply has more work.

## Decisions

- D1: the sync copies AEMET into PostgreSQL; requests never call AEMET.
- D7: history starts in 2005 in production and 2025 locally; configurable.
- D9: the sync runs every 60 minutes.
- D27: SQLAlchemy 2.0 async on psycopg 3; statements, not raw SQL; 5 s / 30 s / 10 s limits.
- D30: one `sync once` command; compose runs it at start, then supercronic hourly (F07); the advisory lock stops overlapping runs.
- D33: combined requests; a requested station absent from a successful response is recorded as checked and empty.

## Acceptance criteria

AEMET is an `httpx.MockTransport` serving F01's recorded fixtures. The clock and sleep are injected: the clock starts at `2025-11-15T12:00:00Z` and advances only when the run sleeps or a test says so. `history_start` is `2025-10`. The store is a migrated test database.

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | `plan_run` for months 2025-07 to 2025-11 at `2025-11-15T12:00:00Z`, ledger: 89064 2025-11 succeeded at `11:05:00Z`, 89070 2025-11 at `11:05:01Z`, both 2025-10 at `2025-11-14T12:00:00Z`, 89064 2025-08 at `2025-11-08T12:05:00Z`, 89064 2025-07 at `2025-11-01T12:00:00Z`, nothing else | `[2025-11 {89064}, 2025-10 {89064, 89070}, 2025-09 {89064, 89070}, 2025-08 {89064, 89070}, 2025-07 {89064, 89070}]`: 89064's 2025-11 is due at exactly 55 minutes, 89070's (54 min 59 s) isn't (Q2); then the previous month; then the months with a never-acquired station, newest first, each requesting every eligible station once: 89064's 2025-08 is due at exactly seven days minus five minutes and its 2025-07 is overdue, so both join their month's request | Design First load and ongoing sync; D33 | `tests/unit/test_plan.py::test_plan_orders_due_work` |
| AC-2 | `plan_from(2025-07 to 2025-11, start=2025-09)` | `[2025-09, 2025-10, 2025-11]`, each with both stations | Design (`sync once --from`) | `::test_from_rechecks_every_month_through_the_current_one` |
| AC-3 | An empty store; AEMET answers 2025-10 with the recorded combined download and 2025-11 with `estado` 404; run once; then run again at once | First run: two envelope requests (2025-11, then 2025-10); October rows stored for both stations with `checked_until` `2025-11-01T00:00:00Z`; November recorded checked and empty for both stations up to `2025-11-15T12:00:00Z` (the cutoff); summary `complete`, exit `0`. Second run: no AEMET request; exit `0` | Design; D33; F04 | `tests/sync/test_run.py::test_first_run_fills_the_store_and_the_next_finds_nothing_due` |
| AC-4 | An open month whose download holds a row at or after the cutoff (the clock advanced inside the fetch) | That row is not stored and the month's `checked_until` is the cutoff; a station left without rows keeps no name and is recorded checked | Design (open month covers its captured cutoff) | `::test_open_month_covers_only_its_cutoff` |
| AC-5 | Three months to fetch; AEMET answers the first envelope `503` twice, then all `200`, and the second month's success carries `Retry-After: 30` | Envelope attempts are at least 10 s apart by the injected clock; the two retries wait at least 10 s and 20 s; the third month starts at least 30 s after the second; all three months stored; five envelope attempts in total | Design Source protection (six attempts a minute, retries included) | `::test_envelope_attempts_are_paced_with_retries` |
| AC-6 | AEMET answers a month `503` four times; a later month is planned | Four attempts, then the run stops: summary `outage`, exit `1`; the month's ledger and rows are unchanged; the later month is never requested | Design (bounded retries; source-wide outages stop the run) | `::test_repeated_unavailability_stops_the_run` |
| AC-7 | AEMET answers `429` with `Retry-After: 3600`; then a second run 30 minutes later; separately `Retry-After: 30`; and separately a successful fetch carrying `Retry-After: 3600` | `source_state.upstream_not_before` is `2025-11-15T13:00:00Z`, the run stops `paused`, exit `0`; the second run makes no AEMET request and exits `0`. With 30 s the run waits 30 s and retries in the same run. The successful fetch is committed, then the pause is stored and the run stops | Design (durable cooldown; obey Retry-After) | `::test_long_pause_is_stored_and_honoured` |
| AC-8 | AEMET answers one month with `401`; and separately one month with a malformed download and the next with a good one | `401`: one attempt, run stops `auth_failed`, exit `1`, and no log line holds the key. Malformed: that month is logged and skipped, its earlier rows and ledger untouched, the next month is stored, exit `1` | Design (auth failures stop; isolated malformed month skipped) | `::test_auth_failure_stops_and_bad_month_is_skipped` |
| AC-9 | Another session holds the advisory lock; then, in a normal run, the fetch checks its connection, and the test terminates the run's backend (`pg_terminate_backend`) during a fetch | Held lock: exit `0`, no AEMET request. During every fetch the run's connection is not in a transaction. After the backend is terminated the run ends `aborted` with exit `1`, the summary is logged, and nothing more is committed | Design (one session lock; no transaction during HTTP; no commit through a replacement session) | `tests/sync/test_lock.py::test_lock_and_session_rules` |
| AC-10 | Many unknown months; each fetch advances the injected clock 20 minutes; separately `--from 2025-09` stopped by the deadline, `--from 2025-06` (before `history_start`) and `--from 2025-13` | Months started before 50 minutes are stored; no month starts after; summary `deadline` with the count not started and the first unprocessed month; exit `0`; the next run continues from the ledger. The two bad `--from` values exit `2` with no lock taken and no request | Design (50-minute deadline; resumable) | `tests/sync/test_run.py::test_deadline_stops_new_work_and_the_next_run_resumes` |

## Risks

- **False coverage:** an open month marked checked past what was fetched, or a failed fetch recorded as success (AC-3, AC-4, AC-6, AC-8).
- **Overloading AEMET:** retries without pacing, a pause ignored or forgotten across restarts (AC-5, AC-7).
- **Two writers:** overlapping runs, or a run that lost its lock still committing (AC-9).
- **Unbounded runs:** endless retries or a run longer than the hourly schedule (AC-6, AC-10).
- **Starvation and order:** an old backlog delaying recent months, or one bad month blocking the rest (AC-1, AC-8).
- **Security:** the key is sent only by F01 to AEMET's host and never logged (AC-8).
- **Recovery:** a crash mid-run leaves only committed windows; the next run resumes from the ledger (AC-9, AC-10).
- **DST:** not applicable here: the sync works in UTC months; the API renders Madrid time.

## Build order

- [x] 1. `SyncSettings` with the shared `history_start` rule.
- [x] 2. `plan_run` and `plan_from`, pure (AC-1, AC-2).
- [x] 3. Lock, cooldown and ledger reads/writes in `adapters/db/` (AC-9 lock).
- [x] 4. `run_once` with pacing, retries, pause, skip and deadline (AC-3 to AC-8, AC-10).
- [x] 5. The session rules and `main` (AC-9).

Touches: `src/aemet_antarctic/settings.py`, `core/` (plan), `adapters/db/` (lock, cooldown, ledger reads), `entrypoints/sync.py`, `.env.example`, `tests/unit/`, `tests/sync/`, `tests/helpers.py`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

- Q1 (answered by the owner, 2026-12-14: changes asked after the PASS; FAIL count restarts):
  1. An empty `AEMET_API_KEY` is refused by `SyncSettings` at startup (exit before the lock or any request), not discovered at the first fetch.
  2. A bad `--from` value keeps its reason in argparse's message ("expected a month as YYYY-MM", or that it is before `history_start` / after the current month), via `argparse.ArgumentTypeError`.

- Q2 (answered by the owner, 2026-12-14: option 1; FAIL count restarts): with an hourly schedule, "due one hour after `last_success_at`" skips every other run, because `last_success_at` is stamped a little after each run starts (the next run sees 59 min 50 s). Recent months (current and previous) are due 55 minutes after their last success and older months 7 days minus 5 minutes after, so each scheduled run picks them up despite start-up jitter. Design doc edit: in First load and ongoing sync, "current and previous UTC month are due one hour after the last successful check; all older months are due after seven days" becomes "current and previous UTC month are due an hour after the last successful check, and older months after seven days, each with five minutes' slack for scheduler jitter".

- Q3 (answered by the owner, 2026-12-14: option 2; FAIL count restarts. A stored pause is capped at 24 hours from when it is stored; a capped pause logs a WARNING naming the asked and the stored time. Design doc edit: in the AEMET client list, "store source-wide long pauses" becomes "store source-wide long pauses, capped at 24 hours"): how long a pause from AEMET may be stored. Today any `Retry-After` over 60 s that fits a datetime is stored as `upstream_not_before` as given: `Retry-After: 200000000000` stores 8363-08-16, `Retry-After: 86400000` stores a date in 2028, and every later run logs at INFO "nothing to do" and exits `0`, so the store goes stale with nothing flagging it; only a manual database edit recovers. The design says only "obey server-directed pauses; store source-wide long pauses". Options: (1) obey any length (today's behaviour); (2) cap the stored pause (for example 24 hours, logged as capped) and keep obeying within the cap; (3) as (1) or (2), and a run that finds a pause longer than some bound exits `1` so the scheduler flags it. A cap is a recovery policy, so the review cannot pass until it is decided.

- Q4 (answered by the owner, 2026-12-15: changes asked after the PASS; FAIL count restarts): the sync's key comes only from `.env`, never the command line. `compose.yaml` gains a one-shot `sync` service (same image, command `python -m aemet_antarctic.entrypoints.sync once`, `DATABASE_URL` from the shared anchor, after `migrate`) with `AEMET_API_KEY: ${AEMET_API_KEY:-}` (missing or empty is refused at startup naming `aemet_api_key`), `LOG_LEVEL` and `HISTORY_START: ${HISTORY_START:-2025-01}` as the API has them, so `HISTORY_START` is set in `.env` and can still be passed per run (`docker compose run --rm -e HISTORY_START=2025-10 sync`). The owner's check becomes `docker compose run --rm sync`. F07 later replaces only this service's command with the scheduler.

## Review

### PASS (fingerprint 9ca1b41c55a3 on base aab418a, 2026-12-15)

Gate: exit 0, seed 1495604627, 0 skipped (424 passed, 2 deselected). Tests failed without the code: yes (25 mutations in a worktree copy, each failing on an assertion).

For the owner: adds `sync once [--from YYYY-MM]`: lock, cooldown, due plan, paced retries, per-month commits, deadline. New since the last review (Q4): a one-shot compose `sync` service behind a `sync` profile.
Risky part: the lock session and commit ordering around a long pause, tested on a real database.

Fit: yes.

Design doc: in First load and ongoing sync, the "Two refresh rules" callout gets Q2's text; in the AEMET client list, "store source-wide long pauses" becomes "store source-wide long pauses, capped at 24 hours" (Q3).

Findings: Critical and Important: None.
Minor:
- `compose.yaml:33` the `sync` profile is not in Q4; F07 must drop it as well as replace the command, or `up` never syncs at startup (design: Compose invokes `sync once` at startup).
- `tests/unit/aemet/test_fetch_month.py:224` case `http-429-wait-past-the-calendar` passes at the base.
- `settings.py:71` refuses an empty key but accepts a blank one.
- `sync.py:291` `TypeGuard`; `TypeIs` is more precise.

Set aside:
- A month that ends the run is `first_unprocessed`, not `failed`.
- A month started at 49:59 can retry past 60 minutes; the lock stops overlap.
- Deadline and pacing use the wall clock, not a monotonic one.
- Pacing is per run: back-to-back runs may call within 10 s.

Owner checks: with your key in `.env`, `docker compose run --rm -e HISTORY_START=2025-10 sync` ends `ended=complete`, exit 0; a rerun logs `checked=0`.
