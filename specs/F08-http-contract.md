# F08-http-contract: request IDs, logs, cache rules, every error and readiness

Status: done
Depends on: F05-raw-endpoint, F06-sync-once, F07-aggregated-modes
Build plan step: 5 of `docs/design.html` (second part: the response and error contract, logs and health)

## Outcome

For callers and the operator.
- **What callers see today:** the API answers `/v1/measurements` and `/health/live`. A database outage becomes an unstructured 500. An unknown path or method gets FastAPI's default JSON. No response carries a request ID or a cache rule. The logs are uvicorn's plain access lines and the sync's plain text.
- **What changes:** every response carries `X-Request-ID` and the design's cache rule. Every error is an RFC 9457 problem with a stable `code`: `storage_unavailable`, `internal_error`, `not_found` and `method_not_allowed` join the existing ones.
- **Logs:** each request writes one structured JSON log line. The sync's lines use the same JSON format.
- **Readiness:** `/health/ready` says whether the database and its schema are ready.

Why it matters: brief 9 asks for logging for troubleshooting, and brief 8 asks the service to stay available under many repeated requests. The cache rule and the honest `503 storage_unavailable` serve that. This is the contract a caller and an operator rely on.

Not in scope:
- freshness metadata (`latest_reading`, `source_checked_at`, `refresh_due`) and the maximum-range workload measurement: the next spec;
- scheduling the sync;
- metrics, alerts and ETags (D17: later).

Design doc: no change.

### What gets built

- **Logging (`aemet_antarctic/logging.py`, at the package root per D20):**
  - One `configure_logging(level)` sets the root logger to write one JSON object per line to stdout, with the standard library only.
  - Each line holds `time` (UTC, ISO 8601), `level`, `logger`, `message`, any fields passed with `extra=`, and `exc_info` as text when present.
  - The API's `main` and the sync's `main` both call it. Uvicorn runs with `log_config=None` and `access_log=False`, so its own lines go through the same handler and the request line below is the only access log.
- **Request ID and request log (`entrypoints/api/middleware.py`):** a pure ASGI middleware, not `BaseHTTPMiddleware` (Starlette's docs; FastAPI tips: no per-request translation layer). It:
  - takes an incoming `X-Request-ID` if it is 1 to 64 characters of `[A-Za-z0-9._-]`, otherwise generates `uuid4().hex`;
  - holds the ID in a `ContextVar`, so handlers and log lines can read it;
  - adds it to every response;
  - logs one INFO line per request: `request_id`, `method`, `path`, `query` (the raw query string; it holds no secret), `status`, `duration_ms`, and `code` when the response is a problem.
- **Cache rule:** a `200` from `/v1/measurements` gets `Cache-Control: public, max-age=300` and `Vary: Accept-Encoding`. Every problem response and both health answers get `Cache-Control: no-store`.
- **Problems (`entrypoints/api/problems.py`):** every problem body gains `request_id`.
  - **`storage_unavailable`:** outages only: SQLAlchemy's `OperationalError` and `InterfaceError` (connection refused, connect timeout, statement timeout, lost connection) and its pool `TimeoutError` become `503 storage_unavailable` with `Retry-After: 5`. Every other `DBAPIError` (`ProgrammingError`, `DataError`, `IntegrityError`) is a bug in our query and goes to `500 internal_error`, so callers aren't told to retry a bug. A request reaching an unmigrated database is a 500 too; `/health/ready` is what reports the schema (*my call*). The detail is generic: no DSN, SQL or driver text reaches the client, and the cause is logged at ERROR with the request ID.
  - **`internal_error`:** any other exception becomes `500 internal_error`, detail "unexpected error; quote the request_id when reporting it". The traceback is logged at ERROR, never sent to the client.
  - **`not_found` and `method_not_allowed`:** Starlette's 404 and 405 become problems, and 405 keeps its `Allow` header.
  - **OpenAPI:** `/v1/measurements` documents `500` and `storage_unavailable` beside the existing problems.
- **Readiness (`entrypoints/api/health.py`):** `GET /health/ready`:
  - **`200 {"status": "ready"}`** when the database answers and its `alembic_version` equals the migrations' head. The lifespan reads the head once, with Alembic's `ScriptDirectory`.
  - **`503 storage_unavailable`** otherwise. The detail says "database unreachable" or "schema not at the expected revision".
  - It checks neither AEMET nor freshness (D16).
  - `/health/live` is unchanged and needs no database.

## Decisions

- D15 (superseded by the design's Error contract): RFC 9457 problems with a stable `code`; `storage_unavailable` (503), unexpected (500); `X-Request-ID` on every response; errors never cached; 404, and 405 with `Allow`.
- D16: `/health/live` means the process is up; `/health/ready` means PostgreSQL is reachable and the expected schema is present. Neither checks AEMET or freshness.
- D17: no cache layer. Successful responses carry `Cache-Control: public, max-age=300` and `Vary: Accept-Encoding`; errors and health carry `no-store`. ETag later.
- D20: `settings.py` and `logging.py` sit at the package root.
- D35: input rules; `invalid_input` and `unsupported_range` are unchanged.
- D40 (approved 2026-12-15):
  - Every problem body carries `request_id`, not only the 500.
  - Logs are always JSON, with no plain-text mode, from the standard library with no new dependency.
  - `storage_unavailable` carries `Retry-After: 5`, the design's "short retry hint".
  - An incoming `X-Request-ID` is kept only when it is 1–64 characters of `[A-Za-z0-9._-]`, so a caller can't inject text into the logs.

## Acceptance criteria

API criteria run against real PostgreSQL unless they say a database is unreachable.

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | Requests with no `X-Request-ID`; with `abc-123`; with 65 characters; with `a b`; with a newline; each against a `200`, a `422`, a `404`, a `405`, a `500` and `/health/live` | Every response has `X-Request-ID`. `abc-123` is echoed. The other values are replaced by a 32-character hex ID. Every problem body's `request_id` equals the header | Design Error contract; D15; brief 9 | `tests/api/test_contract.py::test_every_response_carries_a_request_id` |
| AC-2 | One `200` request and one `422` request, with logs captured | Exactly one INFO request line each, parsed as JSON, with `request_id` (the header's), `method`, `path`, `query`, `status` and `duration_ms` (a number ≥ 0). The `422` line has `code: invalid_input`. No uvicorn access line is written | Brief 9; design Operations (request IDs, duration, status) | `::test_each_request_logs_one_json_line` |
| AC-3 | A `200` from `/v1/measurements`; a `422`; a `503 data_not_ready`; `/health/live`; `/health/ready` | The `200` has `Cache-Control: public, max-age=300` and `Vary: Accept-Encoding`. Every other response has `Cache-Control: no-store` | D17; design Error contract (cache policy table) | `::test_success_is_cacheable_and_everything_else_is_not` |
| AC-4 | The engine points at a closed localhost port; separately, a statement timeout of 1 ms against a real query; separately, a query error that isn't an outage (a `ProgrammingError` raised from the read) | The first two: a valid measurements request gets `503`, `code: storage_unavailable`, `Retry-After: 5` and `no-store`; neither the body nor the response holds the DSN, the password, SQL or driver text; an ERROR log line carries the request ID and the cause, and no log line holds the password. The third: `500 internal_error`. Invalid input still gets `422` without touching the database | Design Error contract, Failure modes (database unavailable); brief 8 | `::test_database_failure_is_storage_unavailable` |
| AC-5 | A route made to raise `RuntimeError("secret detail")` (test app only) | `500`, `code: internal_error`, generic detail, `request_id`, `X-Request-ID` and `no-store`. The body doesn't contain "secret detail" or a traceback. An ERROR log line with the same request ID holds the traceback | Design Error contract (generic detail, diagnostics in logs) | `::test_unexpected_error_is_a_generic_500` |
| AC-6 | `GET /nope`; `POST /v1/measurements` | `404 not_found` and `405 method_not_allowed`, both as `application/problem+json` with `no-store`; the 405 has `Allow: GET` | Design Error contract (404, 405 with Allow) | `::test_unknown_route_and_method_are_problems` |
| AC-7 | `/health/ready` with a migrated database; with a database left at no revision; with the engine pointing at a closed port; `/health/live` with the closed port | `200 {"status": "ready"}`; `503 storage_unavailable` with the "schema not at the expected revision" detail; `503 storage_unavailable` with the "database unreachable" detail; `200` live | D16; design Operations (health), Failure modes (schema not ready) | `tests/api/test_health.py::test_readiness_needs_the_database_and_its_schema` |
| AC-8 | The sync runs one month (F06's fixtures), with logs captured | Every line is one JSON object. The summary line's fields are JSON keys, not text inside `message`, typed for log queries (*my call*): `ended` a string, `checked` and `not_started` integers, `failed` a list of `"YYYY-MM"` strings (empty when none), `first_unprocessed` `"YYYY-MM"` or `null`, `elapsed_seconds` a number. Every sync line carries the run's `run_id`, and the summary has `rows`, an integer count of the rows stored in the run (second review). No line holds the API key or a signed download link (the fixture's `datos` URL) | Brief 9; design Observability (run IDs, rows, backlog); research §10 (never log the key or signed `datos` links) | `tests/sync/test_run.py::test_sync_logs_are_json_with_summary_fields` |
| AC-9 | `configure_logging("DEBUG")`, then a record with `extra={"station": "89064"}` and one with an exception, under server zones `UTC` and `Pacific/Auckland` | Each is one line of valid JSON. `time` ends in `+00:00` or `Z`, whatever the zone. `station` is a key. The exception's traceback is in `exc_info` | Brief 6d spirit (no server-zone dependence); design structured logs | `tests/unit/test_logging.py::test_records_are_single_line_json_in_utc` |
| AC-10 | The OpenAPI document | `/v1/measurements` lists `422`, `500` and `503` (`data_not_ready` or `storage_unavailable`) with the problem schema, including `request_id` | Design typed HTTP contracts | `tests/api/test_contract.py::test_openapi_documents_every_problem` |

## Risks

- **A database outage looks like a bug:** a raw 500 hides the cause and invites retry storms. AC-4 and AC-7.
- **Leaking internals:** DSN, SQL, driver text or tracebacks reaching a client (AC-4, AC-5); the DSN password or the API key reaching a log (AC-4, AC-8). Logs are the operator's and may hold SQL, its parameters (station ids and dates), driver messages and tracebacks (*my call*).
- **Log injection:** a caller's request ID with newlines or spaces splitting a log line. AC-1, and AC-9's single-line JSON.
- **Caching an error:** a proxy keeping a `503` for five minutes. AC-3.
- **A request ID missing exactly where it's needed:** the 500 is answered by Starlette's outermost layer, which runs outside user middleware. AC-1 and AC-5 check the 500 too.
- **Server zone in log times:** AC-9.
- **Resource bounds:** the existing connect, statement and pool-wait limits now surface as `storage_unavailable`. No new unbounded work.
- **Recovery:** read-only; nothing to recover beyond the next request.

## Build order

- [x] 1. `logging.py` and its unit test (AC-9).
- [x] 2. Request-ID middleware and the request line; API and sync `main` call `configure_logging` (AC-1, AC-2, AC-8).
- [x] 3. Problems: `request_id`, `storage_unavailable`, `internal_error`, 404 and 405, OpenAPI (AC-4, AC-5, AC-6, AC-10).
- [x] 4. Cache headers (AC-3).
- [x] 5. `/health/ready` (AC-7).

Touches: `src/aemet_antarctic/logging.py`, `entrypoints/api/{app.py, __main__.py, middleware.py, problems.py, health.py, measurements.py}`, `entrypoints/sync.py`, `tests/unit/test_logging.py`, `tests/api/{test_contract.py, test_health.py}`, `tests/sync/test_run.py`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

None.

## Review

### PASS (fingerprint 3b1768ca384a on base 0079578, 2026-12-15)

Gate: exit 0, seed 2406485622, 0 skipped (474 passed, 2 deselected). Tests failed without the code: yes (new and changed tests on HEAD with `logging.py` copied in: 20 failed on missing headers, routes, log fields or `rows`; with the current code mutated, `rows` without `preserve_rowcount` gave -1, readiness accepting a second head gave 200, and local wall-clock log times failed under `Pacific/Auckland`).

For the owner: every response carries `X-Request-ID` and a cache rule, every error is an RFC 9457 problem with `request_id`, logs are JSON lines (sync lines with `run_id`, the summary with `rows`), and `/health/ready` checks the database and schema head.
The risky part is the pure ASGI middleware answering unexpected errors itself; its reason is in the module docstring and AC-1/AC-5 prove it.

Fit: yes.

Design doc: in Failure modes, the row "Database unavailable or schema not ready" should read "503 storage_unavailable for an unavailable database; readiness fails for either; a data request on an unmigrated schema is a 500 internal_error", the difference this spec decided.

Findings: no Critical or Important.
- Minor: `no-store` set in three places (`health.py:13`, `measurements.py:248`, `problems.py`); uvicorn's `color_message` becomes a JSON key; `schema.py:10` repeats `alembic.ini`'s `script_location`; `InterfaceError`, pool `TimeoutError` and a changed-row `rows` count untested; `_label`'s `None` branch (`sync.py:321`) is now dead; each failed readiness probe in an outage logs a full ERROR traceback.

Set aside: a custom `HTTPException` with 204/304 would get a JSON body; the app raises none.

Owner checks: None.
