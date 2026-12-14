# F02-time-input: resolve request times to UTC instants

Status: done
Depends on: F01-source-contract
Build plan step: 2 of `docs/design.html`

## Outcome

For the API features built next (the raw and aggregated endpoints) and the people who call them. A caller writes `start` and `end` as wall-clock times, with or without an offset. Today nothing turns those into the UTC instants the store is keyed by.

After F02, one pure function resolves a parsed datetime to an aware UTC instant:
- An explicit offset is honoured exactly.
- A naive value is read as Europe/Madrid local time.
- A naive value in the repeated autumn hour is refused as ambiguous, naming its two possible offsets so the caller can pick one.
- A naive value in the spring gap is refused as nonexistent.

A second function renders an instant back in Madrid time with its offset. A `TimeRange` value holds a resolved half-open range whose end follows its start. Every result is the same whatever the server's time zone.

Why it matters: a wrong instant at the input moves every bucket and mean after it, silently. The brief's DST days are exactly where a naive library default picks an hour on the caller's behalf.

Not in scope:
- parsing query strings and the accepted text format (the endpoint's query model, step 3);
- history and future bounds, and the work limits per aggregation (they need settings; step 3 and step 5);
- buckets, means and sample counts (F03);
- HTTP status codes and problem bodies (the endpoints map these exceptions).

Design doc: in "Time and statistics", replace "Use pinned runtime/time-zone data in the deployment and run tests under multiple server TZ settings." with "Use the runtime image's time-zone database (no extra package); the tests check Madrid's DST transitions, so missing or wrong zone data fails the gate. Run tests under multiple server TZ settings."

### What gets built

- **Time-zone data:** Madrid's rules come from the machine's time-zone database (the `python:3.14-slim` image ships Debian's); no `tzdata` package (owner, 2026-12-14). The DST criteria below are what catch missing or wrong data.
- **Module `core/local_time.py`** (not `core/time.py`, which reads like the standard library's `time`): `MADRID: Final = ZoneInfo("Europe/Madrid")`, pure functions, no clock.
- **`to_utc(value: datetime) -> datetime`:**
  - An aware value is converted with `astimezone(UTC)`; its offset decides the instant, even if Madrid used a different offset at that moment.
  - A naive value is tried as Madrid with `fold=0` and `fold=1`, and each candidate is round-tripped through UTC back to Madrid. If neither candidate survives the round trip unchanged, the value is in the spring gap. If both survive and give two different instants, it is ambiguous. Otherwise it is an ordinary local time. This is the design's rule in "Time and statistics"; never rely on `zoneinfo`'s silent choice.
- **Errors (core exceptions, no HTTP):** a base `TimeInputError` with three subclasses.
  - `NonexistentLocalTimeError(value)`: the naive value is in the spring gap.
  - `AmbiguousLocalTimeError(value, offsets)`: `offsets` holds the two offsets as `timedelta`s, earlier instant first (for 2026-10-25T02:30 that is +02:00, then +01:00). The endpoint later uses them in the 422 message.
  - `TimeOutOfRangeError(value)`: converting an aware value overflows `datetime`'s range, for example `9999-12-31T23:59:59-01:00` or `0001-01-01T00:00:00+01:00`. It must never escape as a bare `OverflowError`. A naive value can't overflow: before 1901 Madrid used local mean time (-00:14:44), and its later offsets never reach year 10000. So no guard for the naive case; it would be dead code. *My call.*
- **`to_madrid(instant: datetime) -> datetime`:** an aware instant shown in Madrid time with its offset (brief 6a). A naive argument is a programming error: `ValueError`. No overflow handling: it only renders instants read from the store, which start at the configured history (1988 at the earliest). *My call.*
- **`TimeRange`:** a frozen, slotted value with `start` and `end`, both aware UTC, half-open (`start <= t < end`). `TimeRange.resolve(start, end)` resolves both through `to_utc`. When the resolved `end` is not after `start`, it raises `EmptyRangeError` (a `TimeInputError`). Equality is by instant: `02:00+02:00` to `02:00+01:00` on 25 October 2026 is a one-hour range, not an empty one.
- **Tests:** in `tests/unit/test_local_time.py`. Expected instants are written by hand from the brief and the design's DST table, never computed with the code under test. Every test runs under at least two server time zones (the existing `server_tz` fixture), one of them far from Madrid (for example `Pacific/Auckland`).

## Decisions

- D5: the time rules are pure core code; no framework, driver or clock.
- D14 (superseded by the design): a naive time in the repeated hour is ambiguous and is refused, asking for an explicit offset; a spring-gap time is refused; an explicit offset always decides the instant.
- D26: one way to do each recurring thing; this is the module every later time rule builds on.
- D34 (approved by the owner, 2026-12-14): Madrid's rules come from the system time-zone database, not a pinned `tzdata` package; the DST tests guard it.

## Acceptance criteria

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | `to_utc` of `2026-07-01T14:00:00+02:00`, `2026-07-01T14:00:00Z`, and `2026-07-01T14:00:00-05:00` | 12:00Z, 14:00Z and 19:00Z on 1 July 2026 | Brief 4a (offset honoured) | `tests/unit/test_local_time.py::test_explicit_offset_decides_the_instant` |
| AC-2 | `to_utc` of naive `2026-07-01T14:00:00` and `2026-01-15T09:00:00` | 12:00Z on 1 July and 08:00Z on 15 January (summer +02:00, winter +01:00) | Brief 4a (no offset means Madrid) | `::test_naive_time_is_madrid_local` |
| AC-3 | `to_utc` of naive `2026-10-25T01:59:59`, `2026-10-25T02:00:00`, `2026-10-25T02:30:00`, `2026-10-25T02:59:59`, `2026-10-25T03:00:00` | 23:59:59Z on 24 October; `AmbiguousLocalTimeError` with offsets (+02:00, +01:00) for the three 02:xx values; 02:00Z for 03:00 | Brief DST example (02:00 twice); design Time and statistics | `::test_repeated_autumn_hour_is_ambiguous` |
| AC-4 | `to_utc` of `2026-10-25T02:00:00+02:00` and `2026-10-25T02:00:00+01:00` | 00:00Z and 01:00Z on 25 October: the explicit offset resolves the repeated hour | Brief DST example; design API contract | `::test_offset_picks_either_repeated_hour` |
| AC-5 | `to_utc` of naive `2026-03-29T01:59:59`, `2026-03-29T02:00:00`, `2026-03-29T02:30:00`, `2026-03-29T03:00:00` | 00:59:59Z; `NonexistentLocalTimeError` for 02:00 and 02:30; 01:00Z for 03:00 | Design (spring gap always refused) | `::test_spring_gap_is_nonexistent` |
| AC-6 | `to_utc` of `9999-12-31T23:59:59-01:00` and of `0001-01-01T00:00:00+01:00` | `TimeOutOfRangeError` for both, never `OverflowError` | Design Time and statistics (bounded, explicit errors) | `::test_conversion_overflow_is_an_input_error` |
| AC-7 | `to_madrid` of 00:00Z and 01:00Z on 25 October 2026, 12:00Z on 1 July 2026, and a naive datetime | `02:00+02:00`, `02:00+01:00`, `14:00+02:00` (offsets as `utcoffset()`); `ValueError` for the naive one | Brief 6a | `::test_renders_in_madrid_with_offset` |
| AC-8 | `TimeRange.resolve` of naive `2026-10-25T01:00:00` to `04:00:00`; of `02:00+02:00` to `02:00+01:00` on 25 October; of equal bounds; of end before start | 23:00Z to 03:00Z (four hours); 00:00Z to 01:00Z; `EmptyRangeError` twice; an ambiguous bound raises `AmbiguousLocalTimeError` | Brief 4a, DST example request; design API contract (half-open, end follows start) | `::test_time_range_resolves_half_open_bounds` |
| AC-9 | Every test above under server time zones `UTC` and `Pacific/Auckland` | Identical results | Brief 6d | the `server_tz` fixture over the whole module |

## Risks

- **The repeated hour:** `zoneinfo` silently picks `fold=0` for an ambiguous naive time, and an "obvious" `replace(tzinfo=MADRID)` returns the first 02:00 without complaint (AC-3).
- **The spring gap:** an "obvious" conversion maps a nonexistent 02:30 to a real instant an hour away, again silently (AC-5).
- **Server time zone:** `astimezone()` with no argument, `datetime.now()` or a naive `timestamp()` reads the server's zone (AC-9).
- **Overflow:** a far-past or far-future value crashes with an unhandled `OverflowError`, a 500 instead of a 422 (AC-6).
- **Recovery:** doesn't apply; pure functions with no state.

## Build order

- [x] 1. Errors and `to_utc` for aware values, overflow included (AC-1, AC-4, AC-6).
- [x] 2. Naive resolution with the fold round trip: ordinary, ambiguous, gap (AC-2, AC-3, AC-5).
- [x] 3. `to_madrid` (AC-7).
- [x] 4. `TimeRange` (AC-8), with every test under two server zones (AC-9).

Touches: `src/aemet_antarctic/core/local_time.py`, `tests/unit/test_local_time.py`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

None.

## Review

### PASS (fingerprint 4bfaba27b915 on base dbe2aea, 2026-12-14)

Gate: exit 0, seed 3394557977, 0 skipped (180 passed, 2 deselected). Tests failed without the code: yes (on base with two stubs, "returns input unchanged" and the obvious `replace(tzinfo=MADRID)`; every new test fails on its assertion in at least one).

For the owner: new pure `core/local_time.py`: `to_utc` (offset honoured, naive = Madrid, repeated hour refused with both offsets, spring gap refused, overflow as `TimeOutOfRangeError`), `to_madrid`, and `TimeRange.resolve`. Risky part: the fold round trip; it holds at second and microsecond edges.

Fit: yes. D34 differs from the design's "pinned time-zone data"; the runtime image (Debian 13) ships tzdata 2026f and resolves Europe/Madrid.

Design doc: the spec's edit: in "Time and statistics", replace "Use pinned runtime/time-zone data in the deployment and run tests under multiple server TZ settings." with "Use the runtime image's time-zone database (no extra package); the tests check Madrid's DST transitions, so missing or wrong zone data fails the gate. Run tests under multiple server TZ settings."

Findings: None Critical or Important. Minor: `TimeRange(start, end)` built directly skips the invariant its docstring states (naive or backwards bounds are accepted), local_time.py:84; the spec's Test column names one test per row, but AC-3, AC-5, AC-7 and AC-8 are split across extra tests with other names.

Set aside: an aware value carrying `ZoneInfo("Europe/Madrid")` in the gap resolves silently through `astimezone`; spec: aware values use their own offset. `to_madrid(datetime.max UTC)` overflows; the spec ruled that out.

Owner checks: None.
