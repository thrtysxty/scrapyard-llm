---
name: skill-router
description: Route a coding, debugging, audit, or prototyping task to the top 3 to 5 relevant local skills, MCP tools, and acceptance checks using an offline zero-LLM keyword ranker. Use at the start of any multi-step task in constrained-context environments (OpenCode, Claude Code, Antigravity, local models) instead of loading all skills into context.
---

# Skill Router

Select only the highest-signal skills, MCP tools, and falsifiable acceptance checks for the current task using an offline Python ranker before loading full skill bodies.

## When to Use

- Starting a coding, debugging, refactoring, accessibility, or data-verification task on a local model or constrained context window
- Deciding which local skills and MCP tools apply without stuffing the entire skill catalog into the prompt
- Pairing a task with a concrete, single-assertion acceptance check before writing code

## Steps

1. Run the offline router with a concise task query and `--context` to inspect the top matches:

```bash
python3 scripts/route.py "<concise task description>" --top 5 --context
```

2. Review the ranked results (maximum 5 entries). Drop any match whose acceptance check does not apply to the current task.

3. Load only the selected `SKILL.md` files (and on-demand `references/` files only when needed).

4. Adapt the task brief to the target repository, establish a reproducible baseline, and execute the work.

5. Before declaring completion, run the paired acceptance check from the routed skill and report concrete evidence. If a check cannot be run in the current environment, mark it `UNAVAILABLE` with the exact reason instead of skipping it silently.

## Updating the Index

Add new skills or MCP tools to `resources.json` with `name`, `kind` (`skill` or `mcp`), `path`, `keywords`, `summary`, and `check` (one falsifiable acceptance assertion). Re-run `python3 scripts/route.py --list` to verify JSON integrity.

## Gotchas

- Keep the query short (4 to 10 concrete nouns and verbs). Pasting an entire user prompt dilutes keyword weights.
- Never load more than 5 skills for a single turn; if more match, split the work into phases.
- Always prefer offline `route.py` ranking over scanning every `SKILL.md` file on disk.
