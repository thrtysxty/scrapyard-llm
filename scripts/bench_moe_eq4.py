#!/usr/bin/env python3
"""End-to-end MoE Eq. 4 benchmark runner for Inkling-2-Mini & Qwen4-35B-A3B on aibox.

Uses the patched llama-server binaries (with opt-in LLAMA_MOE_EQ4_REF_K=8 in
src/llama-graph.cpp):
  - Inkling-2-Mini: $AI_REMOTE_HOME/llama.cpp-jb/build/bin/llama-server
  - Qwen4-35B-A3B:  $AI_REMOTE_HOME/llama.cpp/build/bin/llama-server

Stops the Inkling watchdog loop before swapping configs, verifies both /v1/models
alias and n_expert_used in the server log before running each config, checkpoints
results incrementally to /tmp/bench_moe_eq4_summary.json, and restores the Inkling
watchdog loop on exit.
"""

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time

AIBOX_SSH = os.environ.get("AI_SSH") or os.environ.get("AIBOX_SSH", "user@ai-host")
HOST = os.environ.get("AI_HOST") or os.environ.get("AIBOX_HOST", "127.0.0.1")
PORT = int(os.environ.get("AI_PORT") or os.environ.get("AIBOX_PORT", "8080"))
REMOTE_HOME = os.environ.get("AI_REMOTE_HOME", "/home/user")
BENCH_REPO = os.environ.get("BENCH_REPO_DIR", "./sample_repo")

INKLING_BIN = f"{REMOTE_HOME}/llama.cpp-jb/build/bin/llama-server"
QWEN4_BIN = f"{REMOTE_HOME}/llama.cpp/build/bin/llama-server"

INKLING_ALIAS = "unsloth/Inkling-2-Mini-UD-IQ3_XXS"
QWEN4_ALIAS = "ista-daslab/Qwen4-35B-A3B-GSQ-RCO-IQ2_S"
FLINT_ALIAS = "unsloth/flint-v1.1-UD-IQ3_XXS"

INKLING_BASE = (
    f"{INKLING_BIN} -lv 4 -m {REMOTE_HOME}/models/Inkling-2-Mini/Inkling-2-Mini-UD-IQ3_XXS.gguf "
    f"--alias {INKLING_ALIAS} --host 0.0.0.0 --port 8080 "
    "-np 1 -c 262144 -ub 256 -fa on -ctk q8_0 -ctv q8_0 -t 4 "
    '-fit off -ngl 99 -ot "blk\\.(22|23)\\.ffn_.*_exps=CPU" --moe-cache-mib 512 '
    "--kvq --kvq-prefill-free-codes --load-mode none --jinja "
    "--reasoning-budget 4096 --temp 1.0 --top-p 1.0 --top-k 0 --min-p 0.0"
)

QWEN4_BASE = (
    f"{QWEN4_BIN} -lv 4 -m {REMOTE_HOME}/models/Qwen4-gsq-rco/Qwen4-35B-A3B-GSQ-RCO-IQ2_S-00001-of-00002.gguf "
    f"--ple {REMOTE_HOME}/models/Qwen4-gsq-rco/engram-Q8_0.gguf "
    f"--alias {QWEN4_ALIAS} --host 0.0.0.0 --port 8080 "
    "-np 1 -c 131072 -fa on -ctk q8_0 -ctv q8_0 -t 4 "
    "-fit off -ngl 99 -ncmoe 18 --moe-cache-mib 1536 "
    "--load-mode none --lazy-mode on -ot per_layer_token_embd=CPU "
    "--jinja --reasoning-effort high --reasoning-budget 4096 "
    "--temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0"
)

FLINT_BASE = (
    f"{QWEN4_BIN} -lv 4 -hf unsloth/flint-v1.1-GGUF:UD-IQ3_XXS "
    f"--alias {FLINT_ALIAS} --host 0.0.0.0 --port 8080 "
    "-np 1 -c 131072 -fa on -ctk q8_0 -ctv q8_0 -t 4 "
    "-fit off -ngl 99 -ncmoe 24 --moe-cache-mib 1024 "
    "--load-mode none --jinja --reasoning-budget 4096 "
    "--temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0"
)

# (env_str, cmd, expected_alias, expected_k)
CONFIGS = {
    "inkling_k8_stock": ("", INKLING_BASE, INKLING_ALIAS, 8),
    "inkling_k16_plain": ("", INKLING_BASE + " --override-kv inkling2_loop.expert_used_count=int:16", INKLING_ALIAS, 16),
    "inkling_k16_eq4": ("LLAMA_MOE_EQ4_REF_K=8", INKLING_BASE + " --override-kv inkling2_loop.expert_used_count=int:16", INKLING_ALIAS, 16),
    "qwen4_k8_stock": ("", QWEN4_BASE, QWEN4_ALIAS, 8),
    "qwen4_k16_plain": ("", QWEN4_BASE + " --override-kv qwen4exp.expert_used_count=int:16", QWEN4_ALIAS, 16),
    "qwen4_k16_eq4": ("LLAMA_MOE_EQ4_REF_K=8", QWEN4_BASE + " --override-kv qwen4exp.expert_used_count=int:16", QWEN4_ALIAS, 16),
    "qwen4_k4_eq4": ("LLAMA_MOE_EQ4_REF_K=8", QWEN4_BASE + " --override-kv qwen4exp.expert_used_count=int:4", QWEN4_ALIAS, 4),
    "flint_k6_stock": ("", FLINT_BASE, FLINT_ALIAS, 6),
    "flint_k12_eq4": ("LLAMA_MOE_EQ4_REF_K=6", FLINT_BASE + " --override-kv flint.expert_used_count=int:12", FLINT_ALIAS, 12),
}

CODING_TASKS = [
    {
        "name": "interval_merge_subtract",
        "prompt": (
            "Write a Python function `subtract_intervals(base, remove)` that takes two lists of "
            "closed-open integer intervals `[start, end)` (unsorted, possibly overlapping or empty), "
            "merges `base`, subtracts all intervals in `remove`, and returns the sorted minimal list "
            "of disjoint non-empty `[start, end)` intervals. Output ONLY a ```python code block."
        ),
        "tests": """
assert subtract_intervals([[1, 10]], [[3, 5], [7, 12]]) == [[1, 3], [5, 7]]
assert subtract_intervals([[5, 10], [1, 6]], [[2, 4], [4, 8]]) == [[1, 2], [8, 10]]
assert subtract_intervals([[0, 5]], [[0, 5]]) == []
assert subtract_intervals([], [[1, 2]]) == []
assert subtract_intervals([[1, 5], [10, 15]], []) == [[1, 5], [10, 15]]
assert subtract_intervals([[1, 10]], [[2, 3], [2, 5], [4, 6]]) == [[1, 2], [6, 10]]
assert subtract_intervals([[0, 100]], [[-5, 0], [100, 110]]) == [[0, 100]]
""",
    },
    {
        "name": "lru_ttl_cache",
        "prompt": (
            "Implement a Python class `LRUTTLCache(capacity: int)` with:\n"
            "- `put(key, value, ttl: float, now: float)` — inserts/updates key expiring at `now + ttl`. "
            "If `ttl <= 0`, key is immediately expired (not stored, evicts existing key if present). "
            "Before evicting for capacity, purge any entries expired at `now` (`expires_at <= now`).\n"
            "- `get(key, now: float)` — returns value if present and `expires_at > now` (and marks recently used), else `None` (and deletes if expired).\n"
            "Output ONLY a ```python code block."
        ),
        "tests": """
c = LRUTTLCache(2)
c.put('a', 1, ttl=5.0, now=0.0)
c.put('b', 2, ttl=10.0, now=1.0)
assert c.get('a', now=4.9) == 1
c.put('c', 3, ttl=5.0, now=5.0)
assert c.get('a', now=5.0) is None
assert c.get('b', now=5.0) == 2
assert c.get('c', now=5.0) == 3
c.put('d', 4, ttl=5.0, now=6.0)
assert c.get('b', now=6.0) is None
assert c.get('c', now=6.0) == 3
assert c.get('d', now=6.0) == 4
c.put('c', 99, ttl=0.0, now=6.5)
assert c.get('c', now=6.5) is None
""",
    },
    {
        "name": "cron_next_tick",
        "prompt": (
            "Write a Python function `next_cron(expr: str, year: int, month: int, day: int, hour: int, minute: int) -> tuple[int, int, int, int, int]` "
            "that parses a 5-field cron expression (`minute hour dom month dow`, supporting `*`, single ints, comma lists, `a-b` ranges, and `*/step` or `a-b/step`; `dow` uses 0=Sun..6=Sat or 7=Sun) "
            "and returns the earliest `(year, month, day, hour, minute)` STRICTLY AFTER the given timestamp. "
            "Follow standard Vixie cron semantics: if both `dom` and `dow` are restricted (neither is `*`), match if EITHER `dom` OR `dow` matches. "
            "Use Python's standard library only. Output ONLY a ```python code block."
        ),
        "tests": """
assert next_cron("*/15 * * * *", 2026, 12, 13, 5, 10) == (2026, 12, 13, 5, 15)
assert next_cron("0 0 29 2 *", 2026, 1, 1, 0, 0) == (2028, 2, 29, 0, 0)
assert next_cron("30 9 * * 1-5", 2026, 12, 12, 10, 0) == (2026, 12, 14, 9, 30)
assert next_cron("0 12 15 * 1", 2026, 12, 13, 0, 0) == (2026, 12, 14, 12, 0)
assert next_cron("59 23 31 12 *", 2026, 12, 31, 23, 59) == (2027, 12, 31, 23, 59)
""",
    },
    {
        "name": "toposort_parallel_levels",
        "prompt": (
            "Write a Python function `execution_levels(tasks: dict[str, list[str]]) -> list[list[str]]` "
            "where `tasks` maps each task name to its list of prerequisite task names (dependencies). "
            "Return the minimal list of parallel execution waves (each wave sorted alphabetically), "
            "where a task runs in the earliest wave after all its prerequisites have completed. "
            "Raise `ValueError` if there is a cycle or an unknown prerequisite. Output ONLY a ```python code block."
        ),
        "tests": """
assert execution_levels({"a": [], "b": ["a"], "c": ["a"], "d": ["b", "c"]}) == [["a"], ["b", "c"], ["d"]]
assert execution_levels({"x": [], "y": []}) == [["x", "y"]]
try:
    execution_levels({"a": ["b"], "b": ["a"]})
    assert False, "expected cycle ValueError"
except ValueError:
    pass
try:
    execution_levels({"a": ["missing"]})
    assert False, "expected unknown ValueError"
except ValueError:
    pass
""",
    },
]

TOOL_JSON_TASKS = [
    {
        "name": "tool_json_nested",
        "prompt": (
            "Return ONLY a valid JSON object (no markdown fences, no commentary) with exact keys:\n"
            "- `tool`: string, must be `schedule_rebalance`\n"
            "- `args`: object with `venue` (`polymarket`), `max_slippage_bps` (integer 15), "
            "`legs` (array of 2 objects: `{market_id: 'M1', side: 'YES', price: 0.42}` and `{market_id: 'M2', side: 'NO', price: 0.55}`), "
            "`dry_run` (boolean true)."
        ),
        "check": lambda obj: (
            obj.get("tool") == "schedule_rebalance"
            and isinstance(obj.get("args"), dict)
            and obj["args"].get("venue") == "polymarket"
            and obj["args"].get("max_slippage_bps") == 15
            and obj["args"].get("dry_run") is True
            and len(obj["args"].get("legs", [])) == 2
            and obj["args"]["legs"][0].get("market_id") == "M1"
            and obj["args"]["legs"][1].get("side") == "NO"
        ),
    },
    {
        "name": "tool_json_patch_schema",
        "prompt": (
            "Extract the deployment change request into ONLY a valid JSON object (no markdown fences, no prose) "
            "with keys `host` (string), `container` (string), `env_overrides` (object mapping string keys to string values), "
            "`restart_required` (boolean).\n\n"
            "Request: On bizinfra, update shadowbroker-backend so MESH_NODE_MODE is perimeter and MESH_ARTI_ENABLED is false, then restart it."
        ),
        "check": lambda obj: (
            obj.get("host") == "bizinfra"
            and obj.get("container") == "shadowbroker-backend"
            and isinstance(obj.get("env_overrides"), dict)
            and str(obj["env_overrides"].get("MESH_NODE_MODE", "")).lower() == "perimeter"
            and str(obj["env_overrides"].get("MESH_ARTI_ENABLED", "")).lower() == "false"
            and obj.get("restart_required") is True
        ),
    },
]


def stop_aibox_servers():
    """Stop any watchdog loop and llama-server, waiting until port 8080 is completely free."""
    stop_cmd = (
        "pkill -f '[s]tart_inkling2.sh' 2>/dev/null || true; "
        "pkill -x llama-server 2>/dev/null || true; "
        "for i in $(seq 1 20); do "
        "  if ! pgrep -x llama-server >/dev/null && ! ss -tln | grep -q ':8080 '; then exit 0; fi; "
        "  sleep 0.5; "
        "done; "
        "pkill -9 -x llama-server 2>/dev/null || true; sleep 1"
    )
    subprocess.run(["ssh", AIBOX_SSH, stop_cmd], check=True)


def measure_aibox_mem():
    """Return dict with VRAM, system RAM/swap, and llama-server process VmSwap (kB)."""
    cmd = (
        "nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits; "
        "free -m | awk '/Mem:/{print \"MEM\",$3,$7} /Swap:/{print \"SWAP\",$3}'; "
        "pid=$(pgrep -x llama-server | head -n 1); "
        "if [ -n \"$pid\" ] && [ -r \"/proc/$pid/status\" ]; then "
        "  awk '/^VmSwap:/{print \"VMSWAP\",$2}' \"/proc/$pid/status\"; "
        "else echo 'VMSWAP 0'; fi"
    )
    out = subprocess.run(["ssh", AIBOX_SSH, cmd], capture_output=True, text=True, check=True).stdout.strip().splitlines()
    vram_used, vram_total = 0, 0
    ram_used, ram_avail, sys_swap, vm_swap_kb = 0, 0, 0, 0
    for line in out:
        parts = line.replace(",", " ").split()
        if not parts:
            continue
        if parts[0] == "MEM":
            ram_used, ram_avail = int(parts[1]), int(parts[2])
        elif parts[0] == "SWAP":
            sys_swap = int(parts[1])
        elif parts[0] == "VMSWAP":
            vm_swap_kb = int(parts[1])
        elif len(parts) == 2 and parts[0].isdigit():
            vram_used, vram_total = int(parts[0]), int(parts[1])
    return {
        "vram_used_mib": vram_used,
        "vram_total_mib": vram_total,
        "ram_used_mb": ram_used,
        "ram_avail_mb": ram_avail,
        "sys_swap_mb": sys_swap,
        "llama_vmswap_kb": vm_swap_kb,
    }


def start_config(name: str):
    env_str, cmd, expected_alias, expected_k = CONFIGS[name]
    stop_aibox_servers()
    before_mem = measure_aibox_mem()
    env_prefix = f"env {env_str} " if env_str else ""
    log_path = f"/tmp/llama_bench_{name}.log"
    remote = f"rm -f {log_path}; nohup {env_prefix}{cmd} > {log_path} 2>&1 < /dev/null &"
    subprocess.run(["ssh", AIBOX_SSH, remote], check=True)

    healthy = False
    for _ in range(900):
        try:
            conn = http.client.HTTPConnection(HOST, PORT, timeout=3)
            conn.request("GET", "/health")
            r = conn.getresponse()
            body = r.read().decode("utf-8", errors="replace")
            conn.close()
            if r.status == 200 and "ok" in body:
                healthy = True
                break
        except Exception:
            pass
        time.sleep(1)
    if not healthy:
        tail = subprocess.run(["ssh", AIBOX_SSH, f"tail -n 30 {log_path}"], capture_output=True, text=True)
        raise RuntimeError(f"llama-server did not become healthy for {name}:\n{tail.stdout}")

    # Verify active model alias via /v1/models
    conn = http.client.HTTPConnection(HOST, PORT, timeout=5)
    conn.request("GET", "/v1/models")
    r = conn.getresponse()
    models_raw = r.read().decode("utf-8", errors="replace")
    conn.close()
    if expected_alias not in models_raw:
        raise RuntimeError(f"Model alias mismatch for {name}: expected {expected_alias}, got {models_raw[:300]}")

    # Verify n_expert_used in server startup log
    log_check = subprocess.run(
        ["ssh", AIBOX_SSH, f"grep -E 'n_expert_used|n_expert ' {log_path} | head -n 5"],
        capture_output=True, text=True, check=False,
    )
    log_lines = log_check.stdout.strip()
    m = re.search(r"n_expert_used\s*=\s*(\d+)", log_lines)
    if not m or int(m.group(1)) != expected_k:
        raise RuntimeError(f"n_expert_used mismatch for {name}: expected {expected_k}, log had:\n{log_lines}")
    load_mem = measure_aibox_mem()
    delta = load_mem["sys_swap_mb"] - before_mem["sys_swap_mb"]
    print(
        f"  [VERIFIED] alias={expected_alias} | k={m.group(1)} | env={env_str or 'stock'} | "
        f"VRAM={load_mem['vram_used_mib']}/{load_mem['vram_total_mib']} MiB | "
        f"RAM={load_mem['ram_used_mb']} MB (avail {load_mem['ram_avail_mb']} MB) | "
        f"VmSwap={load_mem['llama_vmswap_kb']} kB | sys_swap_delta={delta:+d} MB",
        flush=True,
    )
    return {"before": before_mem, "after_load": load_mem}


def chat(messages, max_tokens=8192, temperature=0.0, timeout=360):
    payload = json.dumps({"messages": messages, "max_tokens": max_tokens, "temperature": temperature, "seed": 42})
    t0 = time.time()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    conn.request("POST", "/v1/chat/completions", body=payload, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8", errors="replace")
    dt = time.time() - t0
    conn.close()
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}: {raw[:300]}")
    data = json.loads(raw)
    msg = data["choices"][0]["message"]
    return msg.get("content") or "", data.get("timings", {}), dt


def extract_code(text: str) -> str:
    m = re.search(r"```(?:python)?\r?\n(.*?)```", text, re.DOTALL)
    return m.group(1) if m else text.strip()


def run_suite(label: str, mem_info: dict, audit_only: bool = False):
    print(f"\n================ {label} ================", flush=True)
    results = []
    coding_list = CODING_TASKS[:1] if audit_only else CODING_TASKS
    json_list = [] if audit_only else TOOL_JSON_TASKS

    for t in coding_list:
        content, timings, dt = chat([
            {"role": "system", "content": "You are an expert Python engineer. Output only clean, bug-free Python code."},
            {"role": "user", "content": t["prompt"]},
        ])
        code = extract_code(content)
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
            tf.write(code + "\n\n" + t["tests"])
            path = tf.name
        try:
            proc = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=15)
            passed = proc.returncode == 0
            err = (proc.stderr or proc.stdout).strip().splitlines()[-1] if not passed else ""
        finally:
            os.unlink(path)
        r = {"name": t["name"], "passed": passed, "tokens": timings.get("predicted_n", 0), "tg": timings.get("predicted_per_second", 0.0), "wall_s": dt, "err": err[:100]}
        results.append(r)
        print(f"  [{'PASS' if passed else 'FAIL'}] {r['name']:24s} | tok={r['tokens']:4d} | tg={r['tg']:5.1f} t/s | wall={r['wall_s']:5.1f}s {r['err']}", flush=True)

    for t in json_list:
        content, timings, dt = chat([
            {"role": "system", "content": "Output strict valid JSON only. No markdown, no extra text."},
            {"role": "user", "content": t["prompt"]},
        ], max_tokens=6144)
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.DOTALL).strip()
        passed, err = False, ""
        try:
            obj = json.loads(raw)
            passed = bool(t["check"](obj))
            if not passed:
                err = "schema mismatch"
        except Exception as e:
            err = str(e)[:80]
        r = {"name": t["name"], "passed": passed, "tokens": timings.get("predicted_n", 0), "tg": timings.get("predicted_per_second", 0.0), "wall_s": dt, "err": err}
        results.append(r)
        print(f"  [{'PASS' if passed else 'FAIL'}] {r['name']:24s} | tok={r['tokens']:4d} | tg={r['tg']:5.1f} t/s | wall={r['wall_s']:5.1f}s {r['err']}", flush=True)

    after_mem = measure_aibox_mem()
    sys_swap_delta = after_mem["sys_swap_mb"] - mem_info["before"]["sys_swap_mb"]
    swap_ok = (after_mem["llama_vmswap_kb"] == 0) and (sys_swap_delta <= 0)
    summary = {
        "label": label,
        "pass": sum(1 for r in results if r["passed"]),
        "total": len(results),
        "tokens": sum(r["tokens"] for r in results),
        "avg_tg": sum(r["tg"] for r in results) / len(results),
        "wall_s": sum(r["wall_s"] for r in results),
        "vram_used_mib": after_mem["vram_used_mib"],
        "ram_used_mb": after_mem["ram_used_mb"],
        "ram_avail_mb": after_mem["ram_avail_mb"],
        "llama_vmswap_kb": after_mem["llama_vmswap_kb"],
        "sys_swap_before_mb": mem_info["before"]["sys_swap_mb"],
        "sys_swap_after_mb": after_mem["sys_swap_mb"],
        "sys_swap_delta_mb": sys_swap_delta,
        "swap_ok": swap_ok,
        "results": results,
    }
    swap_tag = "ZERO-SWAP PASS" if swap_ok else f"SWAP FAIL (VmSwap={after_mem['llama_vmswap_kb']} kB, delta={sys_swap_delta:+d} MB)"
    print(
        f"  SUMMARY ({label}): {summary['pass']}/{summary['total']} | tok={summary['tokens']} | "
        f"avg_tg={summary['avg_tg']:.1f} t/s | wall={summary['wall_s']:.1f}s | {swap_tag}",
        flush=True,
    )
    return summary


def restore_inkling_watchdog():
    print("\n>>> Restoring Inkling-2-Mini watchdog loop on aibox...", flush=True)
    stop_aibox_servers()
    restore_cmd = (
        f"nohup bash -c 'while true; do {REMOTE_HOME}/bin/start_inkling2.sh >> /tmp/inkling2.log 2>&1; "
        "echo \"[$(date)] llama-server exited ($?), restarting in 5s...\" >> /tmp/inkling2.log; sleep 5; done' "
        ">/dev/null 2>&1 < /dev/null &"
    )
    subprocess.run(["ssh", AIBOX_SSH, restore_cmd], check=False)


def install_start_flint_script():
    script = (
        "#!/bin/bash\n"
        "# Standby Flint-v1.1 on aibox: Unsloth UD-IQ3_XXS (51.9 tok/s, 128K ctx, 0 swap)\n"
        "set -euo pipefail\n"
        "pkill -x llama-server 2>/dev/null || true\n"
        "sleep 1\n"
        f"exec {QWEN4_BIN} \\\n"
        "  -hf unsloth/flint-v1.1-GGUF:UD-IQ3_XXS \\\n"
        f"  --alias {FLINT_ALIAS} \\\n"
        "  --host 0.0.0.0 --port 8080 \\\n"
        "  -np 1 -c 131072 -fa on -ctk q8_0 -ctv q8_0 -t 4 \\\n"
        "  -fit off -ngl 99 -ncmoe 24 --moe-cache-mib 1024 \\\n"
        "  --load-mode none --jinja --reasoning-budget 4096 \\\n"
        "  --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0\n"
    )
    subprocess.run(
        ["ssh", AIBOX_SSH, f"cat > {REMOTE_HOME}/bin/start_flint.sh && chmod +x {REMOTE_HOME}/bin/start_flint.sh"],
        input=script, text=True, check=True,
    )
    print(f">>> Installed {REMOTE_HOME}/bin/start_flint.sh on aibox", flush=True)


def run_repo_verify(label: str, mem_info: dict, graph: str = ""):
    print(f"\n================ REPO PYTEST ({label}) [graph={graph or 'none'}] ================", flush=True)
    target = f"/tmp/test_repo_{label}.py"
    if os.path.exists(target):
        os.unlink(target)
    try:
        cmd = [
            sys.executable,
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "aibox_verify.py"),
            "--target", target,
            "--verify", f"/opt/homebrew/bin/pytest -v {target}",
            "--pythonpath", BENCH_REPO,
            "--max-turns", "2",
            "--task", "Write 10 thorough pytest unit tests for SelfImprovingKellyEngine (__init__, reset_circuit_breaker, get_track_record_metrics, compute_adaptive_size) covering edge cases, bounds, Kelly sizing, bankroll/drawdown guards, and state updates in self_improving_kelly.py.",
        ]
        if graph:
            cmd.extend(["--graph", graph])
        else:
            cmd.extend(["--context", os.path.join(BENCH_REPO, "module.py")])
        proc = subprocess.run(cmd, check=False)
        after_mem = measure_aibox_mem()
        sys_swap_delta = after_mem["sys_swap_mb"] - mem_info["before"]["sys_swap_mb"]
        swap_ok = (after_mem["llama_vmswap_kb"] == 0) and (sys_swap_delta <= 0)
        print(
            f"  [REPO {label}] rc={proc.returncode} | VRAM={after_mem['vram_used_mib']}/{after_mem['vram_total_mib']} MiB | "
            f"RAM={after_mem['ram_used_mb']} MB (avail {after_mem['ram_avail_mb']} MB) | "
            f"VmSwap={after_mem['llama_vmswap_kb']} kB | sys_swap_delta={sys_swap_delta:+d} MB | "
            f"{'ZERO-SWAP PASS' if swap_ok else 'SWAP FAIL'}",
            flush=True,
        )
        return proc.returncode
    finally:
        if os.path.exists(target):
            os.unlink(target)


def run_repo_edit_verify(label: str, mem_info: dict):
    print(f"\n================ REPO EDIT-MODE PYTEST ({label}) [graph=repo] ================", flush=True)
    src_path = os.path.join(BENCH_REPO, "tests/test_suite.py")
    target = f"/tmp/test_edit_b16_d3_d4_{label}.py"
    with open(src_path, "r", encoding="utf-8") as f:
        broken = f.read()
    # Inject 3 cross-module bugs (ledger_presenter, ws_hot_loop, microstructure_surveillance)
    broken = broken.replace('format_adaptive_pnl(-0.0003), "-$0.0003"', 'format_adaptive_pnl(-0.0003), "$-0.0003"', 1)
    broken = broken.replace("self.assertEqual(metrics.quote_pulls, 1)", "self.assertEqual(metrics.quote_pulls, 2)", 1)
    broken = broken.replace('self.assertTrue(ratio["spoof_alert"])', 'self.assertFalse(ratio["spoof_alert"])', 1)
    with open(target, "w", encoding="utf-8") as f:
        f.write(broken)
    try:
        cmd = [
            sys.executable,
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "aibox_verify.py"),
            "--target", target,
            "--graph", os.environ.get("BENCH_GRAPH", "sample_repo"),
            "--verify", f"/opt/homebrew/bin/pytest -v {target}",
            "--cwd", BENCH_REPO,
            "--pythonpath", BENCH_REPO,
            "--max-turns", "2",
            "--max-tokens", "12288",
            "--task", "Fix the 3 failing cross-module assertions in this test file so all tests pass against ledger_presenter, ws_hot_loop, and microstructure_surveillance.",
        ]
        proc = subprocess.run(cmd, check=False)
        after_mem = measure_aibox_mem()
        sys_swap_delta = after_mem["sys_swap_mb"] - mem_info["before"]["sys_swap_mb"]
        swap_ok = (after_mem["llama_vmswap_kb"] == 0) and (sys_swap_delta <= 0)
        print(
            f"  [REPO-EDIT {label}] rc={proc.returncode} | VRAM={after_mem['vram_used_mib']}/{after_mem['vram_total_mib']} MiB | "
            f"RAM={after_mem['ram_used_mb']} MB (avail {after_mem['ram_avail_mb']} MB) | "
            f"VmSwap={after_mem['llama_vmswap_kb']} kB | sys_swap_delta={sys_swap_delta:+d} MB | "
            f"{'ZERO-SWAP PASS' if swap_ok else 'SWAP FAIL'}",
            flush=True,
        )
        return proc.returncode
    finally:
        if os.path.exists(target):
            os.unlink(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--configs", nargs="+", default=["inkling_k8_stock", "inkling_k16_eq4", "qwen4_k8_stock", "qwen4_k16_eq4", "flint_k6_stock", "flint_k12_eq4"], choices=list(CONFIGS.keys()))
    parser.add_argument("--swap-audit", action="store_true", help="Run 1 real inference prompt per config to verify VRAM, VmSwap, and system swap delta under load")
    parser.add_argument("--repo-verify", action="store_true", help="Run the 10-test repo pytest + SEARCH/REPLACE verifier loop on selected configs")
    parser.add_argument("--repo-edit-verify", action="store_true", help="Run multi-file edit-mode repo pytest with --graph on selected configs")
    parser.add_argument("--install-start-flint", action="store_true", help="Install start_flint.sh on remote AI host")
    parser.add_argument("--no-restore", action="store_true")
    parser.add_argument("--out", default="/tmp/bench_moe_eq4_summary.json")
    args = parser.parse_args()

    if args.install_start_flint:
        install_start_flint_script()

    all_summaries = []
    try:
        for cfg in args.configs:
            print(f"\n>>> Starting {cfg} on aibox...", flush=True)
            mem_info = start_config(cfg)
            if args.repo_edit_verify:
                run_repo_edit_verify(cfg, mem_info)
            elif args.repo_verify:
                run_repo_verify(cfg, mem_info)
            else:
                all_summaries.append(run_suite(cfg, mem_info, audit_only=args.swap_audit))
                with open(args.out, "w") as f:
                    json.dump(all_summaries, f, indent=2)
    finally:
        if not args.no_restore:
            restore_inkling_watchdog()

    if all_summaries:
        print("\n| Config | Pass | VRAM (MiB) | RAM Used / Avail | llama VmSwap | Sys Swap Delta | Zero-Swap |")
        print("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
        for s in all_summaries:
            print(
                f"| `{s['label']}` | {s['pass']}/{s['total']} | {s['vram_used_mib']} | "
                f"{s['ram_used_mb']} / {s['ram_avail_mb']} MB | {s['llama_vmswap_kb']} kB | "
                f"{s['sys_swap_delta_mb']:+d} MB | {'PASS' if s['swap_ok'] else 'FAIL'} |"
            )
        print(f"\nFull JSON saved to {args.out}")


if __name__ == "__main__":
    main()
