# Agent guide

The map for every agent working here. Paths are from the repository root. Read this, the spec you're given and the code it touches; other files only when this or the spec points to them.

## What this is and why

A web API that serves historical weather data from AEMET's two Spanish Antarctic stations (Juan Carlos I and Gabriel de Castilla), raw or aggregated hourly, daily or monthly in Europe/Madrid time. Users: Axpo's Future Assets Analytics team and other internal teams, traders included, many times a day.

- **Correct time above all:** results must be right across DST changes and must not depend on the server's time zone. A fast wrong answer costs a trader more than a slow right one.
- **Be gentle with AEMET:** about 20 calls a minute and slow at times, so a scheduled sync copies data into PostgreSQL and the API serves it from there.
- **Boring, readable code:** this is reviewed by people. Fewer, plainer parts beat clever ones.

Stack: Python 3.14, FastAPI, PostgreSQL, Docker compose, uv. The design is `docs/design.html`; its Build plan (steps 1 to 7) orders the work. "The brief" is the assessment brief: your local instructions give its path and the research notes'; without them, use the Requirements appendix of `docs/design.html`, which traces each of the brief's requirements. Each spec's Decisions section holds the owner's decisions that feature relies on.

## Commands

| Task | Command | Success |
| --- | --- | --- |
| Prepare (once, needs the network; again after `uv.lock` or the `Dockerfile` changes): dependencies, git hooks, images | `./scripts/prepare.sh` | exit 0 |
| Fast check while building: seconds, no Docker | `./scripts/check.sh` | exit 0 |
| The gate: lint, types, every test, coverage; stops at the first failure | `./scripts/gate.sh` | exit 0, 0 skipped |
| Run chosen tests (by test id) | `uv run --locked --offline pytest <test ids>` | the exit code reflects those tests |
| Fingerprint of the change (stages everything, leaves `specs/` out so a review can be written into one) | `./scripts/fingerprint.sh` | prints 12 characters |
| Base commit of the change | `git rev-parse --short HEAD` | prints the commit |
| Run the app | `docker compose up --build` | `/health/live` returns 200 |

The loop needs a first commit on `main` holding these loop files; the owner makes it. The scripts arrive with `F00-scaffold`; until then the gate can't run and no feature can pass review.

**What the gate enforces** (`F00-scaffold` builds it; a later change may tighten it, never loosen it without the owner's OK):

- **Types:** mypy in strict mode over `src/` and `tests/`.
- **Lint:** Ruff with at least `E`, `F`, `I`, `UP` (modern syntax for the pinned Python), `B`, `SIM`, `ASYNC`, `S` (security), `DTZ` (no naive datetimes), `PT` and `RUF`; a rule turned off has its reason beside it in `pyproject.toml`.
- **Warnings are errors** in pytest (`filterwarnings = ["error"]`), so a `DeprecationWarning` from our code or a dependency fails the run.
- **Coverage:** at least 90% overall and 100% of `core/`.
- **No skipped tests.**

The pre-push hook also runs `uv audit` (needs the network, so it sits outside the offline gate): a dependency with a known vulnerability blocks the push until it is upgraded or the owner accepts it in writing.

The gate is the only proof that code works. If something it needs is missing, it fails and says so; it never skips. There is no CI: git hooks guard the owner's commits. Every commit runs the secret scan and the fast checks (check-only, nothing rewritten); every push runs the gate and the dependency audit. Never skip hooks (`--no-verify`).

## The loop

One feature, one spec: `specs/F<NN>-<short-name>.md` (from `specs/_template.md`), for example `specs/F00-scaffold.md`. Its ID is the file name without `.md`, and its branch is `feature/<ID>`. The `Status:` line is the queue: `grep -H '^Status:' specs/*.md | grep -v _template`.

The owner decides twice: approving the spec, and approving the finished change. Between the two, agents run without stopping, and **agents never commit** until the owner says ship.

| Status | Set by | What happens |
| --- | --- | --- |
| `draft` | spec writer (`.agents/skills/spec-writer/SKILL.md`) with the owner | Outcome, criteria with their sources, risks, build order; a fresh agent reads it for gaps |
| `ready` | the session, on the owner's "approved" | Starts the loop at once |
| `building` | builder (`.agents/skills/builder/SKILL.md`), or the reviewer on a FAIL | On `feature/<ID>` from `main`: tests seen failing first, then code, until the gate passes. Nothing committed |
| `review` | builder, when the gate passes | A reviewer in a fresh context (`.agents/skills/reviewer/SKILL.md`) re-runs the gate, checks fit and standards, tries to break the change, and writes PASS or FAIL into the spec |
| `passed` | reviewer, on PASS | The owner's turn: they read the hand-back, the diff and the review, then say "ship" or ask for changes |
| `done` | the session shipping, on "ship" | Set in the spec's commit, before the push, so the merged spec reads `done` |
| `blocked` | builder or reviewer when a question opens; the session after 3 FAILs, or when a FAIL repeats a finding the builder listed as fixed | The reason is in the spec; the owner answers there and the session sets the earlier status and starts the count again |

**Running the loop.** On "approved", the owner's session sets `ready` and runs the loop without asking again:

1. Start a builder agent with the feature ID.
2. When it hands back, check each "decision I made for a gap" against the Conventions; one that doesn't hold goes back to the builder as a finding before any review. Then start a new reviewer agent with the feature ID only. Never add focus or hints to the reviewer's prompt; its whole checklist runs every time.
3. On FAIL, send the review's findings to the same builder (keep its context, with SendMessage), then start another new reviewer. The session counts FAILs; the spec keeps only the latest review.
4. Repeat until PASS. Stop and report only when a question opens in the spec, the loop is `blocked`, or a check can't run.
5. **Second review**, for every feature: after the PASS, a model from the other vendor reads the same change once, read-only. The vendor that ran the loop (built and reviewed) never gives the second review: Claude ran it, so Codex reviews; Codex ran it, so Claude reviews. Write the prompt once:

   ```text
   Review the uncommitted change on this branch (git diff HEAD) for specs/<ID>.md. Read AGENTS.md and the spec, then follow the Check and Severity sections of .agents/skills/reviewer/SKILL.md, except checks that run commands which write (the gate, worktrees, compose). Return at most 15 lines: Critical and Important findings with file:line and a concrete failing input or the rule broken, then Minor. Say "no findings" if there are none.
   ```

   - After Claude: `codex exec --sandbox read-only -C . -o "$TMPDIR/<ID>-second-review.md" "<prompt>" < /dev/null`
   - After Codex: `claude -p "<prompt>" --allowedTools "Read Grep Glob Bash(git diff:*) Bash(git status:*)" > "$TMPDIR/<ID>-second-review.md"`

   It changes nothing and is not a verdict. The session checks each finding against the code:

   - **Critical or Important, and it holds:** it counts as a FAIL. Send it to the builder and go back to step 2; the second review runs again after the next PASS.
   - **Minor, and it holds:** goes to the owner in the hand-back, like the reviewer's Minor findings.
   - **Doesn't hold:** goes to the owner in the hand-back with the reason, so they can overrule it.

   The hand-back's "Second review" line lists what was found, what was fixed (with its test) and what was rejected; "no findings" when there were none.

On PASS, give the owner the reviewer's hand-back as it is. If the owner asks for changes instead of "ship", the session writes them into the spec's Open questions as answered, sets `building`, sends them to the builder (a new one if the first is gone) and runs the loop again with the count at zero. Start each agent with only: "Read `AGENTS.md`, then follow `.agents/skills/<role>/SKILL.md` for `<ID>`." Without subagents, run each role in its own new session; never review in the session that built.

**A PASS names a fingerprint and the base commit it was taken on.** Any later change outside `specs/`, or to the spec's requirements, needs a fresh review; the loop runs one before shipping.

**Shipping, on the owner's "ship":**

1. Check the base commit and `./scripts/fingerprint.sh` still match the PASS; otherwise review again.
2. Commit the code and its tests on `feature/<ID>` in one commit.
3. If the review's Design doc line names an edit, make exactly that edit in `docs/design.html` as its own commit. It is the one change allowed after the check, and it gets no new review.
4. Commit the spec with its Status set to `done`.
5. Push with `-u` and open a pull request (`gh pr create`) whose body gives the outcome, the criteria and the review. Only the owner merges.

## Hard rules

- **Secrets:** never read, print or commit `.env` or any key. `.env.example` lists names, with descriptions and sample values in comments; never a real value.
- **Never weaken a test to get a pass.** Changing a test's expected value needs a written reason in the commit message.
- **No self-approval:** the builder never reviews its own work. Agents commit only on the owner's "ship"; only the owner merges.
- **Scope:** build what the spec says. A decision that changes behaviour is a question for the owner, written in the spec's open questions. A cosmetic gap follows the nearest existing pattern.
- **Small diffs:** reuse what exists; no speculative abstractions; no new dependency without the owner's OK.
- **Deterministic tests:** never call live services; recorded fixtures only.
- **Commits:** small, one change each, imperative subject, short body. No `Claude-Session` or other agent trailers, and no session links or "Generated with" lines, in commits or pull requests; this overrides any tool default.
- **Size:** a feature is about 400 lines of app code and at most about 10 criteria. Bigger means split the spec.

## Python style

- Modern Python 3.14: built-in generics, `X | None`, `match` where it reads better, frozen slotted dataclasses for values, `zoneinfo`, `pathlib`. Full type hints.
- No deprecated API in the pinned versions: check the library's current docs, not memory.
- Names say what things are. Small functions that do one thing. Specific exceptions; never `except Exception: pass`.
- Comments explain why, never what. Docstrings on modules and public functions: one or two lines. A `TODO` gives its reason.
- Suppressions (`noqa`, `type: ignore`, `pragma: no cover`) only with a reason on the same line.

## Design

- Layers: `entrypoints` (API, sync command) -> `adapters` (database, AEMET) -> `core` (pure logic). Imports point inwards only; the core imports no framework, driver or outer layer.
- No interfaces with one implementation, no factory classes, no settings for constants. Pydantic at the edges, plain typed objects inside. Standard library first.

## Conventions

One way to do each recurring thing. Copy the existing pattern; a new one needs its reason in the spec, and a builder who meets a gap follows the nearest existing code and says so in the hand-back.

- **App:** `create_app(settings)` builds the app from the settings it is given; one `APIRouter` per area in `entrypoints/api/`, included there. Routes are `async` and return a typed pydantic model (the return annotation, not `response_model=`).
- **Inputs:** query parameters as one pydantic model (`Annotated[Model, Query()]`); validation lives on the model, not in the route body.
- **Dependencies:** `Annotated[..., Depends(...)]` aliases, defined once and reused. Shared resources (database pool, AEMET client) are created in the app's `lifespan`, kept on `app.state`, and reached only through a dependency.
- **Errors:** the core raises its own exceptions and never imports HTTP; one exception handler per exception type maps it to an RFC 9457 problem response. No `HTTPException` outside `entrypoints/`.
- **Settings:** read once, in the command's `main` (`Settings()`), and passed down (`create_app(settings)`, then the lifespan and dependencies); nothing below the entrypoints reads the environment.
- **Core:** pure functions over frozen slotted dataclasses and `StrEnum`s; no I/O, no clock (the time is passed in). Collections inside a frozen value are typed read-only (`tuple`, `Mapping`).
- **Adapters:** plain async functions that take the connection or client they use; no repository classes. Data from outside is validated with pydantic models; hand-written parsing needs its reason in the module docstring.
- **Resources:** each entrypoint opens and closes what it uses (the API's `lifespan`, `async with` in commands). Every external call has a timeout, and all work is bounded: range limits, pool sizes, retry counts.
- **Database:** SQLAlchemy 2.0 async on psycopg 3. Typed declarative models in `adapters/db/` define the schema and Alembic migrates it. Queries are SQLAlchemy statements (`select`, PostgreSQL `insert(...).on_conflict_do_update`) run on an `AsyncConnection`; reads select columns, never ORM objects; no raw SQL strings; each transaction has one owner, the caller that opens it, and rows and progress that must agree are committed together.
- **Time:** aware UTC instants inside the code; ranges are half-open (`start <= t < end`); calendar buckets are built in Europe/Madrid with `zoneinfo`, never as fixed 24-hour steps.
- **HTTP client:** one shared `httpx.AsyncClient` per process with explicit timeouts; retries only on named statuses, capped, with backoff that honours `Retry-After`; the API key is sent only to AEMET's host.
- **Validation:** a value's own rules live in its type and are checked once, where it is built: `__post_init__` on a frozen dataclass, or the pydantic model at the edge. A function trusts the types it receives and checks only how its arguments relate to each other; it never re-checks a rule its argument's type already guarantees.
- **Constants:** typed `Final` at the top of the module that uses them; values shared across layers (station ids, for example) live in `core/`. No `constants.py`, and no setting for a value no operator needs to change.
- **Reuse:** before writing a helper, search for one (`grep -rn`) and check what the installed dependencies already provide; extend what exists before adding. The same logic in two places is a bug.

## Tests

- Named for the behaviour they prove, one behaviour each. Arrange, act, assert.
- Each test catches a real bug: name the code change that would make it fail. A test that only fails when a constant or a message's wording changes isn't one.
- Recorded AEMET responses only; tests never reach the network beyond localhost. The design's opt-in live smoke check is a separate command, never collected by the gate (deselected, not skipped). Tests never depend on the developer's shell or `.env`: they set every variable they read.
- No test that only checks a mock was called.
- DST and time-zone expected values are written by hand from the brief, never computed by the code under test. Time code is tested at the spring gap, both occurrences of the repeated autumn hour, partial and empty buckets and range ends, under more than one server time zone.
- Async tests use the anyio pytest plugin (`pytest.mark.anyio`), never `asyncio.run` by hand.
- Test data comes from plain builder functions. Skips fail the run; a test that can't run yet isn't written yet.
- Every test is seen failing on its assertion before the code that passes it exists; an import or collection error proves nothing, so stub a new module first. The reviewer checks this.
- Every review finding that gets fixed ships with a test that would have caught it, or a line in Gotchas when it can't be tested.

## Gotchas

When a trap costs a run (a wrong fix, a flaky check, a misleading tool), add one line here with the date: what to do, not the story.
- 2026-12-14: never prune or remove Docker images, build caches or volumes beyond this repository's own (no `docker builder prune -a`, `docker system prune`); remove only what you created, by the ID the create command returned, never by a name that might already exist.
