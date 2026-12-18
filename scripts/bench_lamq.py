#!/usr/bin/env python3
"""Run 3-bug repo edit-mode + 4-coding/2-JSON suite against a running lamq server on 127.0.0.1:PORT."""

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bench_moe_eq4 import CODING_TASKS, TOOL_JSON_TASKS, extract_code


def chat(host: str, port: int, model: str, messages, max_tokens=4096, temperature=0.0, timeout=300):
    body = {"messages": messages, "max_tokens": max_tokens, "temperature": temperature, "seed": 42}
    if model:
        body["model"] = model
    t0 = time.time()
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    conn.request("POST", "/v1/chat/completions", body=json.dumps(body), headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8", errors="replace")
    dt = time.time() - t0
    conn.close()
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}: {raw[:300]}")
    data = json.loads(raw)
    msg = data["choices"][0]["message"]
    usage = data.get("usage", {})
    timings = data.get("timings", {})
    tok = timings.get("predicted_n") or usage.get("completion_tokens", 0)
    tps = timings.get("predicted_per_second") or (tok / dt if dt > 0 else 0.0)
    return msg.get("content") or "", tok, tps, dt


def run_suite(host: str, port: int, model: str, label: str):
    print(f"\n================ CODING+JSON SUITE ({label}) ================", flush=True)
    results = []
    for t in CODING_TASKS:
        content, tok, tps, dt = chat(
            host, port, model,
            [
                {"role": "system", "content": "You are an expert Python engineer. Output only clean, bug-free Python code."},
                {"role": "user", "content": t["prompt"]},
            ],
            max_tokens=4096,
        )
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
        results.append({"name": t["name"], "passed": passed, "tokens": tok, "tps": tps, "wall_s": dt})
        print(f"  [{'PASS' if passed else 'FAIL'}] {t['name']:24s} | tok={tok:4d} | tps={tps:5.1f} t/s | wall={dt:5.1f}s {err[:80]}", flush=True)

    for t in TOOL_JSON_TASKS:
        content, tok, tps, dt = chat(
            host, port, model,
            [
                {"role": "system", "content": "Output strict valid JSON only. No markdown, no extra text."},
                {"role": "user", "content": t["prompt"]},
            ],
            max_tokens=2048,
        )
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.DOTALL).strip()
        passed, err = False, ""
        try:
            obj = json.loads(raw)
            passed = bool(t["check"](obj))
            if not passed:
                err = "schema mismatch"
        except Exception as e:
            err = str(e)[:80]
        results.append({"name": t["name"], "passed": passed, "tokens": tok, "tps": tps, "wall_s": dt})
        print(f"  [{'PASS' if passed else 'FAIL'}] {t['name']:24s} | tok={tok:4d} | tps={tps:5.1f} t/s | wall={dt:5.1f}s {err}", flush=True)

    p = sum(1 for r in results if r["passed"])
    tot_tok = sum(r["tokens"] for r in results)
    tot_wall = sum(r["wall_s"] for r in results)
    avg_tps = sum(r["tps"] for r in results) / len(results)
    print(f"  SUITE SUMMARY ({label}): {p}/{len(results)} | tok={tot_tok} | avg_tps={avg_tps:.1f} t/s | wall={tot_wall:.1f}s", flush=True)


def run_repo_edit(host: str, port: int, model: str, label: str):
    print(f"\n================ REPO 3-BUG EDIT ({label}) ================", flush=True)
    BENCH_REPO = os.environ.get("BENCH_REPO_DIR", "./sample_repo")
    src = os.path.join(BENCH_REPO, "tests/test_suite.py")
    dst = f"/tmp/test_edit_b16_d3_d4_{label}.py"
    with open(src, "r", encoding="utf-8") as f:
        broken = f.read()
    broken = broken.replace('format_adaptive_pnl(-0.0003), "-$0.0003"', 'format_adaptive_pnl(-0.0003), "$-0.0003"', 1)
    broken = broken.replace("self.assertEqual(metrics.quote_pulls, 1)", "self.assertEqual(metrics.quote_pulls, 2)", 1)
    broken = broken.replace('self.assertTrue(ratio["spoof_alert"])', 'self.assertFalse(ratio["spoof_alert"])', 1)
    with open(dst, "w", encoding="utf-8") as f:
        f.write(broken)
    try:
        cmd = [
            sys.executable,
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "aibox_verify.py"),
            "--target", dst,
            "--graph", os.environ.get("BENCH_GRAPH", "sample_repo"),
            "--host", host,
            "--port", str(port),
            "--model", model,
            "--verify", f"/opt/homebrew/bin/pytest -v {dst}",
            "--cwd", BENCH_REPO,
            "--pythonpath", BENCH_REPO,
            "--max-turns", "2",
            "--max-tokens", "4096",
            "--task", "Fix the 3 failing cross-module assertions in this test file so all tests pass against ledger_presenter, ws_hot_loop, and microstructure_surveillance.",
        ]
        t0 = time.time()
        rc = subprocess.run(cmd, check=False).returncode
        print(f"  REPO EDIT SUMMARY ({label}): rc={rc} | wall={time.time() - t0:.1f}s", flush=True)
        return rc
    finally:
        if os.path.exists(dst):
            os.unlink(dst)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5890)
    ap.add_argument("--model", default="inkling-lamq")
    ap.add_argument("--label", required=True)
    ap.add_argument("--skip-suite", action="store_true")
    args = ap.parse_args()

    if not args.skip_suite:
        run_suite(args.host, args.port, args.model, args.label)
    run_repo_edit(args.host, args.port, args.model, args.label)
