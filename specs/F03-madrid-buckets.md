# F03-madrid-buckets: Madrid buckets, per-field means and sample counts

Status: done
Depends on: F02-time-input
Build plan step: 2 of `docs/design.html`

## Outcome

For the aggregated endpoint (built later) and the traders who read its numbers. Today nothing groups readings into hours, days or months.

After F03, one pure function takes one station's readings in time order, a resolved `TimeRange`, a period (hourly, daily or monthly) and the selected fields. It yields one bucket at a time, from the bucket holding the range's start up to the range's end. Each bucket has:
- its start, the Madrid local start of the hour, day or month (an aware UTC instant inside the code; the endpoint renders it in Madrid);
- each selected field's mean over the bucket's readings inside the range, or `None` when it has none;
- `expected`, the number of ten-minute slots of the bucket that fall inside the range;
- `samples`, each selected field's count of readings with a value.

Buckets follow Madrid's calendar, so the brief's 25 October day has 25 hours and two 02:00 buckets, and 29 March has 23 hours and no 02:00 bucket. The result is the same under any server time zone. The function holds only the current bucket's values, so a ten-year daily query doesn't load ten years into memory.

Why it matters: this is where a fixed 24-hour day, an averaged average or a zero-filled gap would quietly give a trader a wrong number.

Not in scope:
- reading from the database, and batching (step 3; the function takes one iterable, so batch boundaries don't exist here);
- the `none` aggregation (raw rows, served by the raw endpoint);
- per-station grouping and response shape (step 5; the function handles one station);
- work limits and history bounds (step 3 and step 5).

Design doc: no change.

### What gets built

- **`Field` (`core/observations.py`):** a `StrEnum` of `temperature`, `pressure` and `wind_speed`, whose values are `Observation`'s attribute names.
- **`Period` (`core/aggregation.py`):** a `StrEnum` of `hourly`, `daily` and `monthly`. The endpoint's `none` stays outside it; the raw endpoint serves those rows.
- **`Bucket`:** frozen and slotted, with `start` (aware UTC), `means: Mapping[Field, float | None]`, `expected: int` and `samples: Mapping[Field, int]`. Both mappings hold exactly the selected fields, in the order given.
- **`aggregate(observations, time_range, period, fields) -> Iterator[Bucket]`:** a generator.
  - **Bucket starts** are the Madrid start of the hour, day or month holding an instant, converted to UTC:
    - an hour starts at the instant's Madrid hour (the fold is kept, so the two 02:00 hours stay apart);
    - a day at local midnight;
    - a month at local midnight on the 1st.
  - **The next bucket's start:**
    - **Hours step in UTC:** the bucket's UTC start plus one hour. Every Madrid hour is exactly one UTC hour, because Madrid's offsets are whole hours. Stepping the wall clock instead would skip the second 02:00 in autumn, since 02:00+02:00 plus one wall hour is 03:00+01:00. *My call.*
    - **Days and months step on the local calendar:** the next local midnight or 1st, converted to UTC; never a fixed 24 hours or 30 days. Midnight in Madrid always exists and is unambiguous in the supported era (Madrid changes clocks at 02:00 and 03:00).
  - **Small cases the builder decides, said here so the reviewer agrees:** equal timestamps aren't "out of order" (only a strictly earlier one is); `fields` is never empty or repeated (the endpoint's query model guarantees that).
  - **Readings outside `[start, end)`** are skipped before anything is counted.
  - **The mean** is `math.fsum(values) / len(values)` over the field's non-`None` values, with no rounding. A reading with all three fields missing counts toward `expected` but adds no samples (D4).
  - **`expected`** counts the UTC ten-minute grid instants (minutes 00, 10, …, 50) in the overlap of the bucket and the range.
  - **Every bucket** that overlaps the range is yielded, including buckets with no readings (means `None`, samples 0).
  - **Readings out of time order** (an `observed_at` earlier than the previous one) raise `ValueError`. That is a caller bug, and silently splitting a bucket would give two wrong means.
- **Tests** go in `tests/unit/test_aggregation.py`:
  - Readings come from a plain builder function.
  - Expected labels, counts and boundaries are written by hand from the brief and the design's DST table.
  - Every test runs under the `UTC` and `Pacific/Auckland` server time zones (the existing `server_tz` fixture).
  - Means are compared with `math.isclose`.

## Decisions

- D4: every row is kept, including all-null rows; such a row adds no samples.
- D5: aggregation is pure core code: no I/O, no clock.
- D12: aggregation runs in Python; the database only reads rows.
- D13: aggregated rows carry `expected` and per-field `samples`.
- D29 (amended by the design): rows are read in order and only the current bucket's values are buffered. Each mean is `math.fsum(values) / len(values)`, with no forced rounding.

## Acceptance criteria

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | Hourly, 24 Oct 23:00Z to 25 Oct 03:00Z 2026, with a reading every ten minutes | Four buckets, rendered `2026-10-25T01:00:00+02:00`, `02:00:00+02:00`, `02:00:00+01:00`, `03:00:00+01:00`, each with `expected` 6 | Brief DST example; brief 6b, 6c | `tests/unit/test_aggregation.py::test_hourly_autumn_day_has_two_0200_buckets` |
| AC-2 | Hourly, 29 Mar 00:00Z to 02:00Z 2026 | Two buckets, `2026-03-29T01:00:00+01:00` and `03:00:00+02:00`; no 02:00 bucket | Brief 6c; design Time and statistics | `::test_hourly_spring_day_has_no_0200_bucket` |
| AC-3 | Daily over 25 October 2026 and over 29 March 2026 (whole local days) | One bucket `2026-10-25T00:00:00+02:00` with `expected` 150 (24 Oct 22:00Z to 25 Oct 23:00Z); one `2026-03-29T00:00:00+01:00` with `expected` 138 (28 Mar 23:00Z to 29 Mar 22:00Z) | Design DST table; brief 6b, 6c | `::test_daily_buckets_follow_local_midnight` |
| AC-4 | Monthly over October 2026, March 2026 and February 2024 (whole local months) | `2026-10-01T00:00:00+02:00` with `expected` 4470 (745 hours); `2026-03-01T00:00:00+01:00` with 4458 (743 hours); `2024-02-01T00:00:00+01:00` with 4176 (29 days) | Brief 6b (local calendar month); design (no 30-day or UTC month) | `::test_monthly_buckets_follow_the_local_calendar` |
| AC-5 | Hourly, `2026-07-01T14:20:00+02:00` to `15:00:00+02:00`, with readings at 14:00 and 14:10 local as well | One bucket `2026-07-01T14:00:00+02:00` (label before the start) with `expected` 4; the 14:00 and 14:10 readings are not counted | Design (partial request) | `::test_partial_bucket_counts_only_the_requested_part` |
| AC-6 | One hour with temperatures 0.0 five times and 0.1 once | Mean within `1e-12` of 0.1/6 (about 0.016667), not rounded to 0.02 | Brief 7b; design Means and sample density | `::test_mean_is_not_rounded` |
| AC-7 | One hour of six on-grid readings, one of them all-null; of the other five, temperature in all five, pressure in four, wind speed in none | `samples` temperature 5, pressure 4, wind_speed 0; wind_speed mean `None`; `expected` 6; the all-null row adds no samples | Brief 7b (missing ignored); D4, D13 | `::test_fields_are_averaged_independently` |
| AC-8 | Hourly over two hours with readings only in the first; and fields `(temperature,)` only | The second bucket is yielded with means `None`, samples 0, `expected` 6; with one field selected, `means` and `samples` hold only `temperature` | Brief 7b (empty bucket is null), 4d; design Empty data | `::test_empty_bucket_is_null_and_unselected_fields_are_absent` |
| AC-9 | A one-pass iterator of readings across two hours, recording how far it has been read; and readings with one out of time order | After taking the first bucket, nothing past the first reading of the second hour has been read; the out-of-order input raises `ValueError` | Design (buffer only the current bucket) | `::test_reads_lazily_and_refuses_unordered_input` |
| AC-10 | Every test above under server time zones `UTC` and `Pacific/Auckland` | Identical results | Brief 6d | the `server_tz` fixture over the whole module |

## Risks

- **Fixed-length days or months:** a 24-hour day or a UTC month moves every boundary on DST days and month ends (AC-1 to AC-4).
- **The repeated hour merged:** truncating a Madrid time without keeping its fold puts both 02:00 hours in one bucket (AC-1).
- **Averaging wrong:** a rounded mean, a zero-filled gap, a missing field counted, or one field's gap dropping the others (AC-6, AC-7).
- **Partial ranges:** readings before the start counted, or `expected` counted over the whole bucket (AC-5).
- **Unbounded memory:** materialising the whole range before grouping (AC-9).
- **Server time zone:** any local-time call without `MADRID` (AC-10).
- **Recovery:** doesn't apply; a pure function with no state.

## Build order

- [x] 1. `Field`, `Period`, `Bucket`, and bucket starts and ends for each period (AC-1 to AC-4).
- [x] 2. `aggregate`: range filtering, `expected`, means and samples (AC-5 to AC-8).
- [x] 3. Lazy reading and the order check (AC-9), with every test under two server zones (AC-10).

Touches: `src/aemet_antarctic/core/observations.py` (`Field`), `src/aemet_antarctic/core/aggregation.py`, `tests/unit/test_aggregation.py`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

- Q1 (answered by the owner, 2026-12-14: one more builder round to add the test; FAIL count restarts): blocked after 3 FAILs. The third is a confirmed second-review finding: `expected` is never tested with a range bound off the ten-minute grid. Changing `_slots_before` (`aggregation.py:112-114`) from ceiling to floor passes all 32 aggregation tests (confirmed in a scratch copy). Hourly 2026-07-01T12:25:00Z to 13:00:00Z must give `expected` 3; the floor version gives 4. The code is correct today. Owner: send it to the builder for one more round (add that test), or decide otherwise.
- Q2 (answered by the owner, 2026-12-14, after PASS): add a test that puts readings into consecutive daily and monthly buckets. Daily: 24 Oct 12:00Z to 26 Oct 12:00Z 2026 with readings either side of each local midnight gives three buckets (`expected` 60, 150, 78) with the right readings in each; monthly: 15 Dec 2025 12:00Z to 1 Mar 2026 12:00Z gives four buckets (`expected` 2370, 4464, 4032, 78), crossing a 28-day February. A daily step of a fixed 24 or 25 hours, and a monthly step of a fixed 31 days, must fail them.

## Review

### PASS (fingerprint ba17e3be557f on base e269f4c, 2026-12-14)

Gate: exit 0, seed 4219915020, 0 skipped (218 passed, 2 deselected). Tests failed without the code: yes (stubbed `aggregate` yielding nothing: all 38 test runs fail on their assertions; mutations each fail their named test: fixed 24-hour day, fixed 25-hour day, fixed 31-day month, December `next_month` without the year carry).

For the owner: adds `Field`, `Period`, `Bucket` and a lazy `aggregate` generator grouping one station's ordered readings into Madrid hours, days and months with `fsum` means, `expected` and `samples`; `next_month`, `at` and the server-zone fixture are now shared. Since the last PASS, only Q2's two tests were added (consecutive daily buckets across 25 October; monthly December to March across a 28-day February), with hand-checked counts 60/150/78 and 2370/4464/4032/78. The risky part is bucket stepping across DST and month ends, and clipping partial buckets at both range ends.

Fit: yes.

Design doc: no change.

Findings: None. Q2 is closed: a fixed 24- or 25-hour day step fails `test_consecutive_daily_buckets_split_readings_at_local_midnight`, and a fixed 31-day month step fails `test_consecutive_monthly_buckets_split_readings_at_the_local_first`.

Set aside:
- Batch invariance (design step 2 evidence) is deferred to step 3 by the spec's Not in scope.
- Off-grid readings could make `samples` exceed `expected`; the design relies on the grid validated at ingestion (F01), so not this function's job.

Owner checks: None.
