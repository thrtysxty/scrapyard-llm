#!/usr/bin/env python3
"""Apples-to-apples benchmark runner for Qwythos-9B-v2 on aibox.

Reuses the exact CODING_TASKS, TOOL_JSON_TASKS, memory/swap auditor, and
repo greenfield + edit-mode pytest verifier loops from bench_moe_eq4.py
so results are directly comparable to Qwen4-35B-A3B and Inkling-2-Mini.

Cleanly stops llama-swap.service before benchmarking and restarts it on exit.
"""

import argparse
import http.client
import json
import os
import subprocess
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
import bench_moe_eq4 as b  # noqa: E402

REMOTE_HOME = os.environ.get("AI_REMOTE_HOME", "/home/user")
LLAMA_BIN = f"{REMOTE_HOME}/llama.cpp/build/bin/llama-server"
QWYTHOS_ALIAS = "empero-ai/Qwythos-9B-v2-MTP-Q6_K"

QWYTHOS_BASE = (
    f"{LLAMA_BIN} -lv 4 -hf empero-ai/Qwythos-9B-v2-GGUF:MTP-Q6_K "
    f"--alias {QWYTHOS_ALIAS} --host 0.0.0.0 --port 8080 "
    "-np 1 -c 131072 -fa on -ctk q8_0 -ctv q8_0 -t 4 "
    "-fit off -ngl 99 --load-mode none --jinja "
    "--reasoning-budget 4096 --temp 0.6 --top-p 0.95 --top-k 20 --repeat-penalty 1.05"
)

CONFIGS = {
    "qwythos9b_v2_q6k_stock": QWYTHOS_BASE,
    "qwythos9b_v2_q6k_mtp": QWYTHOS_BASE + " --spec-type draft-mtp --spec-draft-n-max 6",
}


def stop_llama_swap():
    cmd = (
        "systemctl --user stop llama-swap.service 2>/dev/null || true; "
        "pkill -x llama-swap 2>/dev/null || true; "
        "pkill -x llama-server 2>/dev/null || true; "
        "for i in $(seq 1 20); do "
        "  if ! pgrep -x llama-server >/dev/null && ! pgrep -x llama-swap >/dev/null && ! ss -tln | grep -q ':8080 '; then exit 0; fi; "
        "  sleep 0.5; "
        "done; "
        "pkill -9 -x llama-server 2>/dev/null || true; sleep 1"
    )
    subprocess.run(["ssh", b.AIBOX_SSH, cmd], check=True)


def restore_llama_swap():
    print("\n>>> Restoring llama-swap.service on aibox...", flush=True)
    stop_llama_swap()
    subprocess.run(
        ["ssh", b.AIBOX_SSH, "systemctl --user start llama-swap.service && systemctl --user is-active llama-swap.service"],
        check=False,
    )


def start_qwythos(name: str):
    cmd = CONFIGS[name]
    stop_llama_swap()
    before_mem = b.measure_aibox_mem()
    log_path = f"/tmp/llama_bench_{name}.log"
    remote = f"rm -f {log_path}; nohup {cmd} > {log_path} 2>&1 < /dev/null &"
    subprocess.run(["ssh", b.AIBOX_SSH, remote], check=True)

    healthy = False
    for _ in range(900):
        try:
            conn = http.client.HTTPConnection(b.HOST, b.PORT, timeout=3)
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
        tail = subprocess.run(["ssh", b.AIBOX_SSH, f"tail -n 40 {log_path}"], capture_output=True, text=True)
        raise RuntimeError(f"llama-server did not become healthy for {name}:\n{tail.stdout}")

    conn = http.client.HTTPConnection(b.HOST, b.PORT, timeout=5)
    conn.request("GET", "/v1/models")
    r = conn.getresponse()
    models_raw = r.read().decode("utf-8", errors="replace")
    conn.close()
    if QWYTHOS_ALIAS not in models_raw:
        raise RuntimeError(f"Model alias mismatch for {name}: expected {QWYTHOS_ALIAS}, got {models_raw[:300]}")

    load_mem = b.measure_aibox_mem()
    delta = load_mem["sys_swap_mb"] - before_mem["sys_swap_mb"]
    print(
        f"  [VERIFIED] alias={QWYTHOS_ALIAS} | config={name} | "
        f"VRAM={load_mem['vram_used_mib']}/{load_mem['vram_total_mib']} MiB | "
        f"RAM={load_mem['ram_used_mb']} MB (avail {load_mem['ram_avail_mb']} MB) | "
        f"VmSwap={load_mem['llama_vmswap_kb']} kB | sys_swap_delta={delta:+d} MB",
        flush=True,
    )
    return {"before": before_mem, "after_load": load_mem}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--configs", nargs="+", default=["qwythos9b_v2_q6k_mtp", "qwythos9b_v2_q6k_stock"], choices=list(CONFIGS.keys()))
    parser.add_argument("--repo-verify", action="store_true")
    parser.add_argument("--repo-edit-verify", action="store_true")
    parser.add_argument("--all", action="store_true", help="Run core 6-task suite + repo greenfield + edit-mode on first config")
    parser.add_argument("--no-restore", action="store_true")
    parser.add_argument("--out", default="/tmp/bench_qwythos_summary.json")
    args = parser.parse_args()

    all_summaries = []
    try:
        for idx, cfg in enumerate(args.configs):
            print(f"\n>>> Starting {cfg} on aibox...", flush=True)
            mem_info = start_qwythos(cfg)
            if args.all:
                s = b.run_suite(cfg, mem_info, audit_only=False)
                if idx == 0:
                    s["repo_greenfield_rc"] = b.run_repo_verify(cfg, mem_info)
                    s["repo_edit_rc"] = b.run_repo_edit_verify(cfg, mem_info)
                all_summaries.append(s)
                with open(args.out, "w") as f:
                    json.dump(all_summaries, f, indent=2)
            elif args.repo_edit_verify:
                b.run_repo_edit_verify(cfg, mem_info)
            elif args.repo_verify:
                b.run_repo_verify(cfg, mem_info)
            else:
                all_summaries.append(b.run_suite(cfg, mem_info, audit_only=False))
                with open(args.out, "w") as f:
                    json.dump(all_summaries, f, indent=2)
    finally:
        if not args.no_restore:
            restore_llama_swap()

    if all_summaries:
        print("\n| Config | Pass | Avg TG (t/s) | Wall (s) | VRAM (MiB) | RAM Used / Avail | llama VmSwap | Sys Swap Delta | Zero-Swap |")
        print("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for s in all_summaries:
            print(
                f"| `{s['label']}` | {s['pass']}/{s['total']} | {s['avg_tg']:.1f} | {s['wall_s']:.1f} | {s['vram_used_mib']} | "
                f"{s['ram_used_mb']} / {s['ram_avail_mb']} MB | {s['llama_vmswap_kb']} kB | "
                f"{s['sys_swap_delta_mb']:+d} MB | {'PASS' if s['swap_ok'] else 'FAIL'} |"
            )
        print(f"\nFull JSON saved to {args.out}")


if __name__ == "__main__":
    main()
