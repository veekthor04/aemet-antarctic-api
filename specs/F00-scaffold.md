# F00-scaffold: Project skeleton and quality gate

Status: done
Depends on: -
Build plan step: -

## Outcome

For the owner and every later feature's builder and reviewer. Today no command in `AGENTS.md` exists, so no feature can be built or reviewed. After F00:

- A clean clone installs with one command (`./scripts/prepare.sh`).
- `./scripts/check.sh` gives feedback in seconds without Docker.
- `./scripts/gate.sh` decides deterministically, with no network, whether a change can go to review, and enforces every item of "What the gate enforces" in `AGENTS.md`.
- `./scripts/fingerprint.sh` names the state of an uncommitted change.
- Git hooks guard the owner's commits and pushes.
- The service is an empty FastAPI app that starts in compose and answers `GET /health/live`.

Why it matters: every later feature is built and judged with these commands.

Not in scope: request ids, JSON logs and problem responses; `/health/ready`; the database schema, pool and migrations; time logic; AEMET code and the sync's settings (including `AEMET_API_KEY`); `ui/`; CI.

Design doc: no change.

### What gets built

- **Layout:** `src/aemet_antarctic/` with `core/`, `adapters/aemet/`, `adapters/db/`, `entrypoints/api/`, and `settings.py` at the package root, as in the Code design section of `docs/design.html`. `tests/` sits outside the package and is split so `check.sh` can run the fast tests alone; the compose stack test lives in `tests/compose/` and is part of the gate (it is not the live AEMET check).
- **Project:** `pyproject.toml` requiring Python 3.14, with uv's version pinned; `.python-version`; `uv.lock` committed. Each dependency arrives with its first use: runtime fastapi, uvicorn, pydantic-settings; development pytest, pytest-randomly, hypothesis, coverage, ruff, mypy, httpx (for in-process API tests). Tools outside uv: Docker, prek, gitleaks.
- **API settings:** one pydantic-settings object, read once in the API's `main` and passed to `create_app(settings)`. It holds `LOG_LEVEL` (DEBUG, INFO, WARNING or ERROR, in any case), and nothing secret. The API never reads `AEMET_API_KEY`; only the sync will.
- **App:** `create_app(settings)` with a health router serving `GET /health/live` → `{"status": "ok"}`, the pattern later routers copy. `python -m aemet_antarctic.entrypoints.api` serves on port 8000.
- **Docker:** a multi-stage `Dockerfile` (slim runtime, non-root user, no tests or development tools), `.dockerignore`, and `compose.yaml` with the api and PostgreSQL, the api published on `127.0.0.1` only, with the host port from `API_PUBLISHED_PORT` (default 8000). PostgreSQL is not published to the host and uses fixed local-development credentials written in `compose.yaml` (no `.env` needed; the README says the file is for local development only). *My call: a stack that starts from a clean clone with no setup; nothing outside the compose network can reach the database.*
- **Quality configuration:** exactly the list in `AGENTS.md`, "What the gate enforces". Branch coverage; `core/` is reported as not applicable while it has no code. The core's import ban is enforced by Ruff (`TID251`).
- **Test harness:** a network guard (no connection or name lookup beyond localhost); a check that fails the run on any skip; a `server_tz` fixture that sets `TZ` and calls `time.tzset()`, restoring both afterwards; a Hypothesis profile with no deadline that prints failing examples; pytest-randomly's seed printed.
- **Scripts:** `prepare.sh`, `check.sh`, `gate.sh` and `fingerprint.sh`, each doing what `AGENTS.md` Commands says.
  - `prepare.sh` checks uv, Docker, prek and gitleaks are installed, naming any that's missing; then syncs, installs the hooks, and pulls and builds every image the gate uses.
  - `check.sh` rewrites formatting and lint fixes, unless given `--no-fix`.
- **Hooks (prek, `language: system`):**
  - On commit: gitleaks on the staged files, then `check.sh --no-fix`.
  - On push: `gate.sh`, then `uv audit`.
- **Docs:**
  - `README.md` gains Run it, Develop (including the tool install line) and Improvements not done (CI, hadolint, images pinned by digest).
  - `.env.example` lists `LOG_LEVEL` and `API_PUBLISHED_PORT`.
  - `.gitignore` covers what the tools create.

## Decisions

- D5: three layers, core → adapters → entrypoints; imports point inwards and the core imports no framework, driver or outer layer.
- D19: `src/aemet_antarctic/` src layout.
- D20: one package; `settings.py` at the package root; `tests/` outside the package; `ui/` reserved.
- D21: no CI; gitleaks in the pre-commit hook; CI and hadolint listed in the README as improvements.
- D22: the gate is format check, lint, mypy strict, every test with coverage (core 100%, overall 90%, branches); no network calls; fails rather than skips without Docker.
- D23: pytest, pytest-randomly, hypothesis, coverage, ruff, mypy (strict); httpx for in-process API tests.
- D26: one way to do each recurring thing; F00's `create_app`, health router and settings are the first examples.
- D32 (approved by the owner with `AGENTS.md`'s "What the gate enforces", 2026-12-14): `uv audit` runs in the pre-push hook after the gate. A known vulnerability blocks the push until it's upgraded or the owner accepts it in writing. It stays out of the gate, which must give the same result offline. This replaces D21's line that pip-audit is only a README improvement.

## Acceptance criteria

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | The compose stack built and started with no `.env` and none of the developer's variables, on a host port Docker picks | `/health/live` returns 200 and `{"status": "ok"}` within 30 s; the image has no `tests/` and runs as a non-root user; the stack is removed afterwards. The same response comes from an in-process test | Brief 1, 11; design Operations (liveness) | `tests/compose/test_stack.py::test_stack_serves_liveness`, `tests/api/test_health.py::test_live_returns_ok` |
| AC-2 | API settings read with every variable cleared, then with `LOG_LEVEL=info`, `LOG_LEVEL=LOUD` and `AEMET_API_KEY=secret-value` | `info` is accepted as `INFO`; `LOUD` is rejected naming `log_level`; the settings have no key field, and `secret-value` appears in no repr or log line | Brief 3; design "Only the sync process reads AEMET_API_KEY" | `tests/unit/test_settings.py` |
| AC-3 | `ruff check` on a file in `core/` importing fastapi, starlette, httpx, psycopg, sqlalchemy, `aemet_antarctic.adapters` and `aemet_antarctic.entrypoints`, and on a file in `entrypoints/` importing fastapi | each banned import fails with `TID251`; the entrypoint file passes | Design Code design (dependencies point inward) | `tests/unit/test_layer_rules.py` |
| AC-4 | Child pytest runs with the repository's configuration: a connection to an outside address, a lookup of an outside name, a skip mark, a module skipped at collection, a `DeprecationWarning`; and a connection to localhost | each failing case exits non-zero and names its cause; the localhost run passes | `AGENTS.md` Tests and "What the gate enforces"; design (no live dependency in the gate) | `tests/unit/test_test_guards.py` |
| AC-5 | `server_tz("Pacific/Chatham")` in a test | `time.localtime()` has Chatham's offset in that test; `TZ` and the local zone are back to their earlier values in the next test | Brief 6d (server time zone independence) | `tests/unit/test_server_tz_fixture.py` |
| AC-6 | A throwaway copy of the repository with the hooks installed: a commit that passes; a commit adding a failing unit test; a commit adding a fake secret; a push whose `uv audit` reports a vulnerability (in the copy, the gate and the audit are stubs so the push can't recurse into this test); and the hook configuration itself | the first is accepted; the second is rejected naming the test; the third is rejected by gitleaks; the push is rejected naming the audit; the configuration's push stage runs `./scripts/gate.sh` and then `uv audit`, in that order | D21; D32 | `tests/integration/test_hooks.py` |
| AC-7 | Ruff and mypy run on throwaway files: a naive `datetime.now()`, an `Optional[int]` annotation, an untyped function | each is rejected (`DTZ`, `UP`, mypy strict) | `AGENTS.md` "What the gate enforces" | `tests/unit/test_gate_rules.py` |
| AC-8 | The gate run twice on the same change; then with Docker unreachable (`DOCKER_HOST=unix:///nonexistent`); with a gate image removed; with the network off after `prepare.sh` | the two runs exit 0 with the same collected test ids under different seeds, 0 skipped, coverage reported; the next two exit non-zero naming the missing piece and `prepare.sh`; the network-off run exits 0 | D22 | reviewer's runs for the first three; owner check for the network-off run |
| AC-9 | `./scripts/fingerprint.sh` on a change; again after editing only a file in `specs/`; again after editing a file in `src/`; `./scripts/check.sh` with Docker unreachable | the fingerprint is 12 characters, unchanged by the `specs/` edit, changed by the `src/` edit; `check.sh` exits 0 | `AGENTS.md` Commands | `tests/integration/test_scripts.py`; reviewer's run for `check.sh` |
| AC-10 | A fresh copy of the change (tracked and untracked files, nothing ignored) | `uv sync --locked` exits 0 and leaves `uv.lock` unchanged; `git check-ignore` matches `.env`, `.venv/` and every tool cache; the README's Run it and Develop steps work as written | Brief 11 and Delivery (no keys, caches or virtual environments in the repository) | reviewer's run |

## Risks

- **The hooks miss what they're meant to catch:** a hook lets a secret, a failing test or a vulnerable dependency through, or is removed without any test noticing (AC-6).
- **The gate stops being offline:** Docker's build reaching a registry breaks the no-network rule (AC-8).
- **Skipped instead of failed:** a missing Docker daemon or image makes the gate skip tests instead of failing (AC-4, AC-8).
- **A time zone leaks:** a test changes the process time zone and leaks it into later tests (AC-5).
- **The key reaches the API:** the API process reads, logs or `repr`s the AEMET key (AC-2).
- **Data loss:** doesn't apply. F00 stores no data.

## Build order

- [x] 1. Project and test runner: `pyproject.toml`, `.python-version`, `uv.lock`, empty packages, the quality configuration, the Hypothesis profile (AC-7).
- [x] 2. Test harness: network guard, skip check, `server_tz` (AC-4, AC-5).
- [x] 3. Settings and the app: `settings.py`, `create_app(settings)`, `/health/live`, the API entrypoint (AC-2).
- [x] 4. Layer rules (AC-3).
- [x] 5. Docker: `Dockerfile`, `.dockerignore`, `compose.yaml` (AC-1).
- [x] 6. Scripts: `prepare.sh`, `check.sh`, `gate.sh`, `fingerprint.sh` (AC-8, AC-9).
- [x] 7. Hooks: `.pre-commit-config.yaml` with the commit and push stages (AC-6).
- [x] 8. Docs: `README.md`, `.env.example`, `.gitignore` (AC-10).

Touches: `pyproject.toml`, `uv.lock`, `.python-version`, `src/`, `tests/`, `scripts/`, `Dockerfile`, `.dockerignore`, `compose.yaml`, `.pre-commit-config.yaml`, `README.md`, `.gitignore`, `.env.example`.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

- Blocked after the third FAIL (2026-12-14): the gate can exit 0 with an xfailed test counted as failed, and a test uses `Any`. Answered by the owner (2026-12-14): send both to the builder; the FAIL count starts again.

## Review

### PASS (fingerprint ece03c8ad177 on base 975d668, 2026-12-14)

Gate: exit 0, seed 185241425, 0 skipped; second run seed 2559061044, same 47 tests, 100% coverage. Tests failed without the code: yes (26 mutations in a worktree copy, each failed on its assertion).

For the owner: project skeleton, liveness API, Docker stack, git hooks and the quality gate.
Earlier Minors fixed: `server_tz` test now asserts `time.tzname`; README names the uv pin.
Risk: the gate's offline compose build relies on Docker's build cache and the `deps` image from `prepare.sh`.

Fit: yes.

Design doc: no change.

Findings:
- Minor: `tests/compose/test_stack.py:173` checks `127.0.0.1` after the liveness wait, so publishing on all interfaces fails on the network guard (`blocked name lookup of '0.0.0.0'`), not on that assertion. Still caught.
- Minor: `anyio` is a declared dev dependency (needed for `pytest.mark.anyio`) but not in the spec's list.

Set aside:
- If Docker's build cache is pruned, the gate's compose build needs the network and fails; its message names `prepare.sh` only for the `deps` image.
- Only the core's import ban is enforced; adapters importing entrypoints is not (the spec covers only the core).

Owner checks: with the network off after `./scripts/prepare.sh`, `./scripts/gate.sh` must exit 0 (AC-8). Also `docker compose up --build` on port 8000 as the README says: I used `API_PUBLISHED_PORT=18000` because another container holds 127.0.0.1:8000; expect `{"status":"ok"}`.
