# F10-readme: a short README that runs the service and explains its choices

Status: done
Depends on: F06-sync-once, F07-aggregated-modes, F08-http-contract, F09-madrid-calendar-ranges
Build plan step: 6 of `docs/design.html` (the README; scheduling is the next spec)

## Outcome

For a reviewer who has just cloned the repository, with Docker and an AEMET key. In five minutes they have a correct answer from real data, and in five more they know why the service is built this way, what it costs and what comes next.

Today's README stops at `/health/live`, never loads data, and mentions a "scheduled sync" that doesn't exist yet.

Not in scope: scheduling (the next spec, which updates the README), and any change to `src/`.

Design doc: no change.

### The README

**At most 1,000 words, code blocks and tables not counted.** Short sentences and plain words. Each fact appears once; detail lives in `docs/design.html` and `/docs`, linked rather than repeated. Eight sections:

1. **What it is:** two or three sentences and a one-line picture: `AEMET → sync → PostgreSQL → API → callers`. Requests never reach AEMET.
2. **Run it:** copy `.env.example` to `.env` and set the key (with the link to get one; use a personal e-mail, as AEMET has blocked corporate ones); `docker compose up --build -d`, which also applies the migrations; `docker compose run --rm sync` (at least 4 minutes for the default history, 2025-01 to now); one query with its answer. The query is the `hourly` one over 26 October 2025, a 25-hour day, so its answer shows the two 02:00 rows.
3. **Query it:** a small parameter table, one example each for `none`, `daily` and `monthly` without its answer, and a link to `/docs`. Then the rules a caller can get wrong:
   - no offset means Madrid time, and `+` is sent as `%2B`;
   - the range is `[start, end)`, at most 31 days raw, 366 hourly and 3,653 daily or monthly, plus an hour so a month with the autumn clock change fits;
   - a bucket cut by the range averages only the readings inside it, and means aren't rounded;
   - a local time that happens twice, or never, is refused rather than guessed;
   - `samples` against `expected` shows how complete a mean is.
4. **Why it's built this way:** the heart of the README. A table of six decisions, each with its reason and its cost:

   | Decision | Why | What it costs |
   | --- | --- | --- |
   | Copy AEMET's data into a store, and never call AEMET for a request | AEMET is slow, rate-limited and sometimes down; callers shouldn't notice | Data is as fresh as the last sync |
   | Record what was checked, in the same transaction as the readings | "AEMET has no data" and "we haven't looked" are different answers: `200` with nulls, or `503 data_not_ready` | A caller must handle that `503` |
   | One database, with no Redis or queue | One thing to run and back up; locks, cooldown and readings stay consistent | Repeated heavy queries are recomputed, apart from 5 minutes of HTTP caching |
   | Store every time in UTC, and use Madrid time only to read input, group and display | 23- and 25-hour days come out right on any server | Bucketing is our own code, so it is tested heavily |
   | Refuse an ambiguous local time | A wrong hour costs a trader more than a clear error | The caller has to send an offset |
   | Means in plain Python, one month at a time | Memory stays bounded, the code is easy to read, and pandas isn't needed | Slower than SQL for long ranges; SQL is the next step if measurement says so |

5. **Run it day to day:** running the sync again is safe and resumes; `--from YYYY-MM` rechecks from a month on; exit status 1 means someone should look. Then the two health endpoints and, under its own **Logs and troubleshooting** heading:
   - **Logs:** the API and the sync write one JSON object per line. One real request line is shown, then the command that finds a request from the `X-Request-ID` in its response: `docker compose logs --no-log-prefix api | grep <id>`. A `500` has its traceback under the same ID. Every line the sync itself writes has the run's `run_id`, and its last line sums up the run. The sync's lines go to the terminal and aren't kept, because `--rm` removes its container. `LOG_LEVEL=DEBUG` shows more.
   - **If something goes wrong:** one table of what you see, what it means and what to do. It covers all seven error codes, plus a sync that stops naming `aemet_api_key` (no key set), one that ends `auth_failed` (AEMET refused the key), one that ends `paused` or `outage` (AEMET asked for a wait, or is down: run it again later), and port 8000 in use (`API_PUBLISHED_PORT`).
6. **Settings:** one table from `.env.example`: name, default under compose, meaning. One line on what widening `HISTORY_START` takes: `docker compose up -d`, then the sync, at 10 s or more a month.
7. **Develop:** today's section, shortened to the install commands and the command table.
8. **Limits and what's next:**
   - **Data facts:** AEMET's newest readings on 14 December 2026 were from 13 March 2026, so the brief's two 2026 clock-change days are proven with made-up readings in tests; AEMET's values are usually labelled at the end of their 10 minutes, and buckets use the time as given; `station` is AEMET's own name; AEMET's metadata names fields differently from its payload, and the payload is followed; some readings arrive with every value missing and are served as nulls; a station missing from a combined answer is taken as having no data.
   - **Left to a deployment:** TLS, authentication, backups.
   - **Next, in order, each with what would trigger it:** an hourly schedule for the sync; freshness fields in the answer; a measurement at the largest ranges, then SQL means or a response cache if it shows a need; CI and images pinned by digest; wind measures for the wind-farm question, such as the mean of wind speed cubed, because power grows with the cube of wind speed and a plain mean understates it; metrics and alerts; the front end.

## Decisions

- D42: no automated tests for the README.
- D40: after F08 come the README, then scheduling, then freshness metadata.
- D17, D35, D37, D39, D43: the cache rule, input rules, sync rules, range limits and history start the README describes.
- D44 (approved 2026-12-15):
  - the 1,000-word limit and the eight sections above;
  - the six decisions in section 4, as the README's centre;
  - no throughput, latency or availability figure, because none has been measured on production-like hardware.

## Acceptance criteria

All are checked once by the reviewer, by hand; none adds a test.

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | The README is read | It has the eight sections in order and at most 1,000 words outside code blocks and tables. It has no feature or decision numbers, and no key | Owner (simple, easy to read); brief 11 | reviewer check |
| AC-2 | "Run it" is followed in a clean clone, with a placeholder key and without the sync | The stack starts, `/health/ready` answers `200`, and the first query answers `503 data_not_ready` | Brief 11; design Build plan step 6 | reviewer check |
| AC-3 | Every query is run against a store holding the recorded 26 October 2025 data, with the other months recorded as checked | Each answers `200`; all four aggregations are used; the shown answer is the API's, with whole rows left out only where marked `...`, and holds both 02:00 rows | Brief 4c, 6c; design README handoff | reviewer check |
| AC-4 | Every claim, setting, default, error code and troubleshooting row is compared with the code, and the log command is run with the ID of a real request | All are true, the command prints that request's line, and nothing unbuilt is described as built | Brief 9; design README handoff (troubleshooting); brief introduction | reviewer check |
| AC-5 | The owner follows "Run it" with the real key | The sync exits `0` and the first query gives the answer shown | Design Build plan step 6 | owner check |

## Risks

- **A command that doesn't work, or a false claim:** AC-2 to AC-5.
- **Too long to be read:** the word limit. AC-1.
- **Drift:** accepted by the owner. A later spec that changes a setting, code or answer updates the README too.
- **Secrets:** only a placeholder key appears. AC-1 and the secret scan.
- **Resource bounds and recovery:** no runtime code changes, so neither applies.

## Build order

- [x] 1. Sections 1 to 6, running each command and query once (AC-2, AC-3).
- [x] 2. Sections 7 and 8, then cut to the limit and check every claim against the code (AC-1, AC-4).

Touches: `README.md` only. There is no test to see fail first.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

None.

## Review

### PASS (fingerprint 7f575fda8718 on base c3af03b, 2026-12-15)

Gate: exit 0, seed 1338519627, 0 skipped. Tests failed without the code: not applicable, no tests (D42).

For the owner: the README is rewritten to eight sections, 788 words, so a new reader can load data, query it and see why it's built this way. The risky part is false claims: in a clean clone I ran the setup, all four queries, the log command, every error code and each sync ending. AEMET's answers were mocked for `outage` and `paused`, and `auth_failed` came from a malformed key, so the real AEMET was never called.

Fit: yes.

Design doc: no change.

Findings:
- Minor: `README.md`, `503 data_not_ready` row: "Run the sync" does nothing when the current month was synced under 55 minutes ago. I synced, asked for a range ending now, synced again (`checked: 0`) and got the same `503`. The row's other advice, ending the range before the last run, works.

Set aside:
- A sync that ends `aborted` (the store failed), or `complete` with months in `failed`, exits 1 and has no troubleshooting row: the spec's list omits both.

Owner checks: AC-5, with the real key in `.env`: `docker compose up --build -d`, then `docker compose run --rm --build sync; echo $?` prints `0` after at least 4 minutes; the first query gives the answer shown.
