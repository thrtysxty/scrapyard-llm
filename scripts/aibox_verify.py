"""aibox_verify.py: SEARCH/REPLACE + local verifier self-repair loop for aibox llama-server.

Usage examples:
  # Edit an existing file (SEARCH/REPLACE on every turn) and verify with pytest:
  python3 scripts/aibox_verify.py \
    --target /path/to/file.py \
    --context /path/to/module.py \
    --verify "/opt/homebrew/bin/pytest -v /path/to/file.py" \
    --pythonpath /path/to/repo \
    --task "Fix the failing edge-case assertions in file.py"

  # Create a brand-new test file on Turn 1, then SEARCH/REPLACE on Turn 2+:
  python3 scripts/aibox_verify.py \
    --target /tmp/test_new.py \
    --context /path/to/repo/module.py \
    --verify "/opt/homebrew/bin/pytest -v /tmp/test_new.py" \
    --pythonpath /path/to/repo \
    --task "Write 5 thorough pytest unit tests for SelfImprovingKellyEngine"
"""

import argparse
import http.client
import json
import os
import re
import shlex
import subprocess
import sys
import time

DEFAULT_HOST = os.environ.get("AI_HOST") or os.environ.get("AIBOX_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("AI_PORT") or os.environ.get("AIBOX_PORT", "8080"))

PATCH_INSTRUCTIONS = """Return ONLY one or more SEARCH/REPLACE blocks using this exact format (no prose outside blocks):

<<<<<<< SEARCH
exact lines from the current file
=======
replacement lines
>>>>>>> REPLACE

Rules:
- Every SEARCH block must match the current target file verbatim (including indentation).
- Include 2-3 surrounding context lines so each SEARCH block is unique.
- Only emit the minimal blocks needed to fix the issue; do NOT rewrite untouched code."""

CREATE_INSTRUCTIONS = """Output ONLY a single fenced code block containing the complete file contents (no prose outside the code block)."""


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


def extract_fenced_code(text: str) -> str:
    m = re.search(r"```[a-zA-Z0-9_+-]*\r?\n(.*?)```", text, re.DOTALL)
    if m:
        return m.group(1)
    return text.strip() + "\n"


def call_aibox(host: str, port: int, messages, max_tokens: int, temperature: float, timeout: int, model: str = ""):
    body = {
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "seed": 42,
    }
    if model:
        body["model"] = model
    payload = json.dumps(body)

    t0 = time.time()
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    conn.request("POST", "/v1/chat/completions", body=payload, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8", errors="replace")
    dt = time.time() - t0
    conn.close()

    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status} from {host}:{port}: {raw[:400]}")

    data = json.loads(raw)
    msg = data["choices"][0]["message"]
    content = msg.get("content") or ""
    timings = data.get("timings", {})
    finish_reason = data["choices"][0].get("finish_reason", "")
    return content, timings, finish_reason, dt


def run_verifier(cmd: str, cwd: str, pythonpath: str):
    env = os.environ.copy()
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    t0 = time.time()
    proc = subprocess.run(shlex.split(cmd), cwd=cwd, env=env, capture_output=True, text=True)
    dt = time.time() - t0
    output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode, output.strip(), dt


def main():
    parser = argparse.ArgumentParser(description="SEARCH/REPLACE + local verifier loop for aibox")
    parser.add_argument("--target", required=True, help="Target file path to edit or create")
    parser.add_argument("--task", required=True, help="Engineering task / fix description")
    parser.add_argument("--verify", required=True, help="Command to verify the target file (exit 0 = pass)")
    parser.add_argument("--context", action="append", default=[], help="Read-only context file(s) to include")
    parser.add_argument("--graph", default="", help="Per-repo code graph name in ~/.cache/codegraph/<repo>.db")
    parser.add_argument("--graph-max-chars", type=int, default=12000, help="Max chars of code-graph context (default: 12000)")
    parser.add_argument("--pythonpath", default="", help="Optional PYTHONPATH for the verifier command")
    parser.add_argument("--cwd", default=os.getcwd(), help="Working directory for the verifier command")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"aibox host (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"aibox port (default: {DEFAULT_PORT})")
    parser.add_argument("--model", default="auto", help="Model for llama-swap: auto (edit->qwen4, create->inkling), qwen4, inkling, or empty")
    parser.add_argument("--max-turns", type=int, default=3, help="Max LLM turns including initial turn (default: 3)")
    parser.add_argument("--max-tokens", type=int, default=12288, help="Max tokens per LLM turn (default: 12288)")
    parser.add_argument("--temperature", type=float, default=0.0, help="Sampling temperature (default: 0.0)")
    parser.add_argument("--timeout", type=int, default=360, help="HTTP request timeout in seconds (default: 360)")
    args = parser.parse_args()

    target_exists = os.path.exists(args.target)
    mode = "edit" if target_exists else "create"
    resolved_model = ("qwen4" if mode == "edit" else "inkling") if args.model == "auto" else args.model

    context_blocks = []
    if args.graph:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import codegraph
        task_symbols = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b", args.task))
        graph_ctx = codegraph.build_context_for_target(
            args.graph, args.target, extra_symbols=task_symbols, max_chars=args.graph_max_chars
        )
        if graph_ctx:
            context_blocks.append(graph_ctx)
    for path in args.context:
        with open(path, "r", encoding="utf-8") as f:
            context_blocks.append(f"=== Context file: {path} ===\n{f.read()}")

    if target_exists:
        with open(args.target, "r", encoding="utf-8") as f:
            target_content = f.read()
        sys_prompt = "You are a senior software engineer making surgical code edits.\n\n" + PATCH_INSTRUCTIONS
        user_turn1 = (
            f"Task: {args.task}\n\n"
            + ("\n\n".join(context_blocks) + "\n\n" if context_blocks else "")
            + f"=== Target file to edit: {args.target} ===\n{target_content}"
        )
    else:
        target_content = ""
        sys_prompt = "You are a senior software engineer.\n\n" + CREATE_INSTRUCTIONS
        user_turn1 = (
            f"Task: {args.task}\n"
            f"Target file to create: {args.target}\n\n"
            + ("\n\n".join(context_blocks) if context_blocks else "")
        )

    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_turn1},
    ]

    total_t0 = time.time()
    print(f"[aibox-verify] mode={mode} model={resolved_model or 'default'} target={args.target} endpoint={args.host}:{args.port} max_turns={args.max_turns}", flush=True)

    for turn in range(1, args.max_turns + 1):
        content, t, finish, llm_dt = call_aibox(
            args.host, args.port, messages, args.max_tokens, args.temperature, args.timeout, model=resolved_model
        )
        cn = t.get("cache_n", 0)
        pn = t.get("prompt_n", 0)
        pp = t.get("prompt_per_second", 0.0)
        gn = t.get("predicted_n", 0)
        tg = t.get("predicted_per_second", 0.0)

        if turn == 1 and not target_exists:
            new_content = extract_fenced_code(content)
            os.makedirs(os.path.dirname(os.path.abspath(args.target)), exist_ok=True)
            with open(args.target, "w", encoding="utf-8") as f:
                f.write(new_content)
            target_content = new_content
            target_exists = True
            patch_info = f"created ({len(new_content)}B)"
            patch_errors = []
        else:
            patches = parse_search_replace(content)
            if not patches:
                patch_info = "0 SEARCH/REPLACE blocks found"
                patch_errors = ["No valid <<<<<<< SEARCH / ======= / >>>>>>> REPLACE blocks found in your response."]
            else:
                new_content, applied, patch_errors = apply_patches(target_content, patches)
                if applied > 0:
                    with open(args.target, "w", encoding="utf-8") as f:
                        f.write(new_content)
                    target_content = new_content
                patch_info = f"applied {applied}/{len(patches)} patches"

        rc, ver_out, ver_dt = run_verifier(args.verify, args.cwd, args.pythonpath)
        last_line = ver_out.splitlines()[-1] if ver_out else "(no output)"

        print(
            f"TURN {turn} | llm={llm_dt:.1f}s ({finish}) | cache={cn} pp={pn}@{pp:.1f}t/s | "
            f"gen={gn}@{tg:.2f}t/s | {patch_info} | verify_rc={rc} ({ver_dt:.2f}s) | {last_line}",
            flush=True,
        )

        if rc == 0 and not patch_errors:
            print(f"[aibox-verify] PASSED on Turn {turn} (total={time.time() - total_t0:.1f}s)", flush=True)
            return 0

        messages.append({"role": "assistant", "content": content})
        err_parts = []
        if patch_errors:
            err_parts.append("Patch application errors:\n" + "\n".join(patch_errors))
        err_parts.append(f"Verifier command `{args.verify}` failed (exit {rc}):\n{ver_out[-3500:]}")
        err_parts.append(
            "Fix ONLY the failing lines in the target file.\n" + PATCH_INSTRUCTIONS
        )
        messages.append({"role": "user", "content": "\n\n".join(err_parts)})

    print(f"[aibox-verify] FAILED after {args.max_turns} turns (total={time.time() - total_t0:.1f}s)", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
