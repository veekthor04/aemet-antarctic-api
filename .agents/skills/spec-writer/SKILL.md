---
name: spec-writer
description: Turn the owner's idea for a feature into specs/F<NN>-<short-name>.md, ready for approval. Use when the owner asks for a new feature or a spec, before any code is written.
---

# Write a spec

You and the owner, in conversation. The result is `specs/F<NN>-<short-name>.md` from `specs/_template.md`, with Status `draft`. Write no code.

**Naming:** `F00-scaffold` is the project skeleton (scripts, git hooks, `pyproject.toml`, compose). Later specs take the next free number in build order and a short plain name, such as `F01-source-contract`. The spec says which step of the Build plan in `docs/design.html` it delivers (`-` for the scaffold); there is no other numbering.

## Understand first

- **Look before you ask.** Read `AGENTS.md`, `docs/design.html`, the owner's decision record if your local instructions point to one, the specs it depends on and the code it will touch. Never ask what these already answer, or reopen what the owner already decided.
- **Play it back.** In a few lines: what they want, who it's for, why, and what it would touch. Ask what's wrong or missing.
- **Ask one question at a time,** and only when the answer changes what gets built. Otherwise make the call yourself and write it as your proposal with its reason, so the owner can correct it.
- **Approaches:** when there's a real choice of how to build it, show 2 or 3 options with what each trades off, and recommend one. When there's only one sensible way, say so in a line.

## Write it

- **Decisions:** copy the ones this feature relies on, one line each with its ID. A choice none of them covers is proposed in the spec; when the owner approves, add it to the owner's decision record too.
- **Operational policy:** carry the design's decisions into criteria wherever they apply: timeouts, retry statuses and caps, `Retry-After`, pacing, cancellation, transaction boundaries, size limits, and which hosts receive credentials. A policy nobody has decided is a question for the owner now, not during review.
- **Criteria** are binary and each names its test and its source: the brief's requirement, a section of `docs/design.html`, or a research fact written into the spec. Expected values come from the brief and the design, written by hand.
- **Risks:** cover the correctness, failure, resource-bound, security and recovery risks that apply (DST days, empty ranges, AEMET errors, a crash mid-sync), most likely first, each with a criterion; say why any category doesn't apply.
- Fill in "Not in scope", the build order (smallest steps first, each naming its criteria) and `Touches`.
- Readers outside the repository (the README, code comments) get no feature numbers.
- Too big for the size limit in `AGENTS.md`? Split it into several specs now.
- No code in the spec: names and signatures only where two steps must agree on them.

## Check fit and choices

Before the fresh-agent check, go through the draft yourself:

- **Fit:** every requirement of the brief and every design rule this feature touches has a criterion; every criterion's source says what the criterion says.
- **Tools:** for each part, name the standard library feature or installed dependency that will do it, checked against its current docs (not memory), and the alternative it beat. A new dependency is a question for the owner.
- **Design doc:** if the spec decides something `docs/design.html` doesn't say, or says differently, write the edit in the spec's Design doc line.

## Check it with a fresh agent

Start one subagent that hasn't seen this conversation (or, without subagents, a new session) with this prompt, and bring its answer back here:

> You are a Python developer who must build `specs/<ID>.md` in this repository without talking to its author. Read `AGENTS.md` and the spec. List only the questions you'd have to guess at, where a wrong guess changes what gets built, most important first, each with why. Skip anything the spec leaves to the builder and anything you can reasonably decide. If nothing important is left, say "nothing important left".

Sort its questions: answered by the conversation or the project (write the answer into the spec); minor (decide it, and mark it as your call); the owner's (put them in Open questions).

## Hand over

Give the owner the spec's path, your calls for them to check, any fit gaps, the design doc edit if there is one, and the open questions. When nothing is open and the owner says "approved", the session sets `ready` and run the loop in `AGENTS.md` straight away.
