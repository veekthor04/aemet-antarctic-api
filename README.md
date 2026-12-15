# AEMET Antarctic API

## What it is

A web API for historical weather from AEMET's two Spanish Antarctic stations, Juan Carlos I and Gabriel de Castilla: ten-minute readings, or hourly, daily and monthly means in Madrid time.

```text
AEMET → sync → PostgreSQL → API → callers
```

A sync copies AEMET's data into PostgreSQL at start, then every hour; requests never reach AEMET.

**Design document:** [`docs/design.html`](docs/design.html) explains the design in full, including parts not built yet, such as freshness fields. GitHub shows only its source, so open it in a browser from your clone.

## Run it

You need Docker and an [AEMET OpenData key](https://opendata.aemet.es/centrodedescargas/inicio). It's free; register with a personal e-mail address, as AEMET has blocked corporate ones.

```sh
cp .env.example .env            # then set AEMET_API_KEY in .env
docker compose up --build -d    # PostgreSQL, the migrations, the API and the sync
docker compose logs -f sync     # the first load, 2025-01 to now: at least 4 minutes
```

The load is done at the line `sync run ended`; press Ctrl+C to leave the log. Now ask for the hourly temperature on 26 October 2025, when Madrid's clocks went back:

```sh
curl 'http://127.0.0.1:8000/v1/measurements?station=89064&start=2025-10-26T00:00:00&end=2025-10-27T00:00:00&aggregation=hourly&fields=temperature'
```

The answer, one row per line, some left out (`...`). 02:00 appears twice, once per offset:

```text
{"aggregation":"hourly","start":"2025-10-26T00:00:00+02:00","end":"2025-10-27T00:00:00+01:00","fields":["temperature"],
 "results":[{"station_id":"89064","station":"JCI Estacion meteorologica","data":[
  {"datetime":"2025-10-26T00:00:00+02:00","temperature":-2.066666666666667,"expected":6,"samples":{"temperature":6}},
  {"datetime":"2025-10-26T01:00:00+02:00","temperature":-2.25,"expected":6,"samples":{"temperature":6}},
  {"datetime":"2025-10-26T02:00:00+02:00","temperature":-2.25,"expected":6,"samples":{"temperature":6}},
  {"datetime":"2025-10-26T02:00:00+01:00","temperature":-2.3166666666666664,"expected":6,"samples":{"temperature":6}},
  {"datetime":"2025-10-26T03:00:00+01:00","temperature":-2.4499999999999997,"expected":6,"samples":{"temperature":6}},
  ...
  {"datetime":"2025-10-26T23:00:00+01:00","temperature":-0.6166666666666666,"expected":6,"samples":{"temperature":6}}]}]}
```

## Query it

`GET /v1/measurements` takes:

| Parameter | Value |
| --- | --- |
| `station` | Required. `89064` or `Juan Carlos I`, `89070` or `Gabriel de Castilla`; repeat it or separate with commas |
| `start`, `end` | Required. `YYYY-MM-DDTHH:MM:SS`, then `Z`, an offset such as `+02:00`, or nothing |
| `aggregation` | `none` (the default), `hourly`, `daily` or `monthly` |
| `fields` | Any of `temperature` (°C), `pressure` (hPa) and `wind_speed` (m/s); repeat it or separate with commas. All three by default |

```sh
# none: ten-minute readings across the clock change, with explicit offsets
curl 'http://127.0.0.1:8000/v1/measurements?station=89064&start=2025-10-26T01:50:00%2B02:00&end=2025-10-26T02:20:00%2B01:00'
# daily: both stations, two fields
curl 'http://127.0.0.1:8000/v1/measurements?station=89064,89070&start=2025-10-01T00:00:00&end=2025-11-01T00:00:00&aggregation=daily&fields=temperature,wind_speed'
# monthly: a year, with the station's name
curl 'http://127.0.0.1:8000/v1/measurements?station=Juan%20Carlos%20I&start=2025-01-01T00:00:00&end=2026-01-01T00:00:00&aggregation=monthly'
```

The full contract is at [`/docs`](http://127.0.0.1:8000/docs). Easy to get wrong:

- A time with no offset is Madrid time. In a URL, write the `+` of an offset as `%2B`.
- The range includes `start` and excludes `end`. It can cover 31 days raw, 366 days hourly, or 3,653 days daily or monthly, plus one hour so that a month with the autumn clock change fits.
- A bucket cut by the range averages only the readings inside the range. Means aren't rounded.
- A local time that happens twice, or never, is refused, not guessed.
- `expected` is how many readings the bucket should hold inside the range, and `samples` is how many had a value.

## Why it's built this way

| Decision | Why | What it costs |
| --- | --- | --- |
| Copy AEMET's data into a store, and never call AEMET for a request | AEMET is slow, rate-limited and sometimes down; callers shouldn't notice | Data is as fresh as the last sync |
| Record what was checked, in the same transaction as the readings | "AEMET has no data" and "we haven't looked" are different answers: `200` with nulls (or no raw rows), or `503 data_not_ready` | A caller must handle that `503` |
| One database, with no Redis or queue | One thing to run and back up; locks, cooldown and readings stay consistent | Repeated heavy queries are recomputed, apart from 5 minutes of HTTP caching |
| Store every time in UTC, and use Madrid time only to read input, group and display | 23- and 25-hour days come out right on any server | Bucketing is our own code, so it is tested heavily |
| Refuse an ambiguous local time | A wrong hour costs a trader more than a clear error | The caller has to send an offset |
| Means in plain Python, one month at a time | Memory stays bounded, the code is easy to read, and pandas isn't needed | Slower than SQL for long ranges; SQL is the next step if measurement says so |

## Run it day to day

The sync runs at minute 0 of every hour (`crontab`). Each run picks up where the last one stopped and rechecks months that are due. An extra run by hand is safe: only one runs at a time. To recheck everything from one UTC month on:

```sh
docker compose exec sync python -m aemet_antarctic.entrypoints.sync once --from 2025-10
```

A Madrid month starts an hour or two before the UTC one, so start one month earlier to cover it. `--from` can't go before `HISTORY_START`. Exit status 1 means someone should look.

- `/health/live`: the process is up.
- `/health/ready`: the database answers and its schema is current. It doesn't check that data is loaded.

### Logs and troubleshooting

Once their settings are valid, the API and the sync write one JSON object per line to stdout. The API's line for a request:

```json
{"request_id": "7807cf7163af4bcd95123dc9aafbdf2e", "method": "GET", "path": "/v1/measurements", "query": "station=89064&start=2025-10-26T00:00:00&end=2025-10-27T00:00:00&aggregation=hourly&fields=temperature", "status": 200, "duration_ms": 4.627, "time": "2026-12-15T08:54:46.743308+00:00", "level": "INFO", "logger": "aemet_antarctic.entrypoints.api.middleware", "message": "request"}
```

Every response carries its ID in `X-Request-ID` (`curl -i` shows it). To find that request:

```sh
docker compose logs --no-log-prefix api | grep <id>
```

Every line the sync itself writes has the run's `run_id`, and the last one sums up the run; if another sync is running or AEMET's pause is active, a single line says there is nothing to do. `docker compose logs sync` keeps the lines of the scheduled runs, among the scheduler's own; a run by hand writes only to your terminal. `LOG_LEVEL=DEBUG` shows more; `WARNING` and `ERROR` hide the request lines, which are `INFO`.

| What you see | What it means | What to do |
| --- | --- | --- |
| `422 invalid_input` | A parameter is wrong, or a local time happens twice or never | Read `detail`; it names the parameter |
| `422 unsupported_range` | The range starts before `HISTORY_START`, ends in the future or is too long | Stay inside `supported`, or ask for less at a time |
| `503 data_not_ready` | The sync hasn't checked part of the range; `windows` lists it | Wait for the first load or the next hourly run, or end the range where the first window starts. Right after the first load, newly passed hours can take up to two hours to become available, because a run skips a recent month checked less than 55 minutes ago |
| `503 storage_unavailable` | The database is down or too slow; on `/health/ready`, it may also be unmigrated (a data request then gets a `500`) | Retry after a few seconds; if it lasts, `docker compose up --build -d` |
| `500 internal_error` | A bug | Find its traceback with the `request_id` |
| `404 not_found`, `405 method_not_allowed` | Wrong path, or wrong method | Check `/docs` |
| The sync stops with an error naming `aemet_api_key` | No key is set | Set `AEMET_API_KEY` in `.env`, then `docker compose up --build -d` |
| The sync ends `auth_failed` | AEMET refused the key | Check the key, or request a new one; then `docker compose up --build -d` |
| The sync ends `paused` | AEMET asked for a long wait; syncs do nothing until it is over | Nothing: the first hourly run after the pause goes on |
| The sync ends `outage` | AEMET is down or kept failing | Nothing: the next hourly run tries again |
| `sync run ended` lists months in `failed` | AEMET's answer for them broke its contract, so nothing was stored for them | Read the warning above it; a later run tries them again |
| `port is already allocated` or `address already in use` | Something else uses port 8000 | Set `API_PUBLISHED_PORT` in `.env` |

## Settings

Set them in `.env`, then run `docker compose up --build -d`.

| Name | Default | Meaning |
| --- | --- | --- |
| `AEMET_API_KEY` | none | Your key. Only the sync needs it; the API never gets it |
| `POSTGRES_PASSWORD` | `local-development-only` | The local database's password, letters and digits only. Set it before the first start: changing it doesn't change an existing database, and the services then can't connect |
| `HISTORY_START` | `2025-01` | First month served and synced, as `YYYY-MM`; `1988-06` at the earliest |
| `RAW_LIMIT_DAYS` | `31` | Longest raw range; can only be lowered |
| `HOURLY_LIMIT_DAYS` | `366` | Longest hourly range; can only be lowered |
| `DAILY_LIMIT_DAYS` | `3653` | Longest daily or monthly range; can only be lowered |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `API_PUBLISHED_PORT` | `8000` | The API's port on `127.0.0.1` |

After `HISTORY_START` moves back, the sync takes 10 seconds or more per added month. A run starts no new month after 50 minutes; the next one continues.

## Run in production

Compose is for local use. In production, one image does three jobs, each in its own container with its own command. That keeps all three on the same version:

| Run | When | Settings |
| --- | --- | --- |
| `alembic upgrade head` | Once before each release | `DATABASE_URL` |
| The image's default command, the API on port 8000 | Always, one or more copies | `DATABASE_URL`, `HISTORY_START`, `LOG_LEVEL` and the three limits |
| `python -m aemet_antarctic.entrypoints.sync once` | Every hour from the platform's scheduler (an Azure Container Apps job or a Kubernetes CronJob, for example), one at a time | `DATABASE_URL`, `AEMET_API_KEY`, `LOG_LEVEL` and the API's `HISTORY_START` |

- **Secrets:** `DATABASE_URL` and the key come from a secret store.
- **History:** without `HISTORY_START`, the image starts at `2005-01`, not compose's `2025-01`.
- **Database:** a managed PostgreSQL with backups and an encrypted connection: end `DATABASE_URL` with `?sslmode=verify-full&sslrootcert=<the provider's CA file>`.
- **Database users:** read-only for the API, read and write for the sync, and a privileged one for the migrations.
- **Probes:** `/health/live` decides restarts, `/health/ready` decides traffic.
- **Alert:** when no `sync run ended` line at `INFO` arrives for two hours. Keep the sync's `LOG_LEVEL` at `INFO` or `DEBUG`. A long pause AEMET asks for fires the alert too.

## Develop

```sh
brew install uv prek gitleaks    # pyproject.toml pins uv 0.12.3
./scripts/prepare.sh             # dependencies, git hooks and images; needs the network
```

| Command | What it does |
| --- | --- |
| `./scripts/check.sh` | Fast check, no Docker: format, lint, types and unit tests; the API tests that need PostgreSQL run only in the gate (`--no-fix` only reports) |
| `./scripts/gate.sh` | Everything, offline: format, lint, types and every test, with coverage |
| `uv run --locked --offline pytest <test ids>` | Chosen tests |
| `AEMET_API_KEY=... uv run --locked pytest -m live` | Opt-in check against the real AEMET; the gate leaves it out |
| `./scripts/fingerprint.sh` | Stages everything and prints a fingerprint of the change, `specs/` left out |

The code, with imports pointing inwards only (`entrypoints` → `adapters` → `core`):

```text
src/aemet_antarctic/
  core/             time, coverage, planning and aggregation rules: no I/O
  adapters/aemet/   the AEMET client and the checks on its answers
  adapters/db/      PostgreSQL: tables, queries, the sync's lock and migrations
  entrypoints/      the sync command
  entrypoints/api/  the HTTP API: routes, errors and health checks
```

## Limits and what's next

About the data:

- On 14 December 2026, AEMET's newest readings were from 13 March 2026. The brief's two 2026 clock-change days are proven with made-up readings in tests.
- AEMET usually labels a value at the end of its ten minutes. Buckets use the time as given.
- `station` is AEMET's own name for the station.
- AEMET's metadata and data name fields differently; the code follows the data.
- Readings with every value missing are served as nulls.
- A station missing from a combined answer is taken as having no data. AEMET doesn't document this.

Left to a deployment: TLS, and a gateway in front of the API for authentication and a request limit per caller. The API has neither, so keep it on an internal network until then. Once callers sign in, change the `public` cache header to `private`, so a shared cache can't hand one caller's answer to someone without access.

Next, in order, and what would trigger each:

1. **Freshness fields in the answer:** when callers need to know how old the data is.
2. **A measurement at the largest ranges:** before heavy use.
3. **CI, and images pinned by digest:** when a second person commits. With one author, the git hooks already run the full gate before every push, so CI would repeat the same checks. Hooks only protect clones that install them, so a team needs CI; it would run the same `./scripts/gate.sh`.
4. **Wind measures, such as the mean of wind speed cubed:** when the wind-farm study starts. Power grows with the cube of wind speed, so a plain mean understates it.
5. **Metrics:** when someone is on call for the service.
6. **The front end:** when people who don't call APIs need the data.
