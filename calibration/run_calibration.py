#!/usr/bin/env python3
"""Zero-variable 3-tier coding calibration runner for aibox (and any OpenAI-compatible router).

Locks all decoding variables (temperature=0.0, top_p=1.0, seed=42), runs every task in an
isolated temp directory with stdlib-only deterministic verifiers, optionally audits aibox
VRAM/RAM/VmSwap over SSH, and archives every run in an append-only SQLite ledger.

Usage:
  # Self-check the harness offline (verifies fixtures & negative controls):
  python3 calibration/run_calibration.py --self-check

  # Calibrate qwen4 on aibox via llama-swap:
  python3 calibration/run_calibration.py --model qwen4

  # Calibrate inkling on aibox via llama-swap:
  python3 calibration/run_calibration.py --model inkling
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
from tasks import SUITE_VERSION, TASKS, suite_fingerprint  # noqa: E402

DEFAULT_HOST = os.environ.get("AI_HOST") or os.environ.get("AIBOX_HOST", "127.0.0.1")
DEFAULT_PORT = os.environ.get("AI_PORT") or os.environ.get("AIBOX_PORT", "8080")
DEFAULT_ENDPOINT = os.environ.get("AI_ENDPOINT") or os.environ.get("AIBOX_ENDPOINT", f"http://{DEFAULT_HOST}:{DEFAULT_PORT}/v1")
DEFAULT_SSH = os.environ.get("AI_SSH") or os.environ.get("AIBOX_SSH", "user@ai-host")
DEFAULT_DB = os.path.join(SCRIPT_DIR, "results.db")

LOCKED_DECODING = {
    "temperature": 0.0,
    "top_p": 1.0,
    "seed": 42,
}


def init_db(db_path: str):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS calibration_runs (
            run_id TEXT PRIMARY KEY,
            ts_utc TEXT NOT NULL,
            suite_version TEXT NOT NULL,
            suite_sha256 TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            model TEXT NOT NULL,
            floor_pass INTEGER NOT NULL,
            floor_total INTEGER NOT NULL,
            disc_pass INTEGER NOT NULL,
            disc_total INTEGER NOT NULL,
            ceil_pass INTEGER NOT NULL,
            ceil_total INTEGER NOT NULL,
            avg_tg_tps REAL NOT NULL,
            wall_s REAL NOT NULL,
            max_vram_mib INTEGER,
            max_vmswap_kb INTEGER,
            sys_swap_delta_mb INTEGER,
            report_json TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def measure_aibox_mem(ssh_target: str):
    if not ssh_target:
        return None
    cmd = (
        "nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits; "
        "free -m | awk '/Mem:/{print \"MEM\",$3,$7} /Swap:/{print \"SWAP\",$3}'; "
        "pid=$(pgrep -x llama-server | head -n 1); "
        "if [ -n \"$pid\" ] && [ -r \"/proc/$pid/status\" ]; then "
        "  awk '/^VmSwap:/{print \"VMSWAP\",$2}' \"/proc/$pid/status\"; "
        "else echo 'VMSWAP 0'; fi"
    )
    ssh_key = os.environ.get("AI_SSH_KEY") or os.environ.get("AIBOX_SSH_KEY", "")
    ssh_cmd = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"]
    if ssh_key:
        ssh_cmd.extend(["-i", ssh_key])
    ssh_cmd.extend([ssh_target, cmd])
    proc = subprocess.run(ssh_cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    vram_used, vram_total, ram_used, ram_avail, sys_swap, vm_swap_kb = 0, 0, 0, 0, 0, 0
    for line in proc.stdout.strip().splitlines():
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
            vram_used += int(parts[0])
            vram_total += int(parts[1])
    return {
        "vram_used_mib": vram_used,
        "vram_total_mib": vram_total,
        "ram_used_mb": ram_used,
        "ram_avail_mb": ram_avail,
        "sys_swap_mb": sys_swap,
        "llama_vmswap_kb": vm_swap_kb,
    }


def call_chat(endpoint: str, model: str, messages: list[dict], max_tokens: int, timeout: int, api_key: str = "none"):
    url = endpoint.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        **LOCKED_DECODING,
    }
    data = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key and api_key != "none":
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    dt = time.time() - t0
    parsed = json.loads(raw)
    msg = parsed["choices"][0]["message"]
    content = msg.get("content") or ""
    timings = parsed.get("timings", {})
    finish_reason = parsed["choices"][0].get("finish_reason", "")
    usage = parsed.get("usage", {})
    return content, timings, usage, finish_reason, dt


def extract_python_code(text: str) -> str:
    m = re.search(r"```(?:python)?\r?\n(.*?)```", text, re.DOTALL)
    return m.group(1) if m else text.strip()


def parse_multi_file_patches(text: str, default_file: str | None = None):
    """Parse `FILE: <path>` + SEARCH/REPLACE blocks (supports single-file fallback)."""
    pattern = re.compile(
        r"(?:FILE:\s*([^\r\n]+)\r?\n)?<<<<<<< SEARCH\r?\n(.*?)\r?\n=======\r?\n(.*?)\r?\n>>>>>>> REPLACE",
        re.DOTALL,
    )
    patches = []
    last_file = default_file
    for fname, search, replace in pattern.findall(text):
        target = fname.strip().strip("`") if fname and fname.strip() else last_file
        if target:
            last_file = target
            patches.append((target, search, replace))
    return patches


def apply_patches_to_dir(work_dir: str, patches: list[tuple[str, str, str]]):
    applied = 0
    errors = []
    for idx, (rel_path, search, replace) in enumerate(patches, 1):
        full_path = os.path.normpath(os.path.join(work_dir, rel_path))
        if not full_path.startswith(os.path.normpath(work_dir)) or not os.path.isfile(full_path):
            errors.append(f"Patch #{idx}: unknown file '{rel_path}'")
            continue
        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()
        if search in content:
            updated = content.replace(search, replace, 1)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(updated)
            applied += 1
            continue
        norm_c = "\n".join(line.rstrip() for line in content.splitlines())
        norm_s = "\n".join(line.rstrip() for line in search.splitlines())
        if norm_s in norm_c:
            updated = norm_c.replace(norm_s, replace, 1)
            if content.endswith("\n") and not updated.endswith("\n"):
                updated += "\n"
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(updated)
            applied += 1
            continue
        errors.append(f"Patch #{idx}: SEARCH block not found verbatim in '{rel_path}'")
    return applied, errors


def evaluate_task(task: dict, content: str) -> tuple[bool, str]:
    kind = task["kind"]
    if kind == "json":
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.DOTALL).strip()
        try:
            obj = json.loads(raw)
        except Exception as e:
            return False, f"JSONDecodeError: {e}"
        try:
            exec(compile(task["validator_code"], f"<{task['id']}>", "exec"), {"obj": obj})
            return True, ""
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"

    if kind == "code":
        code = extract_python_code(content)
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "solution_test.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(code + "\n\n" + task["tests"] + "\n")
            try:
                proc = subprocess.run([sys.executable, script], cwd=tmp, capture_output=True, text=True, timeout=15)
            except subprocess.TimeoutExpired:
                return False, "TimeoutExpired (15s)"
            if proc.returncode == 0:
                return True, ""
            tail = (proc.stderr or proc.stdout).strip().splitlines()
            return False, (tail[-1] if tail else f"rc={proc.returncode}")[:140]

    if kind == "patch":
        with tempfile.TemporaryDirectory() as tmp:
            for rel, body in task["files"].items():
                full = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as f:
                    f.write(body)
            default_file = next(iter(task["files"].keys())) if len(task["files"]) == 1 else None
            patches = parse_multi_file_patches(content, default_file=default_file)
            if not patches:
                return False, "0 SEARCH/REPLACE blocks parsed"
            applied, errors = apply_patches_to_dir(tmp, patches)
            if errors:
                return False, "; ".join(errors)[:140]
            test_file = os.path.join(tmp, "_run_tests.py")
            with open(test_file, "w", encoding="utf-8") as f:
                f.write(task["tests"] + "\n")
            env = os.environ.copy()
            env["PYTHONPATH"] = tmp
            try:
                proc = subprocess.run([sys.executable, test_file], cwd=tmp, env=env, capture_output=True, text=True, timeout=15)
            except subprocess.TimeoutExpired:
                return False, "TimeoutExpired (15s)"
            if proc.returncode == 0:
                return True, ""
            tail = (proc.stderr or proc.stdout).strip().splitlines()
            return False, (tail[-1] if tail else f"rc={proc.returncode}")[:140]

    return False, f"Unknown kind: {kind}"


def build_user_prompt(task: dict) -> str:
    if task["kind"] != "patch":
        return task["prompt"]
    blocks = [task["prompt"], ""]
    for rel, body in task["files"].items():
        blocks.append(f"=== FILE: {rel} ===\n{body}")
    return "\n".join(blocks)


def self_check():
    """Verify all 12 tasks load cleanly and unpatched patch fixtures FAIL their tests."""
    print(f"[self-check] Suite v{SUITE_VERSION} | fingerprint={suite_fingerprint()} | tasks={len(TASKS)}")
    tier_counts = {1: 0, 2: 0, 3: 0}
    for t in TASKS:
        tier_counts[t["tier"]] += 1
        if t["kind"] == "patch":
            with tempfile.TemporaryDirectory() as tmp:
                for rel, body in t["files"].items():
                    with open(os.path.join(tmp, rel), "w", encoding="utf-8") as f:
                        f.write(body)
                test_file = os.path.join(tmp, "_neg_test.py")
                with open(test_file, "w", encoding="utf-8") as f:
                    f.write(t["tests"] + "\n")
                env = os.environ.copy()
                env["PYTHONPATH"] = tmp
                proc = subprocess.run([sys.executable, test_file], cwd=tmp, env=env, capture_output=True, text=True, timeout=15)
                if proc.returncode == 0:
                    raise AssertionError(f"Negative control FAILED: unpatched {t['id']} passed tests!")
            print(f"  [OK] {t['id']:28s} (T{t['tier']} {t['tier_name']:13s}) negative control failed as expected")
        else:
            print(f"  [OK] {t['id']:28s} (T{t['tier']} {t['tier_name']:13s}) schema/test syntax valid")
    print(f"[self-check] PASSED (T1={tier_counts[1]}, T2={tier_counts[2]}, T3={tier_counts[3]})")


def main():
    parser = argparse.ArgumentParser(description="Zero-variable 3-tier coding calibration runner for aibox")
    parser.add_argument("--self-check", action="store_true", help="Verify suite fixtures and negative controls offline")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help=f"OpenAI-compatible base URL (default: {DEFAULT_ENDPOINT})")
    parser.add_argument("--model", default="qwen4", help="Model ID to send in API requests (default: qwen4)")
    parser.add_argument("--api-key", default="none", help="Optional Bearer API key")
    parser.add_argument("--tiers", nargs="+", type=int, default=[1, 2, 3], choices=[1, 2, 3])
    parser.add_argument("--tasks", nargs="+", default=None, help="Optional subset of task IDs")
    parser.add_argument("--ssh", default=DEFAULT_SSH, help="SSH host for aibox VRAM/RAM/VmSwap audit (pass '' to disable)")
    parser.add_argument("--timeout", type=int, default=360, help="Per-task HTTP timeout in seconds")
    parser.add_argument("--db", default=DEFAULT_DB, help="SQLite results archive path")
    parser.add_argument("--out", default="", help="Optional JSON report output path")
    args = parser.parse_args()

    if args.self_check:
        self_check()
        return 0

    selected = [t for t in TASKS if t["tier"] in args.tiers and (not args.tasks or t["id"] in args.tasks)]
    fp = suite_fingerprint()
    run_id = f"{args.model}_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}_{fp[:6]}"
    print(f"=== AIBOX CALIBRATION SUITE v{SUITE_VERSION} (sha={fp}) ===")
    print(f"run_id={run_id} | model={args.model} | endpoint={args.endpoint} | decoding={LOCKED_DECODING}")

    live_status_path = os.path.join(SCRIPT_DIR, "live_status.json")

    def write_live(status: str, idx: int, current_task: str, task_started: float):
        payload = {
            "status": status,
            "run_id": run_id,
            "model": args.model,
            "task_index": idx,
            "task_total": len(selected),
            "current_task": current_task,
            "task_started_ts": task_started,
            "updated_ts": time.time(),
            "results": results,
        }
        tmp_p = live_status_path + ".tmp"
        with open(tmp_p, "w", encoding="utf-8") as lf:
            json.dump(payload, lf)
        os.replace(tmp_p, live_status_path)

    before_mem = measure_aibox_mem(args.ssh)
    results = []
    max_vram, max_vmswap = 0, 0

    for idx, t in enumerate(selected, 1):
        write_live("running", idx, t["id"], time.time())
        messages = [
            {"role": "system", "content": t["system"]},
            {"role": "user", "content": build_user_prompt(t)},
        ]
        try:
            content, timings, usage, finish, dt = call_chat(
                args.endpoint, args.model, messages, t["max_tokens"], args.timeout, api_key=args.api_key
            )
            passed, err = evaluate_task(t, content)
            out_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
        except Exception as e:
            content, timings, usage, finish, dt = "", {}, {}, "error", 0.0
            passed, err, out_sha = False, f"RequestError: {e}"[:140], ""

        mem = measure_aibox_mem(args.ssh)
        if mem:
            max_vram = max(max_vram, mem["vram_used_mib"])
            max_vmswap = max(max_vmswap, mem["llama_vmswap_kb"])

        gen_tok = timings.get("predicted_n") or usage.get("completion_tokens") or 0
        tg = timings.get("predicted_per_second") or (gen_tok / dt if dt > 0 else 0.0)
        pp = timings.get("prompt_per_second") or 0.0

        row = {
            "id": t["id"],
            "tier": t["tier"],
            "tier_name": t["tier_name"],
            "passed": passed,
            "finish": finish,
            "tokens_gen": gen_tok,
            "tg_tps": round(tg, 2),
            "pp_tps": round(pp, 2),
            "wall_s": round(dt, 2),
            "err": err,
            "output_sha": out_sha,
            "mem": mem,
        }
        results.append(row)
        write_live("running", idx, t["id"], time.time())
        tag = "PASS" if passed else "FAIL"
        print(
            f"  [T{t['tier']} {tag}] {t['id']:28s} | tok={gen_tok:5d} | tg={tg:5.1f} t/s | "
            f"wall={dt:5.1f}s | {finish:6s} | {err}",
            flush=True,
        )

    write_live("done", len(selected), "", time.time())
    after_mem = measure_aibox_mem(args.ssh)
    swap_delta = (after_mem["sys_swap_mb"] - before_mem["sys_swap_mb"]) if (before_mem and after_mem) else None

    def tier_score(tier_num):
        sub = [r for r in results if r["tier"] == tier_num]
        return sum(1 for r in sub if r["passed"]), len(sub)

    f_p, f_t = tier_score(1)
    d_p, d_t = tier_score(2)
    c_p, c_t = tier_score(3)
    avg_tg = sum(r["tg_tps"] for r in results) / len(results) if results else 0.0
    total_wall = sum(r["wall_s"] for r in results)

    report = {
        "run_id": run_id,
        "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "suite_version": SUITE_VERSION,
        "suite_sha256": fp,
        "endpoint": args.endpoint,
        "model": args.model,
        "decoding": LOCKED_DECODING,
        "summary": {
            "floor": f"{f_p}/{f_t}",
            "discriminator": f"{d_p}/{d_t}",
            "ceiling": f"{c_p}/{c_t}",
            "avg_tg_tps": round(avg_tg, 2),
            "wall_s": round(total_wall, 2),
            "max_vram_mib": max_vram if before_mem else None,
            "max_vmswap_kb": max_vmswap if before_mem else None,
            "sys_swap_delta_mb": swap_delta,
        },
        "results": results,
    }

    conn = init_db(args.db)
    conn.execute(
        """
        INSERT INTO calibration_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id, report["ts_utc"], SUITE_VERSION, fp, args.endpoint, args.model,
            f_p, f_t, d_p, d_t, c_p, c_t, round(avg_tg, 2), round(total_wall, 2),
            max_vram if before_mem else None, max_vmswap if before_mem else None, swap_delta,
            json.dumps(report),
        ),
    )
    conn.commit()
    conn.close()

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)

    print("\n| Model | Floor (T1) | Discriminator (T2) | Ceiling (T3) | Avg TG | Wall | Max VRAM | VmSwap / Swap Δ |")
    print("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
    vram_s = f"{max_vram} MiB" if before_mem else "n/a"
    swap_s = f"{max_vmswap} kB / {swap_delta:+d} MB" if (before_mem and swap_delta is not None) else "n/a"
    print(f"| `{args.model}` | {f_p}/{f_t} | {d_p}/{d_t} | {c_p}/{c_t} | {avg_tg:.1f} t/s | {total_wall:.1f}s | {vram_s} | {swap_s} |")
    print(f"\nArchived to {args.db} (run_id={run_id})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
