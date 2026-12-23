---
name: nano-coding
description: Write compact, idiomatic, dependency-light code from pass 1 without speculative abstractions, dead wrappers, or bloated diffs. Use when implementing features, fixing bugs, or refactoring in any language, especially under constrained local-model context windows or when minimizing token footprint.
---

# Nano Coding

Keep codebases compact from the first pass so both humans and downstream coding agents spend fewer tokens reading, reasoning about, and maintaining the code.

## When to Use

- Implementing a new feature, CLI, script, or module from scratch
- Fixing a bug or applying a surgical patch without introducing wrapper bloat
- Refactoring verbose agent-generated code into a lean, direct implementation

## Steps

1. Inspect the existing repository conventions and target symbols first (use a code graph or targeted search instead of reading unrelated files).

2. State the smallest interface that satisfies the requirement. Do not invent plugin registries, factory hierarchies, config layers, or generic base classes unless two or more concrete callers already need them.

3. Prefer the language standard library and existing project dependencies over adding new packages.

4. Write direct, flat control flow with early returns. Keep helper functions only when they eliminate real duplication or isolate a distinct invariant.

5. For deeper language-specific trimming heuristics (Python, TypeScript, Swift, Rust), load `references/compact-patterns.md` only when refactoring larger modules.

6. Run a self-trim pass before finalizing: delete unused imports, redundant type aliases, comment-only narration of obvious code, and defensive branches for impossible states.

## Acceptance Check

- Diff touches only files required by the task.
- Zero unused helpers, zero speculative abstractions, and zero newly added dependencies unless explicitly requested.
- Existing and new tests pass cleanly.

## Gotchas

- Compact does not mean cryptic: preserve clear variable names, explicit error messages at system boundaries, and public API compatibility.
- Never delete safety checks at external I/O, parsing, or auth boundaries just to save lines.
