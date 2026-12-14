# F01-source-contract: AEMET client for one UTC month

Status: done
Depends on: F00-scaffold
Build plan step: 1 of `docs/design.html`

## Outcome

For the sync (built later) and everyone who reviews it. Today nothing talks to AEMET. After F01, one call fetches one UTC calendar month for the supported stations through AEMET's two-step API and returns either:

- validated observations plus what each station's month turned out to be (rows, or checked and empty); or
- a typed failure the sync can act on: bad key, rate limited (with the server's wait), source unavailable, or a broken contract.

It's tested only against recorded AEMET responses. An opt-in live check proves the contract still holds against the real service. Why it matters: every stored reading, and every "checked, empty" answer the API gives, rests on this client being right.

Not in scope:
- pacing, retries, the cooldown and the run deadline (step 4, the sync);
- storing anything (step 3);
- API key settings for the sync (the sync's own settings; F01's function takes the key as an argument);
- station-name aliases for the HTTP API.

Design doc: in "Storage", replace "Before treating an absent station as known-empty, establish that a successful response is exhaustive for the requested station list and not silently truncated. Recorded combined-station behavior supports this assumption but does not prove completeness. If that contract cannot be established, use station-specific requests for authoritative coverage; accept the extra calls." with "A requested station absent from a successful combined response is recorded as checked and empty. This rests on recorded behaviour, not a documented contract; it is listed under source assumptions and limits." In "Source assumptions and documented limits", replace "Whether a successful combined-station response is exhaustive; use station-specific requests if needed." with "A combined-station response is treated as exhaustive: an absent station is recorded as known-empty (recorded behaviour, not documented by AEMET)." In "Source protection", replace "A missing station, malformed body, transport failure or schema drift is not automatically an empty month." with "A malformed body, transport failure or schema drift is not an empty month; a requested station absent from a successful combined response is recorded as checked and empty (see Source assumptions)."

### What gets built

- **Core values (`core/observations.py`):** `StationId` (`StrEnum`: `JUAN_CARLOS_I = "89064"`, `GABRIEL_DE_CASTILLA = "89070"`); `Observation` (frozen, slotted: `station_id`, `observed_at` as an aware UTC `datetime`, `temperature`, `pressure`, `wind_speed` as `float | None`); `MonthWindow` (frozen: `start` and `end` as aware UTC instants, half-open, built from a year and month). Pure; no I/O.
- **Result (`adapters/aemet/`):** `fetch_month(client, api_key, window, stations, *, now) -> MonthFetch`, where `now` is the caller's aware UTC time (used only to turn an HTTP-date `Retry-After` into a wait). `MonthFetch` (frozen) holds `observations: tuple[Observation, ...]` sorted by station then time, `names: Mapping[StationId, str]` (AEMET's `nombre` per station that had rows), `empty: frozenset[StationId]` (requested stations with no rows) and `retry_after: timedelta | None` (the longest wait either response asked for, even on success, so the sync can obey it: the design says both stages obey server-directed cooldown). A `Retry-After` in the past counts as no wait.
- **Errors (`adapters/aemet/errors.py`):** one base `AemetError` and four subclasses:
  - `AemetAuthError`: the key is missing or rejected: HTTP 401 or 403, or `estado` 401 or 403. *My call: the design says authentication failures stop the run, and AEMET documents 403 alongside 401.*
  - `AemetRateLimitedError`: carries `retry_after: timedelta | None`.
  - `AemetUnavailableError`: timeouts, transport errors, HTTP or `estado` 5xx, and a download answering anything but 200 or 429 (a 429 on the download is `AemetRateLimitedError`).
  - `AemetContractError`: anything AEMET sent that breaks the recorded contract.

  Messages never contain the key or a signed URL.
- **Request:** `GET https://opendata.aemet.es/opendata/api/antartida/datos/fechaini/{start}/fechafin/{end}/estacion/{ids}`:
  - `start` and `end` are the window's bounds formatted `YYYY-MM-DDTHH:MM:SSUTC`; AEMET treats both ends as inclusive.
  - `ids` are the requested stations joined with commas, in `StationId` order.
  - The key goes in the `api_key` header of this request only.
- **Download:** the envelope's `datos` link is fetched without the key, and only if it is `https` on `opendata.aemet.es`, the one allowed host (the owner's probe on 2026-12-14 returned `200 opendata.aemet.es`). Any other host, a redirect to one, or a port other than 443 is a contract error and gets no request. The body is capped at 50 MiB, about ten times the largest month seen, and decoded as ISO-8859-15 whatever the headers say.
- **Validation:** pydantic models at the edge. A row's `identificacion` must be one of the requested stations. `fhora` must be UTC with `Z` and on the 10-minute grid. `temp`, `pres` and `vel` are numbers, or the string `"NaN"`, `null` or absent (all three become `None`); any other value, or a non-finite number, is a contract error. Rows at or after the window's end (the inclusive end row) are dropped; a row before the window's start is a contract error (AEMET snaps bounds inward, so it never sends one). Duplicates are judged on the mapped observation: two rows with the same station and time and the same three mapped values (so `"NaN"` and `null` match) are kept once; the same station and time with different values is a contract error. A station whose rows carry two different `nombre` values is a contract error. Other fields are ignored.
- **Deadline:** a `Final` of 120 s for the whole `fetch_month` call (envelope and download together), enforced with the async library's cancel-scope timeout; when it runs out the call raises `AemetUnavailableError` (Open questions, Q1).
- **Timeouts:** one shared `httpx.AsyncClient` per process, made by a `new_client()` factory function, with a 5 s connect timeout and a 30 s read timeout.
- **Fixtures:** sanitised copies of the recorded samples in `tests/fixtures/aemet/`: the combined 2025-10-26 DST day, 89064 and 89070 on 2026-01-10, the `estado 404` envelope, and a success envelope whose `datos` points at an allowed host and holds no real signature.
- **Live check:** `tests/live/test_aemet_live.py`, marked `live`. The gate deselects it (deselected, not skipped). It runs only with `uv run --locked pytest -m live`, which needs `AEMET_API_KEY` in the environment and fails, rather than skips, without it. For January 2026, both stations return rows with their names, and the download host is allowed. For June 2026, both stations are empty.

## Decisions

- D1: a scheduled sync copies AEMET into PostgreSQL; requests never call AEMET.
- D4: every row is kept, including rows where all three values are missing.
- D5: three layers; the AEMET client is an adapter, and the observation values live in the pure core.
- D23: HTTP is faked in tests with `httpx.MockTransport`; no respx.
- D26: one way to do each recurring thing; this is the first adapter, and later ones copy its shape.
- D33 (approved by the owner, 2026-12-14): combined requests (`89064,89070`) are the fetch unit. A requested station absent from a successful response is checked and empty. This rests on recorded behaviour, not a documented contract, and the README lists it as a limit.

## Acceptance criteria

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | January 2026 for both stations, envelope and download faked | The envelope URL has `fechaini/2026-01-01T00:00:00UTC/fechafin/2026-02-01T00:00:00UTC/estacion/89064,89070`, the key only in the envelope's `api_key` header, none on the download | Brief 2, 3; research 2.1, 2.3 | `tests/unit/aemet/test_fetch_month.py::test_requests_one_combined_month_and_sends_key_only_to_aemet` |
| AC-2 | The recorded 2025-10-26 combined download, served for October 2025 | Observations for both stations, sorted by station then time, each `observed_at` an aware UTC instant; `names` holds both `nombre`s; `"NaN"` values are `None`; `empty` is empty | Brief 5; research 2.5, 11 (unsorted rows) | `tests/unit/aemet/test_fetch_month.py::test_maps_recorded_month` |
| AC-3 | A download whose last row is at the window's end; one with a row before the start; one with a duplicate whose values match after mapping (`"NaN"` and `null`); one with a conflicting duplicate | The end row is dropped; the early row raises `AemetContractError`; the matching duplicate appears once; the conflicting one raises `AemetContractError` | Research 2.3 (inclusive ends); design Source (clip, deduplicate) | `tests/unit/aemet/test_payload.py` |
| AC-4 | A successful download holding only 89064's rows when both were requested; the `estado 404` envelope | 89070 is in `empty`, 89064 has its rows; for the 404 both stations are in `empty` and no download is made | D33; research 2.2 | `tests/unit/aemet/test_fetch_month.py::test_absent_station_is_empty`, `::test_no_data_envelope_is_empty` |
| AC-5 | A row with `temp: Infinity`, `temp: "abc"`, `fhora` off the 10-minute grid, `fhora` without `Z`, an unrequested `identificacion`, or two `nombre`s for one station | Each raises `AemetContractError` naming the field, not the value of the key or the link | Design Source (finite values, grid, identities) | `tests/unit/aemet/test_payload.py` |
| AC-6 | HTTP 401; `estado 403`; HTTP 429 with `Retry-After: 120`; `estado 429` with an HTTP-date `Retry-After`; a download answering 429; HTTP 503; `estado 500`; a timeout; a download answering 403; a successful month whose envelope carries `Retry-After: 60` | `AemetAuthError` twice; `AemetRateLimitedError` with 120 s, then with the date's distance from `now`, then for the download; `AemetUnavailableError` for the next four; the success returns its rows with `retry_after` of 60 s | Research 2.2; design Source protection; RFC 9110 §10.2.3 | `tests/unit/aemet/test_fetch_month.py::test_maps_failures`, `::test_success_reports_the_longest_wait_asked_for` |
| AC-7 | An envelope that isn't JSON; `estado 400`; an envelope with no `datos`; a `datos` link on `http`; a `datos` link on a host not allowed; a download over 50 MiB; a download body that isn't a JSON list | `AemetContractError` for each; no request goes to a disallowed host; no key and no signed URL appears in any message or log line | Design Source (download hosts, payload validation); AGENTS Conventions (bounded work, key only to AEMET) | `tests/unit/aemet/test_fetch_month.py::test_rejects_broken_contract` |
| AC-8 | A download in ISO-8859-15 with `Antártico` in a field, served with a `charset=utf-8` header | The text is decoded as ISO-8859-15 | Research 2.4 | `tests/unit/aemet/test_fetch_month.py::test_decodes_iso_8859_15_whatever_the_header_says` |
| AC-9 | `MonthWindow` for 2026-03, 2026-10 and 2024-02 | Starts and ends are UTC month boundaries (2026-03-01T00:00Z to 2026-04-01T00:00Z, and so on), whatever the server's time zone | Design Source (UTC calendar months); brief 6d | `tests/unit/test_observations.py` (run under two `server_tz` zones) |
| AC-10 | `uv run --locked pytest -m live` with a key, and the gate | The live run passes for both stations; the gate deselects it and still reports 0 skipped | Design Build plan step 1 (opt-in live smoke); `AGENTS.md` Tests | owner check for the live run; reviewer's gate run |

## Risks

- **AEMET's shape drifts:** a changed field, a new missing-value marker or a non-finite number gets stored as a real reading (AC-5, AC-7).
- **The key leaks:** the key reaches the download host, a log line or an error message, or a signed URL ends up in a log (AC-1, AC-7).
- **A broken answer looks like "no data":** a station is dropped by AEMET and recorded as empty. This is accepted (D33) and listed in the README (AC-4).
- **Rows out of place:** the inclusive end row lands in the next month twice, or duplicate rows double a mean (AC-3).
- **Unbounded work:** a hung connection or a huge download (AC-6, AC-7).
- **Recovery:** doesn't apply here. F01 keeps no state; the sync owns retries.

## Build order

- [x] 1. Core values: `StationId`, `Observation`, `MonthWindow` (AC-9).
- [x] 2. Payload models and parsing: decoding, mapping, clipping, duplicates, validation (AC-2, AC-3, AC-5, AC-8).
- [x] 3. Errors and `fetch_month`: request, envelope, download host check, size cap, timeouts, failure mapping, absent stations (AC-1, AC-4, AC-6, AC-7).
- [x] 4. Live check and its pytest marker (AC-10).
- [x] 5. README: the limits line for D33, and how to run the live check.

Touches: `src/aemet_antarctic/core/observations.py`, `src/aemet_antarctic/adapters/aemet/`, `tests/unit/`, `tests/fixtures/aemet/`, `tests/live/`, `pyproject.toml` (the `live` marker, `httpx` as a runtime dependency), `README.md`, and `AGENTS.md` (the Constants convention, added by the owner with this spec; it ships as its own commit).

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

- Q1 (answered by the owner, 2026-12-14): F01 owns an overall deadline of 120 s per `fetch_month` call, covering the envelope and the download together; when it runs out, `fetch_month` raises `AemetUnavailableError` (carrying any wait already read). 120 s is about 100 times a full month's measured download (0.7 to 1.2 s for 4.7 MB) and sits well inside the sync's 50-minute run deadline.

Answered: the `datos` host is `opendata.aemet.es` (owner's live probe, 2026-12-14).

## Review

### PASS (fingerprint 8d73db84e874 on base 368481b, 2026-12-14)

Gate: exit 0, seed 594603416, 0 skipped (124 passed, 2 deselected). Tests failed without the code: yes (36 behaviours removed one at a time in a HEAD worktree, plus the live deselection and the conftest network exception; each failed on the wrong behaviour).

For the owner: an AEMET client that fetches one UTC month for both stations. It returns validated rows, names, empty stations and AEMET's wait, or a typed error carrying that wait, within a 120 s deadline (Q1).
Risky part: deciding which answers become rows, "empty" or which error.

Fit: yes. AC-2's expected values match the recorded fixture.

Design doc: the three edits the spec's Design doc line names, plus one more: in the Source facts table, the row "Download hosts, exhaustive combined responses, removal semantics" says "Do not infer completeness", which D33 overrides; replace "Do not infer completeness or delete old rows from an ambiguous response." with "Treat a successful combined response as exhaustive (D33); do not delete old rows from an ambiguous response."

Findings:
- Minor: `test_success_reports_the_longest_wait_asked_for` alone passes if `_longest` returns the first wait (the envelope's 60 s is also the longest). `test_slow_download_runs_into_the_deadline` catches it.
- Minor: AC-6's success case lives in that test, not in `test_maps_failures`, which the Test column names.
- Minor: `_get` (client.py:111) takes seven positional parameters.

Set aside:
- An empty `stations` argument isn't rejected; the sync always passes both.
- A download redirect to `opendata.aemet.es` itself is a contract error, not unavailable.
- A very large `Retry-After` passes through as it is; capping a pause belongs to the sync (step 4).
- An envelope with HTTP 404 is a contract error even if its body says `estado 404` (research: errors come as HTTP 200).

Owner checks: `AEMET_API_KEY=<key> uv run --locked pytest -m live` should report 2 passed. Without the key it reports 2 failed (checked).
