# F11-scheduled-sync: Run the sync every hour, close two data gaps, and say how to run it in production

Status: done
Depends on: F06-sync-once, F10-readme
Build plan step: 4 (the schedule) and 6 (the README) of `docs/design.html`

## Outcome

For anyone who starts the service and expects current data: `docker compose up` loads the history, then keeps it fresh every hour. Two ways the sync could mislead a caller are closed, and the README says what a production deployment needs.

- **A wrong-month answer is stored as "no data".** `parse_download` drops every reading at or after the month's end. Given January readings for a November request it returns nothing, so November is recorded as checked and empty, and the API answers `200` with no data.
- **`data_not_ready` suggests a time the API refuses.** Coverage ends at the sync's start with its microseconds, so `windows` shows `10:33:43.537474`, while `start` and `end` take whole seconds only.

Not in scope: alerting itself, Kubernetes or cloud manifests, CI, a metrics endpoint, freshness fields in the answer, creating database users.

Design doc: in Storage, change "request cutoff for an open one" to "request cutoff, rounded down to a whole second, for an open one". The rest stands: it already says compose runs `sync once` at startup, then supercronic runs it hourly, and that a platform scheduler runs the same image in production.

## Decisions

- D30: in compose, `sync once` runs at start, then supercronic runs it at minute 0 of every hour; in production a platform scheduler runs the same command. The owner approved the pinned binary.
- D36 to D38: a run's rules and exit status; months are due after 55 minutes or 7 days; the AEMET key comes only from `.env`. D38's `sync` profile goes, as D38 planned.
- D42, D44: no README tests; at most 1,000 words outside code and tables; no performance figures.
- D46: a reading after the month's end is a contract error, as one before its start already is. The reading exactly at the end is still dropped, because AEMET's end bound is inclusive. This replaces F01's rule of dropping everything from the end on.
- D46: the sync records coverage in whole seconds, rounded down, so it never claims an instant it didn't check. Rows stored earlier keep their fraction until their month's next success. The run's start is rounded down before planning too, so a run starting in the first second of a month leaves that month to the next run, as one starting at its first instant already does.
- D46: compose's database password comes from `POSTGRES_PASSWORD` in `.env`, with today's value as the default, so a clean clone still starts. `DATABASE_URL` stays fixed in compose: compose prefers the shell's variables to `.env`, so one left over from another project would point the migrations at the wrong database.
- D46: PostgreSQL checks idle clients (`tcp_keepalives_idle` 60 s, `tcp_keepalives_interval` 10 s, `tcp_keepalives_count` 3, set on each session). If the sync's machine disappears without closing its connection, its lock is released in about 90 seconds instead of the usual two hours or more.

How it fits together:

- **supercronic v0.2.52**, one static binary. The Dockerfile's `deps` stage downloads it for the build's `TARGETARCH` and checks its SHA-256, so the gate's offline build, which replaces that stage with the image `prepare.sh` made, needs no network. From the release's published digests: `supercronic-linux-amd64` is `e618162b8c48b42027460defcfebf68349011c99c65e263a9965623a035be48f`, `supercronic-linux-arm64` is `24b5a952bd025cb4d49f900b9c68e3d7c525e155296b08457cb9bc6514be2a1d`. Any other architecture fails the build with a message. The final image copies the binary from `deps`.
- **The schedule** is a one-line `crontab` file copied into the image next to `alembic.ini`.
- **The `sync` service** runs `sync once`, then, whatever its result, replaces the shell with supercronic (`-json -passthrough-logs`: its own lines are JSON and the sync's lines stay as they are). `init: true`, so stopping the container is prompt. Its profile is removed. supercronic never starts a run while the previous one is going, and the lock covers runs started by hand.
- **Runs by hand:** `docker compose exec sync python -m aemet_antarctic.entrypoints.sync once [--from YYYY-MM]`.

## Acceptance criteria

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | A download for a month with a reading one slot after the month's end; another with only readings from a later month | `AemetContractError` naming the row and field, not its value. In a run, the month is in `failed`, the exit status is `1`, nothing is stored for it and its coverage doesn't change | Design, "Validate the entire window" and "clip the provider's inclusive end"; research: AEMET moves bounds inward, so a correct answer never passes the end | `tests/unit/aemet/`, `tests/sync/test_run.py` |
| AC-2 | A download whose last reading is exactly at the month's end (the recorded inclusive case) | That reading is dropped and the rest are kept, as today | Research: both of AEMET's ends are inclusive | the existing test |
| AC-3 | A run that starts at `12:00:30.537474Z`, then a request for the open month that ends after it | Coverage is recorded up to `12:00:30Z`; the first missing window starts at `13:00:30+01:00`; sending that text back as `end`, with its `+` encoded, answers `200` | The API's exact time form (D35) | `tests/sync/test_run.py`, the API round trip included |
| AC-11 | A run that starts at `2026-12-01T00:00:00.4Z` with every older month up to date except November | It ends `complete` with exit status `0`, checks November and records nothing for December | The schedule fires at minute 0, so one run a month starts at this boundary; without the rule the store refuses a cutoff equal to the month's start and the run aborts | `tests/sync/test_run.py` |
| AC-4 | `docker compose up` with no `AEMET_API_KEY` | `api`, `migrate`, `db` and `sync` are the services. The API serves. The first run stops with an error naming `aemet_api_key` and makes no request; the container stays up with supercronic waiting for the next hour | Design, "One command and one schedule" | `tests/compose/test_stack.py` (replaces `test_plain_up_never_starts_the_sync`, whose rule this reverses) |
| AC-5 | The image's `crontab` | supercronic's own `-test` accepts it, and it has one job: `sync once` at minute 0 of every hour. The process runs as the app user | D30 | `tests/compose/test_stack.py` |
| AC-6 | The Dockerfile's supercronic checksum is wrong, or the architecture is neither `amd64` nor `arm64` | The build fails and no binary is kept | Security: a pinned download | the reviewer tries it once, with the network |
| AC-7 | `POSTGRES_PASSWORD` set, then unset or empty | Set: `db` and every `DATABASE_URL` in the resolved compose config use it. Unset or empty: today's default. `.env.example` lists the name with no value, and a comment says letters and digits only, since it goes into a URL | D46 | `tests/compose/test_stack.py` |
| AC-8 | A session the engine opened, over TCP | PostgreSQL reports the three keepalive values above | Design, lock ownership | `tests/db/test_engine.py` |
| AC-9 | `README.md`, setup and daily use | `docker compose up --build -d` is the only start command; `docker compose logs -f sync` shows the first load ending. The `503` row, `--from`, the settings table (`POSTGRES_PASSWORD`, and that changing it doesn't change an existing database) and the note about where the sync's logs go are right for a scheduled sync. The hourly schedule is no longer in "Next" | Brief: a README that explains how to run it | the reviewer follows it from a clean clone; owner check: with the real key, the first load from an empty database ends `complete` with nothing in `failed`, which also proves AC-1 refuses no real month |
| AC-10 | `README.md`, a "Run in production" section and a project layout | **Production:** compose is for local use; run the same image three ways: `alembic upgrade head` before each release, the API, and `sync once` every hour from the platform's scheduler, one at a time. Which settings each gets, from a secret store (only the sync gets the AEMET key). A managed PostgreSQL with backups and an encrypted connection (`sslmode=verify-full` and `sslrootcert=<the provider's CA file>` in `DATABASE_URL`; libpq needs the certificate to verify). A database user that can only read for the API, and a separate privileged one for the migrations. `/health/live` for restarts, `/health/ready` for traffic. Logs are JSON on stdout, so a log collector needs no parser. Alert when no `sync run ended` line at `INFO` arrives for two hours; the sync's `LOG_LEVEL` must stay at `INFO` or `DEBUG` for that, and a long pause AEMET asks for fires it too. **Layout:** the folders of `src/`, one line each, as a code block | Brief: "Build it as you would build production code"; design, "Document for deployment" | the reviewer reads it against the code |

## Risks

- **Correctness:** an empty month recorded by mistake (AC-1); the inclusive end row refused by the new rule (AC-2); coverage claiming an unchecked instant (AC-3 rounds down); a run at a month's first second (AC-11).
- **Failure:** no key, AEMET down or a failed first run must not stop the schedule or the API (AC-4).
- **Security:** a downloaded binary (AC-6); the key in an image, a file or a command line: it stays in the `sync` container's environment only (the existing compose test).
- **Resource bounds and AEMET's quota:** overlapping runs (supercronic's default, and the lock). Tests never reach AEMET: every stack the gate starts has no key.
- **Recovery:** stopping the container in the middle of a run loses only the month being fetched, as before; a lock left by a vanished machine (AC-8).

## Build order

- [x] 1. Refuse readings after the month's end (AC-1, AC-2).
- [x] 2. Whole-second coverage and run start (AC-3, AC-11).
- [x] 3. Session keepalives (AC-8).
- [x] 4. The database password (AC-7).
- [x] 5. supercronic in the image and the scheduled `sync` service (AC-4, AC-5, AC-6).
- [x] 6. The README (AC-9, AC-10).

Touches: `adapters/aemet/payload.py`, `core/plan.py`, `entrypoints/sync.py`, `adapters/db/engine.py`, `Dockerfile`, `.dockerignore`, `compose.yaml`, `crontab` (new), `.env.example`, `README.md`, and the tests named above.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

None.

## Review

### PASS (fingerprint dede320ea9e5 on base 3d4ec4e, 2026-12-15)

Gate: exit 0, seed 353746276, 0 skipped. Tests failed without the code: yes.

For the owner: compose now syncs at start, then hourly; wrong-month answers fail instead of reading as "no data"; coverage is whole seconds. The README gains a production section. Riskiest: a real month with a reading past its end would now stay unavailable; only the real-key load can rule that out.

Fit: yes.

Design doc: in Storage, change "request cutoff for an open one" to "request cutoff, rounded down to a whole second, for an open one".

Findings: Minor only.
- `compose.yaml`, `init` comment: the prompt stop holds during the first run. During an hourly run supercronic waits for the job, so Docker kills it after its 10-second grace; equally safe, but the comment doesn't say so.

Set aside:
- A `POSTGRES_PASSWORD` left in the shell beats `.env`; server and clients still agree, but an existing database then refuses them.
- No restart policy: after a Docker restart, `docker compose up -d` is needed, as for the API before.

Owner checks: with the real key in `.env` and an empty database, `docker compose up --build -d`, then `docker compose logs -f sync`: expect `sync run ended` with `ended` `complete` and `failed` `[]`.

Done by the owner on 2026-12-15: `complete`, 25 months, 134,696 rows, `failed` empty; the first hourly run then started by itself and ended `complete`.

Second review (Fable, as Codex was at its usage limit): no Critical or Important findings.
