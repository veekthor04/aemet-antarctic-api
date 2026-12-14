# F05-raw-endpoint: GET /v1/measurements, raw ten-minute values from the store

Status: done
Depends on: F04-store-and-ledger
Build plan step: 3 of `docs/design.html`

## Outcome

For Axpo's analysts and traders calling the API. F04 can store a month, but nothing reads it. After F05:
- `GET /v1/measurements` answers raw ten-minute values (`aggregation=none`) for one or both stations over a half-open range, read only from PostgreSQL, every time in Europe/Madrid with its offset.
- A range whose acquisition is unknown for any requested station-month gets `503 data_not_ready` naming the missing windows; a range checked and found empty gets `200` with no rows. So "checked, empty" and "never acquired" stay different all the way to the caller.
- Invalid input, an ambiguous or nonexistent Madrid time, and a range outside the supported history, in the future or over the raw limit get a `422` problem response that says which parameter and why.

Why it matters: this completes step 3's vertical path (fetch, store, read). Every later mode and the sync build on its query model, coverage check and problem responses.

Not in scope:
- `hourly`, `daily` and `monthly` (step 5): until then any `aggregation` other than `none` is a `422`;
- the response metadata `latest_reading`, `source_checked_at` and `refresh_due` (step 5);
- `X-Request-ID`, `Cache-Control`, `storage_unavailable`, the generic `500`, `404`/`405` problems, request logs and `/health/ready` (step 5, error and operations contract);
- filling the store: the sync (step 4). Tests write the store with F04's `save_month`.

Design doc: in API contract, after "Use the source's nombre as station and stable station_id.", add "Before the source has returned any reading for a station, station is null."

### What gets built

- **Settings (`settings.py`):** `ApiSettings` gains `database_url` (`SecretStr`, as `MigrationSettings`), `history_start` (a month, `YYYY-MM`, default `2005-01`; D7) and `raw_limit_days` (default `31`; D11). Compose passes `HISTORY_START` to `api` with the local default `2025-01`.
- **Lifespan (`entrypoints/api/app.py`):** `create_app(settings)` gets a `lifespan` that builds F04's `new_engine(settings.database_url)` on `app.state` and disposes it on shutdown. A dependency gives the route the engine (the route opens its snapshot only after every check passes, so a refused request does no database work); another gives the current time (`datetime.now(UTC)`), so tests can fix it. Both are `Annotated[..., Depends(...)]` aliases.
- **Query model (`entrypoints/api/measurements.py`):** one pydantic model taken as `Annotated[MeasurementsQuery, Query()]`:
  - `station`: one or more entries, repeated (`?station=a&station=b`) or comma-separated, trimmed. Each is a station id or its name, `Juan Carlos I` or `Gabriel de Castilla`, in any case. Duplicates are dropped and the first order kept. An unknown or empty entry is invalid.
  - `start`, `end`: required, exactly `YYYY-MM-DDTHH:MM:SS` followed by `Z`, `+HH:MM`, `-HH:MM` or nothing (then Madrid local time). Anything else is invalid: when the value has a space where an offset's `+` would be (an unencoded `+` in a query string arrives as a space), the `detail` says to encode `+` as `%2B`; no fractional seconds, space separator, basic form (`20251026T023000`), date-only value or Unix timestamp. *My call:* one exact form keeps every caller's instant unambiguous and is what the brief's examples use.
  - `aggregation`: `none` (default). Any other value is invalid in this feature.
  - `fields`: zero or more of `temperature`, `pressure`, `wind_speed`, repeated or comma-separated, trimmed, duplicates dropped, order kept. None means all three, in that order. An unknown or empty entry is invalid, `fields=` included: the brief's "none given" is the parameter left out, and an empty value is usually a client bug (design: API contract).
  - `aggregation` and `fields` values are lowercase, as the brief writes them; only stations take any case (D10).
  - A single-valued parameter (`start`, `end`, `aggregation`) given more than once is invalid, never last-wins.
  - An unknown query parameter (a typo such as `feilds`) is invalid (`extra="forbid"`), not ignored. *My call:* ignoring it would silently answer a different question.
  - The station names live in `core/` beside `StationId` (Conventions: values shared across layers).
- **Range rules (core):** each bound is resolved with F02's `to_utc` in the query model (so an error names its parameter), and the range is built as a `TimeRange`. A pure function then checks it against the supported bounds, given `history_start`, `now` and the limit: `start` at or after the first instant of `history_start` in UTC, `end` at or before `now`, and `end - start` at most `raw_limit_days` days. A breach raises a core exception carrying the supported bounds.
- **Coverage (core):** a pure function takes the resolved range and, for each requested station, its `station_months` rows (`month_start → checked_until`), and returns the missing windows: for every UTC month the range intersects, the part of `[start, end)` inside that month and not before `checked_until` (the whole part when there is no row). No missing window means acquired.
- **Read (`adapters/db/`):** plain async functions on the caller's connection: the ledger rows for the stations and months the range touches; the stations' names; and the observations in `[start, end)` for each station, ordered by `observed_at`, selecting only the requested fields. Statements only, columns only (Conventions: Database).
- **Snapshot (`adapters/db/`):** `read_snapshot(engine)`, an async context manager that yields a connection inside one `REPEATABLE READ, READ ONLY` transaction and closes it after. The route opens it after validation, so its reads always run in it.
- **Route:** `GET /v1/measurements`, `async`, returning a typed pydantic model. On the snapshot connection it reads the ledger, checks coverage (raising `data_not_ready` before reading any observation), then reads names and observations. So coverage, rows and names come from one snapshot (design: Performance and operations, DB consistency).
- **Response:**

  ```json
  {"aggregation": "none",
   "start": "2025-10-26T02:00:00+02:00", "end": "2025-10-26T03:00:00+01:00",
   "fields": ["temperature", "pressure", "wind_speed"],
   "results": [{"station_id": "89064", "station": "JCI Estacion meteorologica",
                "data": [{"datetime": "2025-10-26T02:00:00+02:00",
                          "temperature": -1.4, "pressure": 987.2, "wind_speed": 6.1}]}]}
  ```

  `start` and `end` are the resolved bounds in Madrid time. `results` follow the request's station order; `data` is in UTC order; each row has `datetime` and only the requested fields, `null` for a missing value. Every datetime is rendered with F02's `to_madrid`.
- **Problems (`entrypoints/api/problems.py`):** RFC 9457 bodies, `application/problem+json`, with `type` (`about:blank`), `title`, `status`, `detail` and a stable `code`. One exception handler per exception type (Conventions: Errors):
  - FastAPI's `RequestValidationError` and F02's `TimeInputError` family → `422`, `invalid_input`; `detail` names the parameter and the rule. An ambiguous time asks for an explicit offset and lists the two offsets; a nonexistent one says it falls in the spring gap.
  - the range-rule exception → `422`, `unsupported_range`, with `supported: {"start", "end"}` in Madrid time;
  - `data_not_ready` → `503`, with `windows: [{"station_id", "start", "end"}]` in Madrid time. No `Retry-After` (the next attempt isn't known here).
  - `EmptyRangeError` carries its `start` and `end` so the handler renders them in Madrid time (it now formats UTC instants in its message).

## Decisions

- D1: the sync copies AEMET into PostgreSQL; requests never call AEMET.
- D4: every row is stored, all-null rows included; null is never zero.
- D7: history starts in 2005 in production and 2025 locally; configurable.
- D10: one endpoint, `GET /v1/measurements`; stations by id or name in any case, repeated or comma-separated; `aggregation` defaults to `none`; `fields` defaults to all three; `station` is AEMET's name plus `station_id`; results in request order, rows in time order.
- D11: range limits are settings: `none` 31 days, measured as elapsed time.
- D15 (superseded by the design's Error contract): RFC 9457 problems with a stable code; `data_not_ready` (503) names the affected windows.
- D26: the Conventions in `AGENTS.md` are the default pattern.
- D27: SQLAlchemy 2.0 async on psycopg 3; reads select columns, never ORM objects; 5 s / 30 s / 10 s limits.
- D33: a requested station absent from a successful response is recorded as checked and empty.

## Acceptance criteria

Store contents come from F04's `save_month` with F01's recorded October 2025 download (`tests/fixtures/aemet/download_89064_89070_2025-10-26.json`) unless a criterion says otherwise. `now` is fixed by the time dependency at `2026-12-14T12:00:00Z`; `history_start` is `2025-01`.

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | October 2025 saved for both stations; `GET /v1/measurements?station=89070&station=89064&start=2025-10-26T02:00:00%2B02:00&end=2025-10-26T03:00:00%2B01:00` | `200`; `start` `2025-10-26T02:00:00+02:00`, `end` `2025-10-26T03:00:00+01:00`; `results` are 89070 then 89064, each with its `nombre`; each has 12 rows, the first six labelled `02:00:00+02:00` to `02:50:00+02:00` and the next six `02:00:00+01:00` to `02:50:00+01:00`, in UTC order, with the values of the recorded rows at those instants | Brief 4, 5, 6a; D10; research 2.6 (the 2025 fall-back day) | `tests/api/test_measurements.py::test_raw_rows_cross_the_repeated_hour_in_madrid_time` |
| AC-2 | The same store; `fields=wind_speed,temperature,wind_speed`; then no `fields`; one row in range saved all-null (the test blanks it before saving, as F04's AC-2 does) | Rows carry `datetime`, `wind_speed`, `temperature` only and the echoed `fields` is `["wind_speed", "temperature"]`; without `fields`, all three in brief order; the all-null row is returned with `null` values, never `0` and never dropped | Brief 4d, 5, 7b; D4; design Empty data | `::test_only_requested_fields_and_nulls_are_returned` |
| AC-3 | `station=juan carlos i, 89070`, `station=GABRIEL DE CASTILLA&station=89064`, `station=89064,89064`; then `station=89999`, `station=`, `station=89064,`, no `station` | The first three resolve to `[89064, 89070]`, `[89070, 89064]` and `[89064]`; each of the last four is `422`, `code` `invalid_input`, and `detail` names `station` | Brief 4b; D10; design API contract | `::test_stations_by_id_or_name_in_any_case` |
| AC-4 | `start` naive `2025-10-26T01:00:00` (Madrid, `+02:00`); `start=2025-10-26T02:30:00` naive; `start=2025-03-30T02:30:00` naive; `end` equal to `start`; `start=2025-10-26T01:00` (no seconds); `start=0001-01-01T00:00:00%2B01:00`; `aggregation=hourly`; `fields=humidity`; `fields=Temperature`; `feilds=temperature`; `start=2025-10-26T02:30:00.5Z`; `start=2025-10-26 02:30:00Z`; `start=1761444000`; `start=2025-10-26T02:00:00 02:00` (an unencoded `+`) | The first resolves to `2025-10-25T23:00:00Z` and is echoed `2025-10-26T01:00:00+02:00`. Each other is `422` `invalid_input`: the ambiguous one asks for an offset and lists `+02:00` and `+01:00`; the gap one says it doesn't exist in Madrid; the empty one shows both bounds in Madrid time; the unknown parameter is named; the unencoded `+` one says to encode `+` as `%2B`; none is a `500` | Brief 4a; design API contract (ambiguous and gap 422); F02 | `::test_time_and_parameter_errors_are_422_problems` |
| AC-5 | `start=2024-12-31T23:59:59Z`; `end=2026-12-14T12:00:01Z` (after `now`); a raw range of 31 days and one second | Each is `422`, `code` `unsupported_range`, with `supported.start` `2025-01-01T01:00:00+01:00` and `supported.end` `2026-12-14T13:00:00+01:00`; a range of exactly 31 days within the bounds passes the check | Design API contract (supported bounds, work limits); D7; D11 | `::test_ranges_outside_the_supported_bounds_are_refused` |
| AC-6 | 89064 saved for October 2025 with `checked_until` `2025-10-26T12:00:00Z`; 89070 has no ledger row; ask both stations for `2025-10-26T00:00:00Z` to `2025-10-26T14:00:00Z` | `503`, `code` `data_not_ready`, `windows` lists 89064 from `2025-10-26T13:00:00+01:00` to `2025-10-26T15:00:00+01:00` and 89070 for the whole range, in Madrid time; no observation is read (no partial success). Ending at `12:00:00Z` instead, with 89070 saved, is `200` | Design How coverage affects the response; D15 | `::test_unknown_acquisition_is_data_not_ready` |
| AC-7 | 89070 recorded as checked and empty for October 2025 (D33), with no name ever stored; ask for 89070 on 2025-10-26 | `200`; 89070's `data` is `[]` and its `station` is `null` | D33; design (checked-empty differs from unknown); Design doc line above | `::test_checked_empty_is_an_empty_success` |
| AC-8 | A range spanning two UTC months (`2025-09-30T22:00:00Z` to `2025-10-01T02:00:00Z`) where only October is in the ledger; then both months covered, with a test-built September row at `2025-09-30T23:50:00Z` | First `503` naming only the September part (`2025-10-01T00:00:00+02:00` to `2025-10-01T02:00:00+02:00`); then `200` with rows from both months in one ordered list | Design Storage (UTC calendar months) | `tests/unit/test_coverage.py::test_missing_windows_per_utc_month` (pure), plus `tests/api/test_measurements.py::test_a_range_across_two_months` |
| AC-9 | Inside `read_snapshot`, read the ledger; another connection then commits new observations and a ledger row; read again through the same F05 read functions | The second read doesn't see the commit; a write inside the snapshot fails as read-only. The route reads through `read_snapshot` (a test asserts the route's connection reports `transaction_isolation` `repeatable read`) | Design Performance and operations (DB consistency) | `tests/db/test_reads.py::test_one_snapshot_for_coverage_and_rows` |
| AC-10 | AC-1's request under two server time zones (the `every_server_zone` fixture) against the PostgreSQL test server in Pacific/Auckland; and the compose stack with an empty store | Byte-identical bodies under every zone. The stack's `GET /v1/measurements?station=89064&start=2025-10-01T00:00:00Z&end=2025-10-02T00:00:00Z` answers `503` `data_not_ready`, proving the app's settings, lifespan engine and migration work together | Brief 6d; design Architecture | `tests/api/test_measurements.py::test_response_is_the_same_in_any_server_zone`, `tests/compose/test_stack.py::test_measurements_answers_from_the_store` |

## Risks

- **DST:** the repeated hour shown twice or collapsed, or a naive time silently picked. AEMET's real 2025-10-26 rows (AC-1), naive ambiguous and gap inputs (AC-4).
- **False success:** a never-acquired range returned as empty data, or an open month's uncovered tail served as complete (AC-6, AC-8); checked-empty confused with unknown (AC-7).
- **Inconsistent reads:** coverage checked in one state and rows read in another while the sync commits (AC-9).
- **Server time zone:** results depending on the host's or PostgreSQL's zone (AC-10; F04's UTC session).
- **Resource bounds:** an unbounded raw read. The raw limit and supported bounds (AC-5) cap it at about 31 × 144 × 2 rows; the pool and statement timeouts come from F04.
- **Input:** unknown stations or fields, empty entries, year-1 offsets that overflow, unsupported modes, all `422` not `500` (AC-3, AC-4).
- **Security:** the API has no AEMET key (D1) and returns no SQL or stack traces in problems; the full error contract is step 5. The read-only database role is a deployment note (step 6).
- **Recovery:** not applicable: the endpoint only reads; a failed request changes nothing.

## Build order

- [x] 1. Station names in core, the query model and its `422` problems (AC-3, AC-4 parameter cases).
- [x] 2. Range rules and coverage in core, with pure tests (AC-5, AC-8 pure).
- [x] 3. Settings, lifespan engine, connection and time dependencies.
- [x] 4. Read functions in `adapters/db/` and the snapshot test (AC-9).
- [x] 5. The route, response model and `data_not_ready` (AC-1, AC-2, AC-6, AC-7, AC-8 API).
- [x] 6. Server-zone test and the compose check (AC-10).

Touches: `src/aemet_antarctic/settings.py`, `core/` (station names, range rules, coverage; `local_time.py` for `EmptyRangeError`'s bounds), `adapters/db/` (read functions), `entrypoints/api/` (`app.py`, `measurements.py`, `problems.py`), `compose.yaml`, `.env.example`, `tests/api/`, `tests/unit/`, `tests/db/`, `tests/compose/test_stack.py`, `scripts/check.sh` (the fast check leaves out the PostgreSQL-backed API tests, so it stays Docker-free).

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

- Q1 (answered by the owner, 2026-12-14: one more builder round for the three fixes and the tighter AC-2 check; FAIL count restarts): blocked after 3 FAILs. The third is the Codex second review on fingerprint 1e4813ad74e8; the session confirmed three findings, all cheap:
  1. `problems.py:30`: `supported.end` is `now` with microseconds (`2026-12-14T13:00:00.123456+01:00`), which the exact time form then refuses, so a caller can't reuse it. Render the latest whole second.
  2. `settings.py`: `raw_limit_days` accepts up to 3653 (the session's own instruction last round), so a raw request may read about 526,000 rows per station into memory; `reads.py` uses `.all()`. Cap `raw_limit_days` at 31, the design's raw limit (operators may lower it), which keeps the unstreamed raw read small.
  3. `measurements.py:153`: OpenAPI documents `422` as FastAPI's default `application/json` with a list `detail` and omits `503`; the endpoint sends `application/problem+json` with a string `detail`. Declare both problem responses (`responses=` with a problem model).
  Not holding as Important: AC-2's all-fields check reads only keys (the chosen-fields case already asserts the all-null row is `null`, not `0`; Minor, tighten it anyway); the unsupported-range detail explaining `HISTORY_START` (rejected twice before: callers can't change it; README, step 6).
  Owner: send these to the builder for one more round, or decide otherwise.

## Review

### PASS (fingerprint e024633bdfbb on base 21350ad, 2026-12-14)

Gate: exit 0, seed 1617715861, 364 passed, 0 skipped. Tests failed without the code: yes (39 behaviours taken out of a copy one at a time, among them Madrid rendering, row order, station and field order, casefold, trimming, empty entries, null not zero, ambiguous offsets, encoded `+`, offset bounds, overflow guard, repeated-parameter guard, unknown parameter, exact limit, supported bounds, whole-second end, `checked_until`, coverage before any read, ledger month, isolation, read-only, null name, checks before connecting, problem media type and OpenAPI, raw cap, compose settings; each failed its test on an assertion).

For the owner: adds `GET /v1/measurements` (raw mode): an exact-form query model, supported-range and per-UTC-month coverage checks in core, reads in one read-only repeatable-read snapshot, RFC 9457 problems documented in OpenAPI, and the settings and lifespan engine behind them. Risky part: every input check must finish before a connection is taken; `test_refusals_need_no_database` proves it.

Fit: yes.

Design doc: in API contract, after "Use the source's nombre as station and stable station_id.", add "Before the source has returned any reading for a station, station is null."

Findings:
- Minor: `measurements.py:64` explains hand-written time parsing in the function docstring; the Conventions want the reason in the module docstring.
- Minor: `dependencies.py:26` (`get_now`) is never run by a test; every test overrides it.
- Minor: `problems.py:25-26` types `supported` and `windows` as plain `dict[str, str]`, not small models.

Set aside:
- The `unsupported_range` detail doesn't say how to widen history (`HISTORY_START`), as the design's coverage table asks; rejected before, callers can't change it (README, step 6).
- The design says "stream observations"; rows are read whole (`.all()`), bounded by the 31-day cap (Q1).

Owner checks: None.
