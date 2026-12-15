# F07-aggregated-modes: hourly, daily and monthly means from the store

Status: done
Depends on: F03-madrid-buckets, F05-raw-endpoint
Build plan step: 5 of `docs/design.html` (first part: all modes; the rest of the HTTP contract follows in the next spec)

## Outcome

For the analysts and traders who call `GET /v1/measurements`. Today it answers only `aggregation=none`. After F07, `aggregation=hourly`, `daily` and `monthly` return per-field means in Europe/Madrid calendar buckets, with each bucket's `expected` reading count and per-field `samples`. The same coverage rules, snapshot and errors apply as for raw values.

Why it matters: aggregation is the brief's core request (4c, 7), and the DST rules F03 proved in the core only count once callers can reach them.

Not in scope:
- freshness metadata (`latest_reading`, `source_checked_at`, `refresh_due`), `X-Request-ID`, cache headers, `storage_unavailable`, 500/404/405 problems, request logs, `/health/ready` and the maximum-range workload measurement (each mode timed at its limit over 10 years of synthetic data for both stations, outside the gate, with health and short queries checked for responsiveness meanwhile): the next spec, which completes step 5;
- scheduling the sync (the spec after that);
- SQL aggregation (D12: only if measurement shows Python is too slow).

Design doc: in Means and sample density, "Read in station/time order and buffer only the current bucket’s valid values. Flush when the bucket changes, preserving that buffer across database batches." becomes "Read in station/time order, one Madrid calendar month at a time, and buffer only the current bucket’s valid values. Every bucket fits inside one Madrid month, so no bucket spans two reads."

### What gets built

- **Mode:** `MeasurementsQuery.aggregation` accepts `none`, `hourly`, `daily`, `monthly` (default `none`). Anything else is `422 invalid_input`; OpenAPI lists the four values.
- **Limits (D11):** settings `hourly_limit_days` (default 366, allowed 1 to 366) and `daily_limit_days` (default 3,653, allowed 1 to 3,653; used for `daily` and `monthly`), beside `raw_limit_days`. Env names `HOURLY_LIMIT_DAYS` and `DAILY_LIMIT_DAYS`, passed by compose like `RAW_LIMIT_DAYS` and listed in `.env.example`. The defaults are the design's limits and also the ceilings: an operator can lower a limit, never raise it past the design's measured capacity. A range longer than its mode's limit is `422 unsupported_range` through the existing `check_supported(limit=...)`.
- **Month reads (core, pure):** `madrid_months(time_range: TimeRange) -> tuple[TimeRange, ...]` in `core/aggregation.py`: the request range cut at each Europe/Madrid month start, in order, covering it exactly. Every hourly, daily and monthly bucket fits inside one Madrid month, so aggregating each piece separately gives the same buckets as the whole range at once.
- **Route:** for an aggregated mode, after the same coverage check as raw, each station's rows are read one Madrid month at a time (F05's `read_observations` over each piece, in the one snapshot) and passed to F03's `aggregate` for that piece. Each piece's read is an `await`, so a long query yields to other requests between months. Memory holds one month of one station's rows at most (under 4,500). The stored rows were validated when they were written, so they go to `aggregate` as read, without building a checked `Observation` per row; `aggregate` needs only `observed_at` and the field attributes.
- **Rows:** an aggregated row is `{"datetime": <bucket start in Madrid time>, <each requested field>: <mean or null>, "expected": <int>, "samples": {<each requested field>: <int>}}`, with fields in request order. This is the design's example. Every bucket overlapping the range is returned, including empty ones (means null, samples 0). A bucket that starts before `start` keeps its calendar label (F03 AC-5). `expected` counts only the requested part. The resolved `start` and `end` echo the query, as for raw.

## Decisions

- D4: every source row is stored, all-null ones too, so `expected` against `samples` shows gaps.
- D10: one endpoint; `aggregation` defaults to `none`; `fields` defaults to all three; results in request order, rows in time order.
- D11: range limits as settings: `none` 31 days, `hourly` 366 days, `daily` and `monthly` 3,653 days, measured as elapsed time.
- D12: aggregation in Python over stored rows; SQL aggregation only if measured too slow.
- D13: each aggregated row carries `expected` and per-field `samples`.
- D29: rows are read in station/time order and only the current bucket's values are buffered; mean is `math.fsum(values) / len(values)`, no rounding.
- D35: input rules (exact time form, unknown parameters and repeats are `422`, `unsupported_range` against `invalid_input`, `station: null` before any reading).
- D39 (approved 2026-12-15):
  - Rows are read one Madrid calendar month per query. That amends D29's "buffer carries across database batches": with bucket-aligned reads no buffer needs to carry.
  - One `daily_limit_days` setting covers both `daily` and `monthly`, matching D11's single figure.
  - The design's limits are ceilings for the settings.

## Acceptance criteria

All API criteria run against real PostgreSQL with an injected `now` and `history_start` that admit the dates used.

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | 89064's October 2026 acquired, with readings every ten minutes from `2026-10-24T23:00Z` to `2026-10-25T02:50Z`, temperature 1.0 in the first UTC hour, 2.0 in the second, 3.0 in the third, 4.0 in the fourth. `GET ...station=89064&start=2026-10-24T23:00:00Z&end=2026-10-25T03:00:00Z&aggregation=hourly&fields=temperature`, under server zones `UTC` and `Pacific/Auckland` | `200`; `start` `2026-10-25T01:00:00+02:00`, `end` `2026-10-25T04:00:00+01:00`. Four rows: `01:00:00+02:00` 1.0, `02:00:00+02:00` 2.0, `02:00:00+01:00` 3.0, `03:00:00+01:00` 4.0, each with `expected` 6 and `samples` `{"temperature": 6}`, and no other keys. Likewise, with March 2026 acquired and readings every ten minutes, hourly from `2026-03-29T00:00:00Z` to `2026-03-29T02:00:00Z` gives two rows, `2026-03-29T01:00:00+01:00` then `2026-03-29T03:00:00+02:00` (no 02:00), each with `expected` 6. Identical in both zones | Brief DST example, 4c, 6b–6d, 7b; design response example | `tests/api/test_aggregated.py::test_hourly_crosses_both_dst_changes` |
| AC-2 | October 2026 acquired for both stations; 89064 has readings across 25 October 2026 Madrid time, 89070 none and never named. `GET ...station=89064,89070&start=2026-10-25T00:00:00&end=2026-10-26T00:00:00&aggregation=daily` | `200`; one row each, `2026-10-25T00:00:00+02:00` with `expected` 150. 89064's means are the hand-written means of its readings, with all three fields and `samples` per field. 89070 has `station: null`, all three means null, `samples` all 0. Results in request order. Likewise, daily over 29 March 2026 Madrid time with March acquired gives one row, `2026-03-29T00:00:00+01:00`, with `expected` 138 (23 hours) | Brief 4b, 6b, 7b (empty is null); design (known-empty is a success); D4, D13, D35 | `::test_daily_over_the_long_and_short_days_per_station` |
| AC-3 | Only November 2025 acquired, for 89064. `GET ...station=89064&start=2025-11-15T00:00:00&end=2025-12-01T00:00:00&aggregation=monthly` | `200`; one row labelled `2025-11-01T00:00:00+01:00` with `expected` 2304 (16 days of the request, not the whole month); the range's UTC months are all acquired, so no `503` | Brief 6b (local calendar month); design (partial request; coverage of the requested interval) | `::test_monthly_partial_month_counts_only_the_request` |
| AC-4 | The same aggregated request as AC-1, but October 2026 never acquired for 89064 | `503 data_not_ready` naming 89064's 2026-10 window, as raw does | Design (no partial success); brief 8 | `::test_aggregated_unknown_acquisition_is_data_not_ready` |
| AC-5 | Both stations acquired for February to April 2026, with irregular readings: gaps, an all-null row, fields missing in some rows. Daily from `2026-02-15T00:00:00` to `2026-04-15T00:00:00` Madrid | 59 rows per station. Every row equals, within `1e-12`, F03's `aggregate` run once over that station's full row list for the whole range. Cutting the read into Madrid months changes nothing | Design Means and sample density (batch boundaries must not change the result) | `::test_month_reads_match_one_pass_over_the_whole_range` |
| AC-6 | `madrid_months` for `2026-02-15T00:00+01:00` to `2026-04-15T00:00+02:00`, and for a range inside one Madrid month, under server zones `UTC` and `Pacific/Auckland` | `(2026-02-14T23:00Z–2026-02-28T23:00Z, 2026-02-28T23:00Z–2026-03-31T22:00Z, 2026-03-31T22:00Z–2026-04-14T22:00Z)`; the in-month range comes back as itself, alone | Design (Madrid calendar months, DST-aware) | `tests/unit/test_aggregation.py::test_madrid_months_cut_at_local_month_starts` |
| AC-7 | Default limits: hourly for exactly 366 days and for 366 days plus 1 s; daily and monthly for exactly 3,653 days and 3,653 days plus 1 s; `aggregation=weekly`; `aggregation` given twice | The exact limits pass the bounds check; one second more is `422 unsupported_range` with the supported bounds; `weekly` and the repeat are `422 invalid_input`; none of these needs a database. OpenAPI lists `none`, `hourly`, `daily`, `monthly` | D11, D35; design Work limits | `tests/api/test_aggregated.py::test_each_mode_has_its_range_limit` |
| AC-8 | `HOURLY_LIMIT_DAYS` 0 or 367; `DAILY_LIMIT_DAYS` 0 or 3654; both unset; `HOURLY_LIMIT_DAYS=7` with an 8-day hourly request | Out-of-range values are refused at startup naming the setting; unset gives 366 and 3,653; the 8-day request is `422 unsupported_range`. Compose passes both names, defaulting to 366 and 3,653 | D11; Conventions (bounded work) | `tests/unit/test_settings.py::test_aggregate_limits_are_bounded`, `tests/compose/test_stack.py::test_api_receives_the_aggregate_limits` |
| AC-9 | A 3-month daily request; after the route reads the first Madrid month, another connection commits a new reading in the third month | The response doesn't contain the new reading: every month's read is in the one snapshot | Design (one repeatable-read snapshot per response) | `tests/api/test_aggregated.py::test_month_reads_share_one_snapshot` |

## Risks

- **Wrong buckets at DST changes or month edges:** a DST day or a partial month mislabelled or miscounted. AC-1, AC-2, AC-3 and AC-6, under two server zones.
- **Splitting the read changes the result:** a bucket cut between two reads, or a lost row at a month edge. AC-5 and AC-6.
- **An aggregated query hides missing data:** an empty answer where acquisition is unknown. AC-4, and AC-2 for the known-empty case.
- **Unbounded work:** a 10-year query reading everything into memory, or a limit raised past capacity. AC-7 and AC-8, and month-sized reads (at most 4,500 rows per station each).
- **Inconsistent reads:** a sync commit landing between month reads. AC-9.
- **Security:** no new input reaches SQL or the filesystem. `aggregation` is a closed set and the limits are bounded at startup. Nothing else applies.
- **Recovery:** read-only feature; a failed request changes nothing. Database outages are the next spec's `storage_unavailable`.

## Build order

- [x] 1. `madrid_months` in `core/aggregation.py` (AC-6).
- [x] 2. Limit settings, compose and `.env.example` (AC-8).
- [x] 3. `aggregation` values and per-mode limits in the query and bounds check (AC-7).
- [x] 4. Aggregated route path: month reads, `aggregate`, row shape (AC-1, AC-2, AC-3, AC-4).
- [x] 5. Batch invariance and snapshot checks (AC-5, AC-9).

Touches: `src/aemet_antarctic/core/aggregation.py`, `settings.py`, `entrypoints/api/measurements.py`, `compose.yaml`, `.env.example`, `tests/unit/test_aggregation.py`, `tests/unit/test_settings.py`, `tests/api/test_aggregated.py`, `tests/compose/test_stack.py`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

- Q1 (answered by the owner, 2026-12-15: yes to both proposals; FAIL count restarts. Blocked after 3 FAILs; the overflow finding came back): the Codex second review after the third PASS found the divide-first mean (the FAIL 2 fix) wrong both ways: three readings of `sys.float_info.max` still overflow (each division rounds up), and `[1e17, -99999999999999984.0, 0.0]` gives 4.0 instead of 5.333… (cancellation lost). It also showed AC-2 and AC-3 lack the second server zone that Risks requires. Proposed: (1) keep D29's `math.fsum(values) / len(values)`, and only when it overflows fall back to `statistics.mean(values)` (exact, through fractions); drop the second Design doc edit; tests for both inputs; (2) run AC-2 and AC-3 under both server zones. Owner: approved.

- Q2 (answered by the owner, 2026-12-15: change asked after the PASS; FAIL count restarts): the query's aggregation values repeat `Period`'s (`measurements.py:53`). Derive them from `Period` (plus `none`), so the mode names are written once (Conventions: Reuse); requests, errors and OpenAPI's four listed values stay as they are.

## Review

### PASS (fingerprint 62faca3ccfc6 on base d7ed315, 2026-12-15)

Gate: exit 0, seed 1194126453, 0 skipped (2 deselected: the live smoke check). Tests failed without the code: yes, on their assertions (`madrid_months` and the two settings fields stubbed in the base copy; the overflow tests fail there with `OverflowError` from `fsum`); AC-9 also fails with the snapshot switched to `READ COMMITTED`.

For the owner: `aggregation=hourly|daily|monthly` returns Madrid-calendar means with `expected` and per-field `samples`, read one Madrid month per query in one snapshot, limits capped at the design's figures. The mode type is `Literal["none"] | Period` (Q2), with one before-validator keeping the single four-value error. The risky part is the month cut; AC-5, AC-6 and AC-9 cover it.

Fit: yes.

Design doc: the edit the spec's Design doc line names, in Means and sample density.

Findings:
- Minor: `test_lowered_limits_are_enforced` asserts only the detail's prefix, not the day count.
- Minor: `test_mean_keeps_cancellation_between_large_values` passes on the base too (plain `fsum / len` is right there); it guards against the earlier divide-first mean, not against missing code.

Set aside: None.

Owner checks: None.
