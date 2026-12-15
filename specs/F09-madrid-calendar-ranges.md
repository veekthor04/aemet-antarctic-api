# F09-madrid-calendar-ranges: every whole Madrid month and year can be asked for

Status: done
Depends on: F05-raw-endpoint, F06-sync-once, F07-aggregated-modes
Build plan step: 5 of `docs/design.html` (a correction to the HTTP contract, made before the README)

## Outcome

For callers who ask for whole months and years in Madrid time, which is how the brief describes the data. Two natural requests are refused today with `422 unsupported_range`:

1. **All of October, raw:** `start=2025-10-01T00:00:00&end=2025-11-01T00:00:00`. With the extra hour of the clock change it lasts 31 days and 1 hour, over the 31-day limit.
2. **The first month or year of the history:** with `HISTORY_START=2025-01`, `start=2025-01-01T00:00:00&end=2026-01-01T00:00:00&aggregation=monthly`. The history starts at midnight UTC, which is 01:00 in Madrid, so Madrid's midnight falls an hour before it.

After this, both work, and no other rule changes.

Why it matters: "monthly means for 2025" on a default local setup is a likely first request, and a refusal looks like a defect.

Not in scope: new limits, other changes to which months are due, and the README.

Design doc, three edits:
- Work limits row: "Initial limits: 31 elapsed days raw, 366 hourly, 3653 daily/monthly" becomes "Initial limits: 31 elapsed days raw, 366 hourly, 3653 daily/monthly, each plus one hour so that a Madrid month with the autumn clock change fits".
- `HISTORY_START` paragraph: after "defines the supported archive" add ", from that month's first midnight in Madrid; the sync therefore also fetches the UTC month before it, which holds that first hour or two".
- "Initial load" table: 264 and 24 month windows and envelope attempts become 265 and 25. The stated times still hold.

### What gets built

- **Limit (`core/coverage.py`):** a range may last up to the mode's limit plus one hour, for all modes. The error text and the settings are unchanged.
- **History start (`core`):** the first supported instant is 00:00 Madrid time on the first day of the `HISTORY_START` month. One function gives that instant, and both the bounds check and the sync's month list use it, so they can't disagree.
- **Sync (`core/plan.py`):** `configured_months` begins with the UTC month that holds that instant, always the one before `HISTORY_START`. That is one more AEMET fetch, about 10 s, on a first load. It follows the same due rules as any other month.
- **`--from`:** unchanged. A month before `HISTORY_START` is still refused, and `--from` with the first month doesn't recheck the extra month; normal runs do, when it is due.
- **An existing store** answers `503 data_not_ready` for that first hour until the next normal sync, then works. No migration.

## Decisions

- D7: history starts in 2005-01 by default and 2025-01 under compose.
- D11: limits of 31, 366 and 3,653 days, measured as elapsed time.
- D37: which months are due.
- D43 (approved 2026-12-15):
  - One extra hour on every limit. Counting Madrid calendar days instead would be stricter, but it needs rules for limits that land on a skipped or repeated hour. The cost here is that an ordinary range may also run one hour over, at most 6 more rows per station.
  - The extra month is fetched whole, because the store records coverage by UTC month. Changing compose's default to `2024-12` instead would hide the problem locally and leave it for every other value.

## Acceptance criteria

API criteria run against real PostgreSQL, `now` fixed at 2026-12-14T12:00Z, history from 2025-01, unless they say otherwise.

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | September and October 2025 recorded as checked; `GET` raw for `2025-10-01T00:00:00` to `2025-11-01T00:00:00`, no offsets | `200`, with `start` `2025-10-01T00:00:00+02:00` and `end` `2025-11-01T00:00:00+01:00` | Brief 4a, 6c | `tests/api/test_measurements.py::test_the_whole_of_october_can_be_read_raw` |
| AC-2 | For each limit (31, 366, 3,653 days): a range of the limit plus 1 hour, and one a second longer | The first passes the bounds check. The second is `422 unsupported_range` and names the limit in days | D11; this spec | `tests/unit/test_coverage.py` and `tests/api/test_aggregated.py::test_each_mode_has_its_range_limit` |
| AC-3 | December 2024 to December 2025 recorded as checked, with one reading at `2024-12-31T23:00:00Z`; `monthly` for `2025-01-01T00:00:00` to `2026-01-01T00:00:00` | `200` with 12 rows, the first labelled `2025-01-01T00:00:00+01:00` and including that reading in `samples` | Brief 6b | `tests/api/test_aggregated.py::test_the_first_supported_year_is_whole` |
| AC-4 | `start=2024-12-31T22:59:59Z`, one second before Madrid's midnight | `422 unsupported_range`, with `supported.start` `2025-01-01T00:00:00+01:00` | Design input rules (supported history) | `tests/api/test_measurements.py::test_ranges_outside_the_supported_bounds_are_refused` |
| AC-5 | `HISTORY_START` in winter (2025-01), in summer (2025-07) and at the earliest allowed (1988-06) | The first supported instant is `2024-12-31T23:00Z`, `2025-06-30T22:00Z` and `1988-05-31T22:00Z`, and the sync's first month is 2024-12, 2025-06 and 1988-05 | Brief 6b, 6d | `tests/unit/test_plan.py::test_configured_months_cover_the_first_madrid_midnight` |
| AC-6 | A first sync with `HISTORY_START=2025-10`, then a query starting at `2025-10-01T00:00:00` | September 2025 is fetched as well, and the query answers `200`, not `503` | This spec | `tests/sync/test_run.py::test_a_first_load_covers_the_first_madrid_midnight` |
| AC-7 | `--from` with the month before `HISTORY_START`, and with the `HISTORY_START` month | The first is refused as today. The second plans no month before `HISTORY_START` | D37; this spec | the existing `--from` tests in `tests/sync/test_run.py` |

## Risks

- **The API and the sync disagree about where history starts**, so the first hour stays `503` for good: one shared function; AC-5 and AC-6.
- **The fix loosens too much:** AC-2 and AC-4 check one second either side.
- **Changed test expectations:** existing tests assert the old bounds (`2025-01-01T01:00:00+01:00`, the limit plus one second) and the old month list. Expected values that follow from the extra month or hour change. Where a new value would lose what a test proves, its input moves instead: the over-limit and before-history cases move to the new bound, and `test_deadline_stops_new_work_and_the_next_run_resumes` starts its history a month later so that the resumed run still ends `complete`. No assertion is removed or weakened, and the commit message gives the reasons.
- **Resource bounds:** at most one more hour of readings per request and one more AEMET fetch per first load.
- **Recovery:** the extra month is an ordinary ledger month, so interruption and resuming work as before.
- **Security:** no new input or output.

## Build order

- [x] 1. The shared first instant, and the month list (AC-5, AC-7).
- [x] 2. The bounds check: first instant and extra hour (AC-2, AC-4).
- [x] 3. The API and sync tests (AC-1, AC-3, AC-6).

Touches: `src/aemet_antarctic/core/{coverage.py, plan.py}` and wherever the shared function fits in `core/`; `tests/unit/{test_coverage.py, test_plan.py}`, `tests/api/{test_measurements.py, test_aggregated.py}`, `tests/sync/test_run.py`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

None.

## Review

### PASS (fingerprint c9141dea4353 on base 623b8f9, 2026-12-15)

Gate: exit 0, seed 446724973, 0 skipped. Tests failed without the code: yes (36 cases, with the new function stubbed to the old behaviour).

For the owner: whole Madrid months and years now pass the bounds, including October raw and the first supported month. One function sets where history starts for both the API and the sync. Risky part: every first load, and every existing store's next sync, fetches one extra UTC month.

Fit: yes. 1,256 whole-month, whole-year and ten-year ranges since 1988-06 passed the bounds under two server time zones.

Design doc: the three edits listed under Outcome, exactly as written there; the counts 265 and 25 were checked.

Findings:
- Minor: `src/aemet_antarctic/entrypoints/api/measurements.py:223`: the `_limit` docstring still says "The longest range `aggregation` may ask for"; the longest is now an hour more.
- Minor: the draft `specs/F10-readme.md` is staged with this change; leave it out of F09's commits.

Set aside:
- The refusal says "longer than 31 days" although 31 days and 1 hour is allowed: the spec keeps the text.
- If the extra month fails, `--from` can't target it: the spec refuses it, and normal runs retry it while it is unknown.

Owner checks: None.
