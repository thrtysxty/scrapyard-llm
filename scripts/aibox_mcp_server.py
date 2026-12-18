#!/usr/bin/env python3
"""aibox_mcp_server.py: Zero-dependency stdio MCP server exposing codegraph, orbital memory, and SEARCH/REPLACE verifier.

Tools exposed:
  - codegraph_query: Query symbols and callers in an indexed per-repo SQLite code graph.
  - codegraph_context: Build compact AST/symbol/source context for a target file or task symbols.
  - codegraph_index: Re-index a local Python/Swift repository into ~/.cache/codegraph/<repo>.db.
  - apply_patch_and_verify: Apply verbatim SEARCH/REPLACE blocks to a file and run a local verifier (pytest/swiftc).
  - orbital_store: Persist an exact high-entropy fact, anchor, or decision to disk-backed SQLite FTS5 orbital memory.
  - orbital_recall: Recall exact facts & pinned anchors from orbital memory via FTS5 BM25 + substring fallback.
  - orbital_anchors: Return all pinned anchors and recent decisions for a namespace (use after compaction).
  - orbital_forget: Remove a stale fact from orbital memory.
"""

import io
import json
import os
import re
import shlex
import subprocess
import sys
import traceback
from contextlib import redirect_stdout

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import codegraph  # noqa: E402
import orbital_memory  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "aibox-codegraph-mcp", "version": "1.1.0"}

TOOLS = [
    {
        "name": "codegraph_query",
        "description": "Search symbols, signatures, line ranges, and callers in a per-repo SQLite code graph (any indexed repository).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Indexed repo name (e.g. 'my-repo')"},
                "term": {"type": "string", "description": "Symbol name or substring to search for"},
            },
            "required": ["repo", "term"],
        },
    },
    {
        "name": "codegraph_context",
        "description": "Generate compact AST/symbol/source context from the repo code graph for a target file and/or explicit symbol names.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Indexed repo name"},
                "target_path": {"type": "string", "description": "Path to the file being edited or created"},
                "extra_symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional additional symbol names to include",
                },
                "max_chars": {"type": "integer", "description": "Max context characters (default 12000)", "default": 12000},
            },
            "required": ["repo", "target_path"],
        },
    },
    {
        "name": "codegraph_index",
        "description": "Index or re-index a Python/Swift repository into ~/.cache/codegraph/<repo>.db.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_dir": {"type": "string", "description": "Absolute path to the repository"},
                "repo_name": {"type": "string", "description": "Optional repo name override"},
            },
            "required": ["repo_dir"],
        },
    },
    {
        "name": "apply_patch_and_verify",
        "description": "Apply verbatim <<<<<<< SEARCH / ======= / >>>>>>> REPLACE blocks to target_path and run a verification command (e.g. pytest or swiftc).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_path": {"type": "string", "description": "Path to file to patch"},
                "patches_text": {"type": "string", "description": "One or more SEARCH/REPLACE blocks"},
                "verify_cmd": {"type": "string", "description": "Optional shell command to verify after patching (e.g. 'pytest -v tests/test_x.py')"},
                "cwd": {"type": "string", "description": "Working directory for verify_cmd"},
                "pythonpath": {"type": "string", "description": "Optional PYTHONPATH for verify_cmd"},
            },
            "required": ["target_path", "patches_text"],
        },
    },
    {
        "name": "orbital_store",
        "description": "Persist an exact high-entropy fact, anchor, config value, symbol contract, or decision to disk-backed orbital memory so context compaction never loses exact details. Superseded values are archived automatically.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "description": "Project or domain namespace (e.g. 'project', 'aibox', 'global')"},
                "key": {"type": "string", "description": "Stable snake_case key for this fact (updating the same key archives the old value)"},
                "value": {"type": "string", "description": "Exact verbatim detail to preserve (paths, numbers, commands, schemas, decisions)"},
                "kind": {"type": "string", "description": "Fact category: 'anchor', 'decision', 'fact', 'error', 'symbol', or 'config'", "default": "fact"},
                "tags": {"type": "string", "description": "Optional comma-separated tags for recall", "default": ""},
                "pinned": {"type": "boolean", "description": "If true, always included as an anchor in orbital_recall and orbital_anchors", "default": False},
            },
            "required": ["namespace", "key", "value"],
        },
    },
    {
        "name": "orbital_recall",
        "description": "Recall exact persisted facts and pinned anchors from disk-backed orbital memory using full-text BM25 + substring matching.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keywords, symbol names, or phrases to recall"},
                "namespace": {"type": "string", "description": "Optional namespace filter (always includes 'global')", "default": ""},
                "limit": {"type": "integer", "description": "Max non-anchor matches to return (default 8)", "default": 8},
                "include_anchors": {"type": "boolean", "description": "Include pinned anchors alongside query matches (default true)", "default": True},
            },
            "required": ["query"],
        },
    },
    {
        "name": "orbital_anchors",
        "description": "List all pinned anchors and recent decisions for a namespace. Call right after context compaction or at session start to re-ground.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "description": "Optional namespace filter (always includes 'global')", "default": ""},
                "limit": {"type": "integer", "description": "Max entries (default 20)", "default": 20},
            },
        },
    },
    {
        "name": "orbital_forget",
        "description": "Delete a stale or obsolete fact from orbital memory by namespace and key.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "description": "Namespace of the fact"},
                "key": {"type": "string", "description": "Exact key to delete"},
            },
            "required": ["namespace", "key"],
        },
    },
]


def parse_search_replace(text: str):
    pattern = re.compile(
        r"<<<<<<< SEARCH\r?\n(.*?)\r?\n=======\r?\n(.*?)\r?\n>>>>>>> REPLACE",
        re.DOTALL,
    )
    return pattern.findall(text)


def apply_patches(content: str, patches):
    applied = 0
    errors = []
    updated = content
    for idx, (search, replace) in enumerate(patches, 1):
        if search in updated:
            updated = updated.replace(search, replace, 1)
            applied += 1
            continue
        norm_updated = "\n".join(line.rstrip() for line in updated.splitlines())
        norm_search = "\n".join(line.rstrip() for line in search.splitlines())
        if norm_search in norm_updated:
            updated = norm_updated.replace(norm_search, replace, 1)
            if content.endswith("\n") and not updated.endswith("\n"):
                updated += "\n"
            applied += 1
            continue
        errors.append(f"Patch #{idx} SEARCH block not found verbatim in target file.")
    return updated, applied, errors


def handle_tool_call(name: str, args: dict) -> str:
    if name == "codegraph_query":
        buf = io.StringIO()
        with redirect_stdout(buf):
            codegraph.query_symbol(args["repo"], args["term"])
        return buf.getvalue().strip() or "(no matches)"

    if name == "codegraph_context":
        return codegraph.build_context_for_target(
            args["repo"],
            args["target_path"],
            extra_symbols=args.get("extra_symbols") or None,
            max_chars=int(args.get("max_chars", 12000)),
        )

    if name == "codegraph_index":
        buf = io.StringIO()
        with redirect_stdout(buf):
            codegraph.index_repo(args["repo_dir"], args.get("repo_name", ""))
        return buf.getvalue().strip()

    if name == "apply_patch_and_verify":
        target = args["target_path"]
        patches = parse_search_replace(args["patches_text"])
        if not patches:
            return "ERROR: No valid <<<<<<< SEARCH / ======= / >>>>>>> REPLACE blocks found."
        with open(target, "r", encoding="utf-8") as f:
            orig = f.read()
        updated, applied, errors = apply_patches(orig, patches)
        if applied > 0:
            with open(target, "w", encoding="utf-8") as f:
                f.write(updated)
        parts = [f"Applied {applied}/{len(patches)} patches to {target}."]
        if errors:
            parts.append("Patch errors:\n" + "\n".join(errors))
        verify_cmd = args.get("verify_cmd")
        if verify_cmd:
            env = os.environ.copy()
            if args.get("pythonpath"):
                env["PYTHONPATH"] = args["pythonpath"]
            proc = subprocess.run(
                shlex.split(verify_cmd),
                cwd=args.get("cwd") or os.path.dirname(os.path.abspath(target)),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            parts.append(f"Verifier exit={proc.returncode}:\n{out[-3500:]}")
        return "\n\n".join(parts)

    if name == "orbital_store":
        res = orbital_memory.store_fact(
            namespace=args["namespace"],
            key=args["key"],
            value=args["value"],
            kind=args.get("kind", "fact"),
            tags=args.get("tags", ""),
            pinned=bool(args.get("pinned", False)),
        )
        return json.dumps(res)

    if name == "orbital_recall":
        rows = orbital_memory.recall_facts(
            query=args["query"],
            namespace=args.get("namespace", ""),
            limit=int(args.get("limit", 8)),
            include_anchors=bool(args.get("include_anchors", True)),
        )
        return orbital_memory.format_facts(rows)

    if name == "orbital_anchors":
        rows = orbital_memory.get_anchors(
            namespace=args.get("namespace", ""),
            limit=int(args.get("limit", 20)),
        )
        return orbital_memory.format_facts(rows)

    if name == "orbital_forget":
        return json.dumps(orbital_memory.forget_fact(args["namespace"], args["key"]))

    raise ValueError(f"Unknown tool: {name}")


def send(msg: dict):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if req_id is None:
            continue

        try:
            if method == "initialize":
                send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": SERVER_INFO,
                    },
                })
            elif method == "tools/list":
                send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            elif method == "tools/call":
                text = handle_tool_call(params["name"], params.get("arguments") or {})
                send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": text}], "isError": False},
                })
            elif method == "ping":
                send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            else:
                send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                })
        except Exception as e:
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Tool error: {e}\n{traceback.format_exc()[-1000:]}"}],
                    "isError": True,
                },
            })


if __name__ == "__main__":
    main()
