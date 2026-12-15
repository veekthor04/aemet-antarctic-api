# F12-tidy-up: Tidy the API code, free requests from a frozen database, explain the docs page

Status: done
Depends on: F05-raw-endpoint, F07-aggregated-modes, F08-http-contract, F11-scheduled-sync
Build plan step: 5 of `docs/design.html` (hardening found by breaking and load-testing the finished API)

## Outcome

For the people who review, run and call the API. About 70 hostile requests gave no `500`, but three things need fixing:

- **A frozen database holds requests open.** PostgreSQL enforces `statement_timeout` itself, so when it stops responding without closing its connections, nothing ends the wait: `/health/ready` and a data request were both still waiting after 60 seconds. After a database restart, the first request on each old connection also gets a needless `503`.
- **`/docs` explains nothing.** Swagger UI shows no help for `station`, `start`, `end` or `fields`, and `aggregation` is a free text box. The text exists, but only inside the schema, where Swagger UI doesn't show it.
- **The code has leftovers:** one module holds the query rules, the answer and the route; a branch can't run; a docstring is outdated; comments cite decision numbers that outside readers can't look up.

Not in scope: compressing responses (a proxy's job); faster aggregation; the migrations path, which stays both in `alembic.ini` (the `alembic` command needs it) and in `schema.py` (the API must not depend on that file); limiting the number of heavy queries at once; scheduling. Apart from the criteria below, no response changes.

Design doc: in Failure modes, the row "Database unavailable or schema not ready", replace "An unavailable database: 503 storage_unavailable." with "An unavailable database, or one that stops answering within the read deadline: 503 storage_unavailable." In the source list, "Assessment brief" becomes plain text: its link opens only on the owner's computer (the owner asked, 2026-12-15). Both edits are already in the working tree (2026-12-15), so nothing is left to edit at shipping; they still go in their own commit.

## Decisions

- D17: successes carry `Cache-Control: public, max-age=300` and `Vary: Accept-Encoding`.
- D35: exact time form; unknown parameters and an empty `fields=` are `422`.
- D42: the README has no automated tests.
- D40: `storage_unavailable` covers outages only and carries `Retry-After: 5`; logs are JSON from the standard library.
- D45: the API bounds its database work itself: 60 seconds for all of a data request's reads, 5 seconds for readiness. Constants, not settings. Sixty because the heaviest allowed query took 3 seconds alone and 38 seconds behind 39 others, so a slow but working query still succeeds.
- D45: pooled connections are tested before use (`pool_pre_ping`), at the cost of one tiny round trip per request.
- D45: the health routes are left out of the API document (`include_in_schema=False` on their router): they serve Docker and operators, not callers, and the README covers them. They keep working unchanged.

How it fits together:

- **Deadline:** the standard library's `asyncio.timeout` around taking the connection and everything done on it. Its `TimeoutError` becomes `storage_unavailable`, logged as the other outages are. It replaced two weaker options: TCP keepalive or `tcp_user_timeout` (a frozen process's kernel still acknowledges packets) and a timeout per statement (a long range runs over a hundred of them).
- **The answer can come later than the deadline.** psycopg first tries to cancel the query on the server, then closes the connection: a 3-second deadline was measured to answer after 13 seconds on a used connection and 3 seconds on a new one. That is accepted; the wait is bounded and the connection isn't reused.
- **Query module:** the query model, its parsing helpers and the given-once check move to `entrypoints/api/query.py`. `measurements.py` keeps the answer models, the range limit, the route and its rows. Code moves unchanged, except as a criterion says.
- **Docs text:** each description becomes the parameter's own (`Field(description=...)`), which FastAPI's query models pass on to the OpenAPI parameter. `aggregation` is documented as one string `enum`.

## Acceptance criteria

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | A database that accepts the connection, answers, then goes silent without closing it; a data request with the deadline shortened | `503 storage_unavailable` with `Retry-After: 5` and `no-store`, within the deadline plus 15 seconds; one ERROR line carries the request's ID | Design, Failure modes; AGENTS "Every external call has a timeout" | `tests/api/test_contract.py` |
| AC-2 | The same silent database; `/health/ready` with its deadline shortened, while `/health/live` is called | Ready answers `503 storage_unavailable` within the same bound; live answers `200` at once | Design, Failure modes | `tests/api/test_health.py` |
| AC-3 | The database answers again after AC-1 | The next data request is `200`, and no connection is left checked out of the pool | Design, Resources (bounded pool) | `tests/api/test_contract.py` |
| AC-4 | A request succeeds, the server closes every pooled connection (as a restart does), then another request | `200`, not `503` | D45 | `tests/api/test_contract.py` |
| AC-5 | `/openapi.json` | Each of the five parameters has its own non-empty `description`: `station` names both ids and both names; `start` and `end` say the form, Madrid time without an offset, and `%2B`; `start` is included and `end` is not; `aggregation` is a string with `enum` `none, hourly, daily, monthly` and default `none` | Brief, requirement 4; what Swagger UI displays | `tests/api/test_measurements.py`, `test_aggregated.py` |
| AC-6 | `/openapi.json`, the route's own description | It says what the endpoint returns and that means are over Europe/Madrid buckets; it says nothing about connections or snapshots | Readers of `/docs` are callers | `tests/api/test_measurements.py` |
| AC-10 | `/openapi.json` | `/v1/measurements` is its only path; `/health/live` and `/health/ready` still answer as before. The health routes' `responses=` goes, since nothing shows it any more | D45 | `tests/api/test_contract.py` |
| AC-11 | `README.md`, "Limits and what's next" | The line "Left to a deployment: TLS and authentication in front of the API." becomes: "Left to a deployment: TLS, and a gateway in front of the API for authentication and a request limit per caller. The API has neither, so keep it on an internal network until then. Once callers sign in, change the `public` cache header to `private`, so a shared cache can't hand one caller's answer to someone without access." Item 3 of "Next" becomes: "**CI, and images pinned by digest:** when a second person commits. With one author, the git hooks already run the full gate before every push, so CI would repeat the same checks. Hooks only protect clones that install them, so a team needs CI; it would run the same `./scripts/gate.sh`." | Brief: describe what isn't implemented; design, "Document for deployment" (gateway authentication and quotas) | the reviewer reads it (no README tests, D42) |
| AC-12 | A time in the exact form that names no real time: `2025-10-26T24:00:00`, `2025-02-30T00:00:00`, `...T23:59:60`, `...+01:60`, `...+24:00`, `2025-13-01T00:00:00` | `422 invalid_input` whose detail is the parameter's name, the value and "is not a valid date and time". The hand-written parser is replaced by the shape check that is there now, then `datetime.strptime` with or without `%z`; the hints for an unencoded `+`, a repeated hour and a skipped hour stay | Brief, requirement 4; checked on Python 3.14: `strptime` refuses all six and reads `Z` and `-03:30` correctly | `tests/api/test_measurements.py` |
| AC-13 | Three wording gaps left by F11-scheduled-sync | `README.md`, the `503 data_not_ready` row: right after the first load, newly passed hours can take up to two hours to become available, because a run skips a recent month checked less than 55 minutes ago. `compose.yaml`, the `init` comment: it also says that during an hourly run Docker ends the sync after its grace period, which is just as safe. `adapters/aemet/payload.py`, the `parse_download` docstring: a reading after the window's end is a contract error. The README stays under 1,000 words outside code and tables | Both F11 reviews; the first hourly run after a real load checked nothing | the reviewer reads it |
| AC-14 | Someone copies `.env.example` to `.env` to change a setting | Above every name, a comment says what it is, its form, its default, and a sample value where the form isn't obvious (`HISTORY_START`: `YYYY-MM`, for example `2024-01`, not a full date). `AEMET_API_KEY` comes first, as the only required one. Every value stays empty and comments are never on the value's line. The text agrees with the README's Settings table, whose `HISTORY_START` row also gains the `YYYY-MM` form | The owner asked, 2026-12-15, after a full date in `HISTORY_START` was found to stop the API | the reviewer copies it to `.env` and reads the resolved compose settings: the defaults, unchanged |
| AC-15 | Someone opens the repository's page on GitHub | Near the top of `README.md`, under "What it is" and after the flow diagram, its own short paragraph reads: "**Design document:** [`docs/design.html`](docs/design.html) explains the design in full, including parts not built yet, such as freshness fields. GitHub shows only its source, so open it in a browser from your clone." The old sentence after the decisions table goes. The README stays under 1,000 words outside code and tables | The owner asked, 2026-12-15; GitHub doesn't render HTML files | the reviewer reads it |
| AC-16 | Someone plans a deployment from `README.md`, "Run in production" | The opening reads: "Compose is for local use. In production, one image does three jobs, each in its own container with its own command. That keeps all three on the same version:". In the table, the sync's "When" reads: "Every hour from the platform's scheduler (an Azure Container Apps job or a Kubernetes CronJob, for example), one at a time". The README stays under 1,000 words outside code and tables | The owner asked, 2026-12-15 | the reviewer reads it |
| AC-17 | An agent reads the Secrets rule in `AGENTS.md` | "`.env.example` lists names only." reads "`.env.example` lists names, with descriptions and sample values in comments; never a real value." The rest of the rule is unchanged | The owner approved it, 2026-12-15; AC-14 made the old text wrong | the reviewer reads it |
| AC-7 | A log record from uvicorn carrying `color_message` | The JSON line has no `color_message` key; other extras stay | D40; the key repeats `message` with terminal codes | `tests/unit/test_logging.py` |
| AC-8 | The tidy-up: the query module split; `_label` in `sync.py` takes a month only; the `_limit` docstring mentions the extra hour; no decision or question number (`D17`, `Q3`) in `src/` or `tests/` comments, each replaced by its reason; `TimeRange.resolve` and the time errors' `value` attributes, which nothing but tests uses, are removed, and those tests build `TimeRange(to_utc(start), to_utc(end))` with the same expected values; `scripts/gate.sh` loses its "core/: no code yet" branch and runs the core coverage report directly | Every existing test passes with no expected value changed, except the OpenAPI ones AC-5 and AC-10 change and the messages AC-12 names | AGENTS, Python style and Reuse | the gate; the reviewer reads the diff |
| AC-9 | `/docs` in a browser, on the shipped image | The help text shows for every parameter, `aggregation` is a list, and a query sent from the page answers `200` | Found by using the page | owner check (the session runs it with Playwright and reports) |

## Risks

- **Failure:** cancelling mid-query leaves a connection unusable or lost from the pool (AC-3). A deadline too short would refuse good queries; 60 seconds is above the slowest measured.
- **Correctness:** moving the parsing code changes a rule by accident; the existing time-input and DST tests run unchanged (AC-8).
- **Resource bounds:** 15 connections can still be held for up to the deadline and psycopg's cancel; before, they were held for good (AC-1, AC-3).
- **Recovery:** the first requests after a database restart (AC-4) or a freeze (AC-3).
- **Security:** does not apply: no new input, output or credential. `TimeoutError` text never reaches the caller.

## Build order

- [x] 1. The query module split and the small leftovers, tests unchanged (AC-8).
- [x] 2. The log key (AC-7) and the time parser (AC-12).
- [x] 3. The documentation text (AC-5, AC-6, AC-10, AC-11).
- [x] 4. Connections tested before use (AC-4).
- [x] 5. The deadlines (AC-1, AC-2, AC-3).
- [x] 6. F11's wording gaps, and the README under 1,000 words (AC-13).
- [x] 7. A description and samples for every setting in `.env.example` (AC-14).
- [x] 8. The design document near the top of the README (AC-15).
- [x] 9. The three production jobs and the Secrets rule (AC-16, AC-17).

Touches: `entrypoints/api/` (`query.py` new, `measurements.py`, `health.py`, `problems.py`), `entrypoints/sync.py`, `adapters/db/` (`engine.py`, `reads.py`), `core/local_time.py`, `logging.py`, `scripts/gate.sh`, `README.md`, `AGENTS.md` (one sentence), `.env.example`, `compose.yaml` and `adapters/aemet/payload.py` (words only, AC-13), and the tests named above.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

None open. Answered by the owner on 2026-12-15: add the three wording fixes of AC-13, describe every setting in `.env.example` (AC-14), make the design document easy to find (AC-15), say in the README how the three jobs run in production (AC-16), and bring the `AGENTS.md` rule up to date (AC-17).

## Review

### PASS (fingerprint afef8908e5e6 on base 3cf861d, 2026-12-15)

Gate: exit 0, seed 1399156008, 0 skipped. Tests failed without the code: yes (constants and `query.py` stubbed; the offset-minutes test by mutation).

For the owner: a frozen database now ends in a `503`, and a database restart costs callers nothing.
`/docs` explains every parameter; the README, `.env.example` and `AGENTS.md` carry the wording you asked for.
Risky part: cancelling reads. With 20 requests on a frozen database, all ended and the next 20 were `200`.

Fit: yes. Old and new time parsers agreed on 60,000 generated values, apart from the new message. The README has 997 words outside code and tables.

Design doc: no further edit. Both edits the spec names are in the working tree and covered by this fingerprint; commit them on their own.

Findings: None.

Set aside:
- The sync has no such deadline: its 50-minute limit is checked between months, so a frozen database can still hold a run. Not new; out of scope.
- On the shipped image some data requests to a frozen database answered after 70 seconds (60, then psycopg's 10). The spec accepts the extra wait; a caller's own timeout may end first.

Owner checks: None. AC-9 was run on the shipped image with Playwright: help on all five parameters, `aggregation` a list, query `200`.

Second review (Codex, six rounds):
- Fixed: readiness waiting for ever on a database that freezes at its last answer, and tests that could not fail on their rule (the route's description, one deadline over every read, liveness when the process is blocked, connections really closed).
- Rejected: scoping the `TimeoutError` handler to the database; nothing else in a request raises it.
- Left, Minor: the liveness timing starts after readiness first yields, so a readiness route that blocks before that would not be noticed; one `TimeRange` test covers what `to_utc`'s own test already does.
