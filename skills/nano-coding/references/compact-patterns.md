# Compact Coding Patterns (On-Demand Reference)

Load this file only when trimming a larger module or refactoring verbose code.

## Universal Trimming Rules

- Inline single-use wrappers that only forward arguments to one function.
- Replace multi-branch `if/elif` dispatch tables with small dicts or `match` expressions when mapping static keys to values.
- Prefer data structures (tuples, dataclasses, structs, plain objects) over stateful manager classes with a single method.
- Keep comments strictly for non-obvious invariants, protocol quirks, or why a workaround exists. Remove comments that restate the next line of code.

## Language Heuristics

- **Python:** Prefer `pathlib`, `dataclasses`, `argparse`, and `json` from stdlib. Use comprehensions and generator expressions where readable instead of multi-line accumulator loops.
- **TypeScript / JavaScript:** Prefer narrow union types and small pure functions over class hierarchies. Avoid re-export barrels unless a public package boundary requires them.
- **Swift:** Use value types (`struct`, `enum`) and `guard` early exits. Avoid protocol abstractions that have only a single production conformance and no test mock.
- **Rust:** Return `Result<T, E>` directly with `?` instead of nested `match` blocks. Keep module trees shallow until file size actually hurts navigation.
