---
name: blind-verify
description: Verify code changes using firewalled tests, knock-out checks that prove tests catch removed capabilities, and explicit UNAVAILABLE reporting for checks that cannot run. Use when hardening verification gates, running verify_gate.py or AEL checks, or preventing coding agents from gaming assertions.
---

# Blind Verify

Enforce honest verification by separating implementation from test design, proving that tests actually catch breakage, and banning silent skips.

## When to Use

- Hardening a feature, refactor, or bug fix before declaring completion
- Auditing whether a passing test suite actually guards the requested behavior
- Running deterministic verification gates (such as `verify_gate.py` or AEL checks) where some hardware or live-service checks cannot execute headlessly

## Steps

1. **Freeze public-interface checks first:** Define or lock the behavioral acceptance checks before editing implementation code. Keep test files and commit history isolated from the authoring step when running multi-agent or firewalled loops; feed the author only concise failure summaries on retry.

2. **Run a knock-out check:** Before trusting a green test, confirm that the test fails when the target behavior is intentionally removed, reverted, or stubbed to a no-op. A test that still passes when the capability is knocked out is invalid and must be rewritten.

3. **Run deterministic verification:** Execute the frozen checks with plain deterministic tooling (pytest, swift test, cargo test, node test, or `verify_gate.py`) rather than an LLM judge.

4. **Collect concrete evidence:** Record exact commands, exit codes, and relevant output snippets or diff hashes for every check.

5. **Report unavailable checks explicitly:** If any acceptance check cannot run in the current environment (for example, headless audio hardware, live OAuth consent, or manual GUI handoff), list it explicitly as `UNAVAILABLE` with the exact blocker and manual verification step. Never mark an unrun check as passed or omit it.

## Output Format

Report a compact gate summary:

- **Verdict:** `PASS`, `FAIL`, or `PARTIAL (UNAVAILABLE CHECKS)`
- **Frozen Checks:** Pass/fail list with exact commands and exit codes
- **Knock-Out Proof:** Which capability removal caused which test to fail
- **Unavailable Checks:** Explicit list with blocker and manual follow-up (or `None`)

## Gotchas

- Never let the same pass that weakens an assertion claim a clean pass; treat modified test expectations as a reviewable contract change.
- Keep knock-out edits strictly temporary and confirm `git status` is clean of test-sabotage diffs before finishing.
