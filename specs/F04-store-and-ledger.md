# F04-store-and-ledger: PostgreSQL schema, migration and atomic month writes

Status: done
Depends on: F03-madrid-buckets
Build plan step: 3 of `docs/design.html`

## Outcome

For the sync (step 4) and the endpoints (step 3 onwards). F01 can fetch a month, but nothing keeps it. After F04:
- PostgreSQL has the design's four tables, created by an Alembic migration that runs before the API starts.
- One adapter function writes a fetched month in the caller's transaction: station names, the observations (an idempotent upsert, never a delete) and one acquisition record per requested station. So coverage only ever advances together with the rows it vouches for.
- An empty station gets its record too, so "checked, empty" is stored and differs from "never acquired" (no row).

Why it matters: every later answer depends on two facts staying in step, what was stored and what was checked. A rollback must never leave rows without their record, or a record without its rows.

Not in scope:
- reading observations and checking coverage for a request (F05, the raw endpoint);
- choosing which months are due, the lock, retries and the cooldown's use (step 4, the sync);
- the read-only API role and the separate migration role (deployment notes, README in step 6).

Design doc: no change.

### What gets built

- **Dependencies** (D27): `sqlalchemy` (asyncio), `alembic` and `psycopg` 3 as runtime dependencies. Check each one's current docs for the idiomatic async setup. After `uv.lock` changes, rebuild with `./scripts/prepare.sh`.
- **Models (`adapters/db/models.py`):** typed declarative models for the design's Storage table:
  - `stations`: `station_id` primary key, and `name`, nullable until the first success.
  - `observations`: primary key (`station_id`, `observed_at`), with `observed_at` a `timestamptz`. `temperature`, `pressure` and `wind_speed` are nullable floats; `ingested_at` is a `timestamptz`.
  - `station_months`: primary key (`station_id`, `month_start`), with `checked_until` and `last_success_at` as `timestamptz`.
  - `source_state`: one row, with a nullable `upstream_not_before`.
  - Foreign keys go to `stations`. Check constraints hold the design's invariants: `month_start` is the first instant of a UTC month; `checked_until` is after `month_start` and at most one month later; `source_state` has a single fixed key.
- **Migration:** one Alembic revision, under `adapters/db/migrations/`. It creates the four tables, seeds both stations (with `name` NULL) and seeds the `source_state` row. Its `downgrade` drops them all.
  - `env.py` is the migration command's entrypoint: it reads `DATABASE_URL` once through a pydantic-settings model, and nothing else reads the environment.
- **Engine (`adapters/db/engine.py`):** `new_engine(url) -> AsyncEngine`, using psycopg's async driver. The limits come from D27: a 5 s connect timeout, a 30 s statement timeout, and at most 10 s waiting for a pooled connection. The session time zone is UTC, so results never depend on the server's (`SET TIME ZONE 'UTC'` on each new connection, which a `PGTZ` in the environment can't override). A test may shorten the statement timeout with a keyword-only argument.
- **`save_month(conn, window, fetch, *, checked_until, now)`** in `adapters/db/store.py`. It runs on the caller's `AsyncConnection` and never opens or commits a transaction (Conventions: the caller owns it). In order:
  1. **Validate before writing anything,** raising `ValueError`:
     - `checked_until` and `now` are aware, compared as UTC instants;
     - `checked_until` is in `(window.start, window.end]` and not after `now`;
     - every observation is inside `[window.start, checked_until)`.
     The window's and the fetch's own rules live in `MonthWindow` and `MonthFetch` (Q2).
  2. **Update the names** in `fetch.names`.
  3. **Upsert every observation** with PostgreSQL `insert … on_conflict_do_update`. A conflicting row changes, with `ingested_at = now`, only when one of its three values `IS DISTINCT FROM` the new one; an identical refresh leaves the row untouched. Nothing is ever deleted.
  4. **Upsert one `station_months` row** per requested station: those with rows and those in `fetch.empty`. Each gets `last_success_at = now`. `checked_until` keeps the later of the stored and the new value (`GREATEST`), so coverage never shrinks. An earlier cutoff can only come from clock skew, and shrinking would turn stored data into `data_not_ready`. *My call.*
- **Input it takes:** F01's `MonthFetch` (`adapters/aemet/client.py`), which refuses a station both empty and with rows, a name for a station without rows, a non-`StationId` station and an empty fetch.
- **Test database:** a session-scoped fixture starts a throwaway `postgres:18` container on a random localhost port, using the image `prepare.sh` already pulls.
  - It runs the migration and hands each test a connection inside a transaction that is rolled back afterwards.
  - It removes the container by name at the end, and never touches anything it didn't create (Gotchas).
  - No new test dependency. Without Docker or the image it fails, never skips.
- **Compose:** a one-shot `migrate` service built from the same Dockerfile runs `alembic upgrade head` once `db` is healthy (a `pg_isready` healthcheck). `api` starts only after `migrate` completes successfully. Every service gets the local `DATABASE_URL` (`postgresql+psycopg://…`); the credentials are already fixed in `compose.yaml`. The API's settings don't read it yet (F05).
  - Sharing the image between `api` and `migrate` is the builder's call. Make the smallest change that keeps `prepare.sh`, the gate (`scripts/images.sh` treats every `image:` line as a registry image) and the stack test working. The stack test must still remove every image and container it creates.

## Decisions

- D1: the sync copies AEMET into PostgreSQL; requests never call AEMET.
- D2: PostgreSQL, not SQLite.
- D4: every row is stored, all-null rows included; null is never zero.
- D27: SQLAlchemy 2.0 async on psycopg 3, with Alembic. Reads select columns; upserts use `INSERT … ON CONFLICT`. Connections have a 5 s connect timeout, a 30 s statement timeout and wait at most 10 s for the pool.
- D33: combined requests; a requested station absent from a successful response is recorded as checked and empty.

## Acceptance criteria

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | `alembic upgrade head` on an empty database; then `alembic check`; then `downgrade base` and `upgrade head` again | Four tables; stations 89064 and 89070 with NULL names; one `source_state` row; `check` reports no difference between models and migration; the round trip succeeds | Design Storage; D27 | `tests/db/test_migration.py::test_migration_creates_and_removes_the_schema` |
| AC-2 | `save_month` for October 2025 with F01's recorded combined download, mapped through `parse_download`, then commit | Every observation stored once with its exact UTC instant and `None` as NULL; both names set from `nombre`; two `station_months` rows with the given `checked_until` and `last_success_at` | Brief 5; design Storage | `tests/db/test_store.py::test_saves_a_month_with_its_coverage` |
| AC-3 | `save_month` where 89070 is in `fetch.empty` | 89070 gets a `station_months` row and no observations; its name stays NULL | D33; design (checked-empty differs from unknown) | `::test_empty_station_is_recorded_as_checked` |
| AC-4 | The same month saved twice with an identical fetch; then once more with one value changed; then once more with an earlier `checked_until` | Row count unchanged and every `ingested_at` unchanged after the identical save; only the changed row has the new value and the new `ingested_at`; the earlier cutoff leaves `checked_until` at the later value while `last_success_at` advances | Design Storage ("identical refresh leaves row revision unchanged"), Historical corrections | `::test_refresh_is_idempotent_and_updates_only_changed_rows` |
| AC-5 | A month saved, then saved again with one of its observations missing | The missing observation is still stored | Design Historical corrections (never delete) | `::test_refresh_never_deletes` |
| AC-6 | `save_month` inside a transaction that the caller then rolls back | No observations, no `station_months` rows, names still NULL | Design Storage (coverage advances only with the observations) | `::test_rollback_leaves_neither_rows_nor_coverage` |
| AC-7 | `checked_until` equal to `window.start` or after `window.end`; an observation at or after `checked_until`; a naive `now` | `ValueError` each time, and nothing written | Design Storage (validate boundaries and ordering) | `::test_refuses_inconsistent_input_before_writing` |
| AC-8 | A database whose server time zone is `Pacific/Auckland`, connected through `new_engine` | Observations read back as the same aware UTC instants that were written | Brief 6d; design (UTC identities) | `::test_instants_survive_a_non_utc_server` |
| AC-9 | `new_engine` with a 1 s statement timeout running `pg_sleep(2)` | The statement fails with a timeout error rather than waiting | D27; AGENTS Resources (every call has a timeout) | `tests/db/test_engine.py::test_statement_timeout_is_enforced` |
| AC-10 | `docker compose up` from a clean clone | `migrate` exits 0 before `api` starts, the tables exist, and `/health/live` returns 200 | Design ("migrations complete before startup") | `tests/compose/test_stack.py` (extended) |

## Risks

- **Coverage without rows, or rows without coverage:** a commit inside `save_month`, or a write outside the caller's transaction (AC-6).
- **Silent rewrites:** an upsert that bumps `ingested_at` on identical data hides real corrections (AC-4). A refresh that deletes loses history (AC-5).
- **Empty versus unknown:** an empty station with no record would look never-acquired, and so would be refetched forever (AC-3).
- **Time zone:** a `timestamp` without time zone, or a session in the server's zone, shifts instants (AC-8).
- **Unbounded waits:** a hung query or an exhausted pool (AC-9).
- **Schema drift:** models and migration disagree (AC-1).
- **Leftover containers:** test databases not removed, or someone else's containers removed (the fixture; Gotchas).
- **Recovery:** a failed transaction leaves the earlier record intact, and the next run simply retries (AC-6).

## Build order

- [x] 1. Dependencies, models, the migration and the test-database fixture (AC-1).
- [x] 2. `new_engine` with its limits and UTC session (AC-8, AC-9).
- [x] 3. `save_month`: validation, names, upsert, ledger (AC-2 to AC-7).
- [x] 4. Compose `migrate` service and the stack test (AC-10).

Touches: `pyproject.toml`, `uv.lock`, `src/aemet_antarctic/adapters/db/` (models, engine, store, migrations), `alembic.ini`, `src/aemet_antarctic/settings.py` (the migration's database setting), `compose.yaml`, `Dockerfile` (only if the migration needs files copied), `scripts/images.sh` (if the shared image needs it), `tests/db/`, `tests/conftest.py` (the database fixture), `tests/compose/test_stack.py`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

- Q2 (answered by the owner, 2026-12-14: changes asked after the PASS; FAIL count restarts): `_requested_stations` re-checks rules that belong to its arguments' types. Each value's own rules move into its type, checked once where it is built (new Conventions line "Validation" in `AGENTS.md`):
  1. `MonthWindow` (core) refuses anything but exactly one UTC calendar month.
  2. `Observation` (core) refuses a naive or non-UTC `observed_at`.
  3. `MonthFetch` (AEMET adapter) refuses a station both empty and with rows, a name for a station without rows, a station that is not a `StationId`, and a fetch covering no station.
  4. `save_month` keeps only the checks that relate its arguments: `checked_until` and `now` aware, cutoff inside the window, cutoff not after `now`, every observation before the cutoff (compared as UTC).
  5. Sweep `src/` for any other function re-checking a rule its argument's type should own, and move it the same way.
  The refusal tests move to the type that owns each rule; behaviour is otherwise unchanged.
- Q1 (answered by the owner, 2026-12-14: one more builder round for the three confirmed fixes; FAIL count restarts): blocked after 3 FAILs. The third is the Codex second review; the session confirmed three findings, all cheap:
  1. `store.py:92-94` compares the caller's datetimes directly. Python compares two values with the same `ZoneInfo` by wall clock, ignoring `fold`, so on 26 Oct 2025 a cutoff of 02:15 (fold=1, +01:00) passes against now 02:45 (fold=0, +02:00) although it is 30 minutes later (reproduced). Compare UTC instants; a naive `observed_at` should also be a `ValueError`, not a `TypeError`.
  2. `tests/conftest.py:148`: if `docker run` fails because the generated name already exists, `finally` force-removes that other container and its volumes (Gotchas: remove only what you created). Remove only after a successful create.
  3. Test connections inherit libpq variables from the developer's shell (`PGSSLMODE`, `PGOPTIONS`, …), against the Tests rule. Clear them for the test session.
  Rejected: SQLAlchemy `>=2.1` breaks D27 (2.1 keeps the 2.0 API D27 chose); `db` lacks `DATABASE_URL` (it doesn't use one); `"89064"` passing as a `StationId` (a `StrEnum` equals its value; same row written).
  Owner: send these to the builder for one more round, or decide otherwise.

## Review

### PASS (fingerprint 2edf1ce39963 on base 2396b1b, 2026-12-14)

Gate: exit 0, seed 3435662869, 0 skipped (271 passed, 2 deselected). Tests failed without the code: yes (21 new unit tests on HEAD; the libpq guard with its line removed; 11 behaviours removed in a copy, UTC cutoff and `PGTZ` session included, each on its assertion).

For the owner: four-table schema in one seeded Alembic revision; `new_engine` (UTC session, 5/30/10 s limits); `save_month` writes names, rows and ledger in the caller's transaction; compose runs `migrate` before `api`. Each value's own rules now live in its type (Q2). Risky part: the conditional upsert and `GREATEST`, pinned by AC-4.

Fit: yes.

Design doc: in Code design, delete the `migrate.py` line under `entrypoints/` and change the `db/` comment to "models, concrete SQLAlchemy functions, migrations (env.py: the alembic command's entrypoint)".

Findings:
- Minor: `tests/unit/test_local_time.py:210` `test_time_range_order_is_by_instant_not_wall_clock` fails on the UTC rule, never on order; its name overstates it.
- Minor: "What gets built" still lists the station checks under `save_month`; Q2 moved them to `MonthFetch`.
- Minor: `models.py:24` `dict[Any, Any]` and `engine.py:46` `Any` where SQLAlchemy types exist.

Set aside:
- `is_utc` accepts any zero-offset zone (London in winter); the instant is still right.
- `last_success_at` takes `now` as given, so a skewed earlier clock moves it back; the spec decides it.
- Duplicate (station, instant) pairs fail with a cardinality error; F01's parser rejects them.

Owner checks: `uv audit` (network) for the new packages; expect exit 0.
