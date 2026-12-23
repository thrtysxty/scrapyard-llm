#!/usr/bin/env python3
"""Live terminal monitor for the aibox 12GB VRAM / 16GB RAM hardware wall + calibration loop."""

import argparse
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(SCRIPT_DIR, "results.db")
LIVE_PATH = os.path.join(SCRIPT_DIR, "live_status.json")
AIBOX_HOST = os.environ.get("AIBOX_HOST", "192.168.1.52")
AIBOX_PORT = int(os.environ.get("AIBOX_PORT", "8080"))
AIBOX_SSH = os.environ.get("AIBOX_SSH", "aibox")


def bar(used: float, total: float, width: int = 24) -> str:
    if total <= 0:
        return "[" + "-" * width + "]"
    pct = max(0.0, min(1.0, used / total))
    fill = int(round(pct * width))
    return "[" + "#" * fill + "." * (width - fill) + f"] {pct*100:5.1f}%"


def fetch_aibox_hw() -> dict:
    scheme = "http"
    cmd = (
        "nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw "
        "--format=csv,noheader,nounits; "
        "free -m | awk '/Mem:/{print \"MEM\",$2,$3,$7} /Swap:/{print \"SWAP\",$2,$3}'; "
        "pid=$(pgrep -n -x llama-server); "
        "if [ -n \"$pid\" ] && [ -r \"/proc/$pid/status\" ]; then "
        "  vms=$(awk '/^VmSwap:/{print $2}' /proc/$pid/status); "
        "  rss=$(awk '/^VmRSS:/{print $2}' /proc/$pid/status); "
        "  alias=$(tr '\\0' '\\n' < /proc/$pid/cmdline | awk '/^--alias$/{getline; print; exit}'); "
        "  port=$(tr '\\0' '\\n' < /proc/$pid/cmdline | awk '/^--port$/{getline; print; exit}'); "
        "  echo \"LLAMA $pid ${vms:-0} ${rss:-0} ${alias:-unknown} ${port:-0}\"; "
        "  if [ -n \"$port\" ] && [ \"$port\" != \"0\" ]; then "
        f"    slots=$(curl -sf --max-time 1 \"{scheme}://127.0.0.1:${{port}}/slots\" 2>/dev/null || true); "
        "    [ -n \"$slots\" ] && echo \"SLOTS $slots\"; "
        "  fi; "
        "else echo 'LLAMA 0 0 0 idle 0'; fi"
    )
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", AIBOX_SSH, cmd],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return {"error": (proc.stderr or "ssh failed").strip()}

    out = {}
    for line in proc.stdout.strip().splitlines():
        if line.startswith("MEM "):
            _, tot, used, avail = line.split()
            out["ram_total_mb"], out["ram_used_mb"], out["ram_avail_mb"] = int(tot), int(used), int(avail)
        elif line.startswith("SWAP "):
            _, tot, used = line.split()
            out["swap_total_mb"], out["swap_used_mb"] = int(tot), int(used)
        elif line.startswith("LLAMA "):
            parts = line.split(maxsplit=5)
            out["llama_pid"] = int(parts[1])
            out["llama_vmswap_kb"] = int(parts[2])
            out["llama_rss_mb"] = int(parts[3]) // 1024
            out["llama_alias"] = parts[4] if len(parts) > 4 else "unknown"
            out["llama_port"] = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else 0
        elif line.startswith("SLOTS "):
            try:
                out["slots"] = json.loads(line[6:])
            except Exception:
                pass
        elif "," in line:
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 6:
                out["gpu_name"] = parts[0]
                out["vram_used_mib"] = float(parts[1])
                out["vram_total_mib"] = float(parts[2])
                out["gpu_util"] = float(parts[3])
                out["gpu_temp"] = float(parts[4])
                out["gpu_power"] = parts[5]
    return out


def fetch_llama_swap_models() -> list[tuple[str, str]]:
    try:
        conn = http.client.HTTPConnection(AIBOX_HOST, AIBOX_PORT, timeout=3)
        conn.request("GET", "/v1/models")
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        if resp.status != 200:
            return []
        data = json.loads(raw).get("data", [])
        return [(m.get("id", "?"), (m.get("status") or {}).get("value", "?")) for m in data]
    except Exception:
        return []


def fetch_noetherd_health() -> str:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 9100, timeout=1.5)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        if resp.status == 200:
            j = json.loads(raw)
            return f"ok ({j.get('routes_healthy')}/{j.get('routes_total')} routes healthy)"
        return f"HTTP {resp.status}"
    except Exception:
        return "not running on 127.0.0.1:9100"


def fetch_live_loop() -> dict | None:
    if not os.path.exists(LIVE_PATH):
        return None
    try:
        with open(LIVE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def fetch_leaderboard() -> list[tuple]:
    if not os.path.exists(DB_PATH):
        return []
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        """
        SELECT model, floor_pass, floor_total, disc_pass, disc_total, ceil_pass, ceil_total,
               avg_tg_tps, wall_s, max_vram_mib, max_vmswap_kb, sys_swap_delta_mb, ts_utc
        FROM calibration_runs
        ORDER BY (floor_pass + disc_pass + ceil_pass) DESC, wall_s ASC
        """
    ).fetchall()
    conn.close()
    return rows


def render(clear: bool = True) -> str:
    hw = fetch_aibox_hw()
    models = fetch_llama_swap_models()
    noether = fetch_noetherd_health()
    live = fetch_live_loop()
    rows = fetch_leaderboard()

    lines = []
    if clear:
        lines.append("\033[2J\033[H")
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    lines.append(f"=== AIBOX HARDWARE WALL & CALIBRATION MONITOR ===  {ts}")
    lines.append(f"noetherd : {noether}")
    if "error" in hw:
        lines.append(f"aibox    : SSH ERROR ({hw['error']})")
    else:
        vram_u, vram_t = hw.get("vram_used_mib", 0), hw.get("vram_total_mib", 12288)
        ram_u, ram_t = hw.get("ram_used_mb", 0), hw.get("ram_total_mb", 16000)
        sw_u, sw_t = hw.get("swap_used_mb", 0), hw.get("swap_total_mb", 0)
        lines.append(
            f"GPU      : {hw.get('gpu_name','RTX 3060')} | util {hw.get('gpu_util',0):3.0f}% | "
            f"{hw.get('gpu_temp',0):.0f}C | {hw.get('gpu_power','?')}W"
        )
        lines.append(f"VRAM     : {bar(vram_u, vram_t)}  {vram_u:6.0f} / {vram_t:.0f} MiB")
        lines.append(f"RAM      : {bar(ram_u, ram_t)}  {ram_u:6d} / {ram_t} MB  (avail {hw.get('ram_avail_mb',0)} MB)")
        lines.append(f"SysSwap  : {bar(sw_u, sw_t)}  {sw_u:6d} / {sw_t} MB")
        pid = hw.get("llama_pid", 0)
        if pid:
            slot_info = ""
            slots = hw.get("slots") or []
            if slots and isinstance(slots, list):
                s0 = slots[0]
                if s0.get("is_processing"):
                    nt = s0.get("next_token") or [{}]
                    n_dec = nt[0].get("n_decoded", "?") if isinstance(nt, list) and nt else "?"
                    n_rem = nt[0].get("n_remain", "?") if isinstance(nt, list) and nt else "?"
                    slot_info = f" | BUSY decoded={n_dec} remain={n_rem}"
                else:
                    slot_info = " | slot=idle"
            lines.append(
                f"llama    : PID {pid} | alias={hw.get('llama_alias')} | "
                f"RSS={hw.get('llama_rss_mb',0)} MB | VmSwap={hw.get('llama_vmswap_kb',0)} kB{slot_info}"
            )
        else:
            lines.append("llama    : idle (no llama-server process loaded)")

    if models:
        m_str = ", ".join(f"{mid} [{st}]" for mid, st in models)
        lines.append(f"slots    : {m_str}")

    lines.append("")
    if live:
        st = live.get("status", "?")
        done_rows = live.get("results") or []
        passed = sum(1 for r in done_rows if r.get("passed"))
        tot = live.get("task_total", 12)
        idx = live.get("task_index", len(done_rows))
        cur = live.get("current_task", "")
        elapsed = max(0.0, time.time() - float(live.get("task_started_ts", time.time())))
        lines.append(
            f"ACTIVE LOOP : {live.get('model')} [{st.upper()}]  "
            f"{bar(len(done_rows), tot, 18)}  {len(done_rows)}/{tot} done ({passed} pass)"
        )
        if st == "running" and cur:
            lines.append(f"CURRENT TASK: #{idx}/{tot} {cur}  (elapsed {elapsed:.0f}s)")
        for r in done_rows[-8:]:
            tag = "PASS" if r.get("passed") else "FAIL"
            err = f"  {r.get('err','')[:45]}" if r.get("err") else ""
            lines.append(
                f"  [T{r.get('tier')} {tag}] {r.get('id',''):<28} "
                f"tok={r.get('tokens_gen',0):5d}  tg={r.get('tg_tps',0):5.1f} t/s  "
                f"wall={r.get('wall_s',0):5.1f}s  {r.get('finish',''):<6}{err}"
            )
    else:
        lines.append("ACTIVE LOOP : waiting for next run_calibration.py start (current run predates live_status.json)")

    lines.append("")
    lines.append("CALIBRATION LEADERBOARD (results.db)")
    lines.append(f"{'MODEL':<22} {'SCORE':>6} {'T1':>4} {'T2':>4} {'T3':>4} {'TG t/s':>8} {'WALL(s)':>8} {'VRAM':>8} {'VmSwap':>9}")
    for r in rows:
        model, fp, ft, dp, dt, cp, ct, tg, wall, vram, vms, sdelta, _ = r
        tot_p, tot_t = fp + dp + cp, ft + dt + ct
        vram_s = f"{vram}M" if vram is not None else "n/a"
        vms_s = f"{vms}kB" if vms is not None else "n/a"
        lines.append(
            f"{model:<22} {tot_p:>2}/{tot_t:<3} {fp}/{ft:>2} {dp}/{dt:>2} {cp}/{ct:>2} "
            f"{tg:>8.1f} {wall:>8.1f} {vram_s:>8} {vms_s:>9}"
        )
    if not rows:
        lines.append("  (no archived runs yet)")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Live aibox hardware wall + calibration monitor")
    parser.add_argument("--interval", type=float, default=3.0, help="Refresh interval in seconds")
    parser.add_argument("--once", action="store_true", help="Print one snapshot and exit")
    args = parser.parse_args()

    if args.once:
        print(render(clear=False))
        return 0

    try:
        while True:
            sys.stdout.write(render(clear=True) + "\n")
            sys.stdout.flush()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
