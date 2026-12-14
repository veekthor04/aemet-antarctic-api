# AEMET Antarctic API

A Python web API for historical weather observations from AEMET's two Spanish Antarctic stations, Juan Carlos I and Gabriel de Castilla. A scheduled sync copies the observations into PostgreSQL, and the API serves raw measurements and Europe/Madrid hourly, daily and monthly aggregates from that store, so repeated requests add no traffic to AEMET.

## Run it

Needs Docker. From a clean clone, with no setup:

```sh
docker compose up --build
curl http://127.0.0.1:8000/health/live    # {"status":"ok"}
```

The API is published on `127.0.0.1` only. `compose.yaml` is for local development only: its PostgreSQL credentials are fixed and the database is not published to the host. Optional variables are listed in `.env.example` (copy it to `.env` to change them): `LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING` or `ERROR`, any case) and `API_PUBLISHED_PORT` (default 8000).

## Develop

Install the tools (macOS with Homebrew; Docker Desktop or another Docker engine separately):

```sh
brew install uv prek gitleaks    # pyproject.toml pins uv 0.12.3 (required-version)
./scripts/prepare.sh    # dependencies, git hooks, the gate's images; needs the network
```

| Command | What it does |
| --- | --- |
| `./scripts/check.sh` | Fast check, no Docker: formats, fixes lint, types, unit and API tests (`--no-fix` only reports) |
| `./scripts/gate.sh` | The gate, offline: format, lint, mypy strict, every test (the compose stack included) with coverage |
| `uv run --locked --offline pytest <test ids>` | Chosen tests |
| `AEMET_API_KEY=... uv run --locked pytest -m live` | Opt-in live check against the real AEMET service (needs the network and a key; fails without one). The gate deselects it |
| `./scripts/fingerprint.sh` | Stages everything and prints a 12-character fingerprint of the change, `specs/` left out |

Git hooks run the secret scan and `check.sh --no-fix` on every commit, and the gate and `uv audit` on every push.

## Source limits

- AEMET's response for several stations at once is treated as complete: a requested station missing from a successful answer is recorded as checked and empty. This rests on recorded behaviour, not on anything AEMET documents.

## Improvements not done

- CI: git hooks guard commits and pushes instead.
- hadolint for the `Dockerfile`.
- Base images pinned by digest rather than by tag.
