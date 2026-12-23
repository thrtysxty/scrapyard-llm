# scrapyard-llm Agent Rules

You are running inside a containerized OpenCode harness connected to a local `llama-swap` inference host (`http://${AI_HOST:-127.0.0.1}:${AI_PORT:-8080}/v1`).

## Operating Rules

1. **Use the Code Graph MCP first:** Before reading large files across a repo, call `codegraph_query` or `codegraph_context` (any repo indexed via `codegraph.py index`) to locate exact symbols, signatures, and callers.
2. **Keep edits surgical:** Prefer targeted patches verified through `apply_patch_and_verify` (`pytest` / `swiftc`) over rewriting full files.
3. **Use Orbital Memory for enduring facts:** Store verified architectural constraints and anchors with `orbital_store` and recall them with `orbital_recall` / `orbital_anchors` instead of stuffing raw history into context.
4. **Respect constrained-VRAM budgets:** Avoid dumping entire build logs or multi-thousand-line files into the prompt window; query symbols and failing test hunks first.
5. **Route skills offline before loading:** Run `python3 skills/skill-router/scripts/route.py "<short task>" --context` to pick up to 5 relevant skills and acceptance checks instead of loading all skills into context.
