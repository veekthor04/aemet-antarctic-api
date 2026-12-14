---
name: reviewer
description: Independently check one feature's uncommitted change against its spec, the brief and the design, try to break it, and write a PASS or FAIL review into the spec. Use when a spec's Status is review; never in the session that built it.
---

# Review a feature

Input: the feature ID. If you have the builder's conversation, stop: this review wouldn't be independent. Do the whole review yourself; don't start other agents.

The change is uncommitted on `feature/<ID>`. First take the fingerprint (`./scripts/fingerprint.sh`) and the base commit (`git rev-parse --short HEAD`); it stages everything, so the diff is `git diff --cached HEAD`. Read `AGENTS.md`, `specs/<ID>.md` and that diff. Read callers of what changed only when the diff makes you doubt them.

**Never commit, push, stash or reset,** and never edit code or tests. In the spec, change only its Status line, Review section and, when a policy is undecided, Open questions. Probe scripts and copies go outside the repo, and you remove them after.

## Check

Run every check, every time.

- **Gate:** run `./scripts/gate.sh` yourself. Note the exit code, the seed and that 0 tests were skipped.
- **Tests fail without the code:** make a throwaway worktree of the last commit (`git worktree add --detach <tmp> HEAD`), copy in this change's `tests/`, `pyproject.toml` and `uv.lock`, run `uv sync --locked --offline` there, then run the new and changed tests with the "Run chosen tests" command. Each must fail on its assertion, for a missing or wrong behaviour; an import or collection error proves nothing. Where a test can only fail on a missing module there, stub the module in the copy or take the behaviour out of the current code in a copy instead, and see the assertion fail. For code outside `src/` (config, scripts, the harness), take that piece out in the copy and check its test fails. Remove the worktree after (`git worktree remove --force <tmp>`). If a check can't run, stop and report it: an unrun check never counts as passed.
- **Each criterion** has a test, and the test would catch the bug it's named for, not only a changed constant or wording.
- **Fit:** each criterion matches the source its row cites (the brief's requirement, a section of `docs/design.html`, a research fact in the spec), and the code does what that source says, not only what the criterion's wording allows. Code that disagrees with the design is a finding, unless the spec decided the difference; then the review's Design doc line names the exact edit the design needs.
- **Break it:** boundaries, empty, missing and invalid input, errors from dependencies, the risks the spec lists. Where the spec is silent, a crash, wrong data or a lost record is still a finding. A policy the spec never decided that affects correctness, resource bounds, security or recovery (a timeout, a retry rule, a size limit) blocks a PASS: check `docs/design.html` first; if it isn't decided there, write it under the spec's Open questions and set Status to `blocked`. Set aside only behaviour that touches none of these.
- **Lifecycle and failure:** start-up and shutdown close what they open; a dependency failing, timing out or being cancelled ends in a defined state with no partial writes; logs carry no secrets or signed URLs.
- **Expected values** match the spec and the brief, not the code. DST values are written by hand.
- **Scope:** the diff stays inside the spec and its "Not in scope" line.
- **Design:** the spec's Decisions and the Conventions in `AGENTS.md` are followed; any new pattern has its reason in the spec or the hand-back and is the simplest one that meets the spec. Search the codebase (`grep -rn`) for logic like each new function: a near-copy of existing code is a finding.
- **Standards:** for each new or changed piece, name the standard way to do it here: the Conventions, the standard library, or a feature of a dependency already installed (a pytest plugin, a pydantic model, an httpx option). Code that does it another way is Important unless its reason is in the spec or the module docstring and holds; a reason only in the hand-back doesn't count. Check each library API the change uses against the pinned version's current docs, not memory: a deprecated API is Important. Types are as precise as the data: read-only collections in frozen values, no `object` or `Any` where a type is known.
- **Docs that make claims** (README, commands, log fields, statuses, troubleshooting steps): run them on a real stack under your own compose project (`docker compose -p <ID>-review ...`) and remove it after. Open any page the change serves in a browser. What you can't run goes under Owner checks.
- **Quality:** reads from its names; no dead code, restating comments or needless abstraction; every change traces to a criterion; every suppression has a reason that holds; no expectation changed without a reason.
- **Your machine stays as it is:** never stop Docker, touch other compose projects or change network settings. Checks that need that, or anything else only the owner can do, go under Owner checks with the exact command and the result to expect.

## Severity

- **Critical:** wrong results, lost data, a secret exposed, a criterion not met or not really tested.
- **Important:** a reasonable user's case that breaks, missing error handling, a test that can't fail, a broken project rule, a convention or decision broken without a reason, duplicated logic, a deprecated API, hand-written code where an installed tool does the job.
- **Minor:** naming, wording, small tidy-ups. Noted, never blocking.

## Write the review

Replace everything under the spec's Review heading with this one review, at most 250 words:

```markdown
### PASS | FAIL (fingerprint 0123456789ab on base abc1234, YYYY-MM-DD)

Gate: exit 0, seed 123, 0 skipped. Tests failed without the code: yes.

For the owner: what changed, why, and the risky part. Three lines.

Fit: yes, or each gap between the code and the brief, design or research.

Design doc: no change, or the exact edit `docs/design.html` needs, including the one the spec's Design doc line names.

Findings: Critical and Important first, each with file:line and why it matters: a behaviour finding gives a concrete failing input, a design, standards or reuse finding names the rule and the code that breaks it; then Minor. A worry without evidence is a question, not a finding. `None` if there are none.

Set aside: at most 5 lines, each a behaviour you considered and judged outside the spec, with the reason; the owner rules on each before shipping. `None` if you set nothing aside.

Owner checks: each check only the owner can run, with its command and expected result. `None` if there are none.
```

- **PASS:** the gate exited 0, the tests failed without the code, every criterion the loop can check holds, and no Critical or Important finding is open. Set Status to `passed`.
- **FAIL:** anything else. Set Status to `building`.

## Hand back

Exactly these lines, nothing more:

1. Verdict: PASS or FAIL.
2. Gate: the gate line from the review.
3. Changed: what changed and the risky part, in two lines at most.
4. Fit: yes, or the gaps.
5. Design doc: no change, or the edit.
6. Findings: the Critical and Important ones in one line each, or `None`.
7. Set aside: as in the review.
8. Owner checks: as in the review.
