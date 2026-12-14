---
name: builder
description: Build one ready feature from its spec, tests first, until the gate passes, leaving every change uncommitted. Use when a spec's Status is ready or building, or to repair after a FAIL review.
---

# Build a feature

Input: the feature ID (the spec's file name without `.md`, such as `F00-scaffold`). The spec is `specs/<ID>.md`. If its Status isn't `ready` or `building`, a question is open, or a dependency isn't `done` and merged into `main`, stop and report.

**Never commit, push or stash.** Every change stays in the working tree for the reviewer and the owner.

- **Start:** if you're not on `feature/<ID>`, switch to it, or create it from an up-to-date `main` (`git switch -c feature/<ID>`) if it doesn't exist. Set Status to `building`.
- **Repair:** take the Review's Critical and Important findings first. Check each against the code before changing anything. If it holds, fix it with a test that would have caught it. If it doesn't, leave it and say why in the hand-back, with evidence (a test, a command and its output). Fix Minor findings when they're cheap.

If a question that changes the result comes up, write it under the spec's Open questions, set Status to `blocked`, and stop.

Read: `AGENTS.md`, the spec, the code its `Touches` line names and every caller of what you change. Before writing anything new, search `src/` and `tests/` (`grep -rn`) for code that already does it.

## Each build step

1. Write the step's tests. Run them and see each fail on its assertion, for a missing or wrong behaviour: an import or collection error proves nothing, so stub a new module or function first.
2. Write the least code that makes them pass, following the spec's Decisions and the Conventions in `AGENTS.md`. Before writing your own, check what the standard library and the installed dependencies already provide (a pytest plugin, a pydantic model, an httpx option). For each library API you use, check the pinned version's current docs, not memory, and use no deprecated API. Loop on the fast check (`./scripts/check.sh`) until it exits 0.
3. Tick the step in the spec's Build order.

Where the code under test isn't in `src/` (a config file, a script, the test harness), the reviewer can't take it away by going back to the last commit; say in the hand-back how you saw those tests fail.

## Finish

Run the gate. If it fails, fix the cause and run it again; a passing rerun doesn't erase a failure, so a flaky test is a bug to fix. When it exits 0, set Status to `review`.

Hand back in at most 12 lines:

- the fingerprint (`./scripts/fingerprint.sh`);
- the gate's last lines as printed (exit code, seed, tests passed and skipped), never a summary of them;
- criteria not met;
- how tests outside `src/` were seen failing;
- findings you fixed, one line each, as the review worded them;
- findings you disputed, with the evidence;
- any pattern the Conventions don't cover, the standard alternative you considered and why you didn't use it;
- decisions you made for cosmetic gaps.
