#!/usr/bin/env python3
"""Deploy and verify llama-swap on aibox:8080 wrapping Inkling-2-Mini (llama.cpp-jb) and Qwen4 (llama.cpp)."""

import http.client
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

AIBOX_SSH = os.environ.get("AI_SSH") or os.environ.get("AIBOX_SSH", "user@ai-host")
HOST = os.environ.get("AI_HOST") or os.environ.get("AIBOX_HOST", "127.0.0.1")
PORT = int(os.environ.get("AI_PORT") or os.environ.get("AIBOX_PORT", "8080"))
REMOTE_HOME = os.environ.get("AI_REMOTE_HOME", "/home/user")

CONFIG_YAML = f"""healthCheckTimeout: 180
logLevel: info

models:
  "inkling":
    aliases:
      - "unsloth/Inkling-2-Mini-UD-IQ3_XXS"
      - "inkling2"
      - "long"
    ttl: 1800
    cmd: >-
      {REMOTE_HOME}/llama.cpp-jb/build/bin/llama-server
      -m {REMOTE_HOME}/models/Inkling-2-Mini/Inkling-2-Mini-UD-IQ3_XXS.gguf
      --alias inkling
      --host 127.0.0.1 --port {{PORT}}
      -np 1 -c 262144 -ub 256 -fa on -ctk q8_0 -ctv q8_0 -t 4
      -fit off -ngl 99 -ot "blk\\.(22|23)\\.ffn_.*_exps=CPU" --moe-cache-mib 512
      --kvq --kvq-prefill-free-codes --load-mode none --jinja
      --reasoning-budget 4096 --temp 1.0 --top-p 1.0 --top-k 0 --min-p 0.0

  "qwen4":
    aliases:
      - "ista-daslab/Qwen4-35B-A3B-GSQ-RCO-IQ2_S"
      - "fast"
      - "edit"
    ttl: 1800
    cmd: >-
      {REMOTE_HOME}/llama.cpp/build/bin/llama-server
      -m {REMOTE_HOME}/models/Qwen4-gsq-rco/Qwen4-35B-A3B-GSQ-RCO-IQ2_S-00001-of-00002.gguf
      --ple {REMOTE_HOME}/models/Qwen4-gsq-rco/engram-Q8_0.gguf
      --alias qwen4
      --host 127.0.0.1 --port {{PORT}}
      -np 1 -c 131072 -fa on -ctk q8_0 -ctv q8_0 -t 4
      -fit off -ngl 99 -ncmoe 18 --moe-cache-mib 1536
      --load-mode none --lazy-mode on -ot per_layer_token_embd=CPU
      --jinja --reasoning-effort high --reasoning-budget 4096
      --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0
"""

SYSTEMD_UNIT = f"""[Unit]
Description=llama-swap model router for aibox (Inkling-2-Mini + Qwen4)
After=network-online.target

[Service]
Type=simple
ExecStart={REMOTE_HOME}/bin/llama-swap --listen 0.0.0.0:8080 --config {REMOTE_HOME}/llama-swap/config.yaml
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
"""


def fetch_latest_linux_amd64_binary(dest_dir: str) -> tuple[str, str]:
    req = urllib.request.Request(
        "https://api.github.com/repos/mostlygeek/llama-swap/releases/latest",
        headers={"User-Agent": "aibox-deploy"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        release = json.loads(resp.read().decode("utf-8"))
    tag = release["tag_name"]
    asset_url = None
    for asset in release.get("assets", []):
        name = asset["name"].lower()
        if "linux" in name and "amd64" in name and name.endswith(".tar.gz"):
            asset_url = asset["browser_download_url"]
            break
    if not asset_url:
        raise RuntimeError(f"Could not find linux amd64 tar.gz in release {tag}")

    tar_path = os.path.join(dest_dir, "llama-swap.tar.gz")
    print(f">>> Downloading llama-swap {tag} from {asset_url}...", flush=True)
    urllib.request.urlretrieve(asset_url, tar_path)

    bin_path = None
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            if os.path.basename(member.name) == "llama-swap" and member.isfile():
                tf.extract(member, dest_dir)
                bin_path = os.path.join(dest_dir, member.name)
                break
    if not bin_path:
        raise RuntimeError("llama-swap binary not found inside tarball")
    os.chmod(bin_path, 0o755)
    return tag, bin_path


def deploy():
    with tempfile.TemporaryDirectory() as tmp:
        tag, bin_path = fetch_latest_linux_amd64_binary(tmp)
        print(f">>> Uploading llama-swap {tag} to {AIBOX_SSH}:{REMOTE_HOME}/bin/llama-swap...", flush=True)
        subprocess.run(["ssh", AIBOX_SSH, f"mkdir -p {REMOTE_HOME}/bin {REMOTE_HOME}/llama-swap {REMOTE_HOME}/.config/systemd/user"], check=True)
        subprocess.run(["scp", bin_path, f"{AIBOX_SSH}:{REMOTE_HOME}/bin/llama-swap.new"], check=True)

        subprocess.run(
            ["ssh", AIBOX_SSH, f"cat > {REMOTE_HOME}/llama-swap/config.yaml"],
            input=CONFIG_YAML, text=True, check=True,
        )
        subprocess.run(
            ["ssh", AIBOX_SSH, f"cat > {REMOTE_HOME}/.config/systemd/user/llama-swap.service"],
            input=SYSTEMD_UNIT, text=True, check=True,
        )

        # Stop old watchdog + llama-server, install binary, start llama-swap via systemd user service (fallback to nohup if no user bus)
        switch_cmd = (
            "pkill -f '[s]tart_inkling2.sh' 2>/dev/null || true; "
            "pkill -x llama-swap 2>/dev/null || true; "
            "pkill -x llama-server 2>/dev/null || true; "
            "for i in $(seq 1 20); do "
            "  if ! pgrep -x llama-server >/dev/null && ! pgrep -x llama-swap >/dev/null && ! ss -tln | grep -q ':8080 '; then break; fi; "
            "  sleep 0.5; "
            "done; "
            f"mv -f {REMOTE_HOME}/bin/llama-swap.new {REMOTE_HOME}/bin/llama-swap && chmod +x {REMOTE_HOME}/bin/llama-swap; "
            "if systemctl --user daemon-reload 2>/dev/null && systemctl --user enable --now llama-swap.service 2>/dev/null; then "
            "  echo 'STARTED_VIA_SYSTEMD'; "
            "else "
            f"  nohup {REMOTE_HOME}/bin/llama-swap --listen 0.0.0.0:8080 --config {REMOTE_HOME}/llama-swap/config.yaml > /tmp/llama-swap.log 2>&1 < /dev/null & "
            "  echo 'STARTED_VIA_NOHUP'; "
            "fi"
        )
        out = subprocess.run(["ssh", AIBOX_SSH, switch_cmd], capture_output=True, text=True, check=True)
        print(f">>> Remote start: {out.stdout.strip()}", flush=True)


def wait_for_models():
    for _ in range(30):
        try:
            conn = http.client.HTTPConnection(HOST, PORT, timeout=3)
            conn.request("GET", "/v1/models")
            r = conn.getresponse()
            body = r.read().decode("utf-8", errors="replace")
            conn.close()
            if r.status == 200:
                data = json.loads(body)
                ids = [m["id"] for m in data.get("data", [])]
                print(f">>> /v1/models ready: {ids}", flush=True)
                return ids
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("llama-swap did not become ready on :8080")


def smoke_test(model: str):
    print(f">>> Smoke-testing model='{model}' (will hot-swap if needed)...", flush=True)
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "Reply with exactly the word OK."}],
        "max_tokens": 256,
        "temperature": 0.0,
    })
    t0 = time.time()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=240)
    conn.request("POST", "/v1/chat/completions", body=payload, headers={"Content-Type": "application/json"})
    r = conn.getresponse()
    raw = r.read().decode("utf-8", errors="replace")
    dt = time.time() - t0
    conn.close()
    if r.status != 200:
        raise RuntimeError(f"HTTP {r.status} for model={model}: {raw[:400]}")
    data = json.loads(raw)
    content = (data["choices"][0]["message"].get("content") or "").strip()
    tg = data.get("timings", {}).get("predicted_per_second", 0.0)
    print(f"  [PASS] model={model} | wall={dt:.1f}s | tg={tg:.1f} t/s | reply={content!r}", flush=True)


if __name__ == "__main__":
    deploy()
    wait_for_models()
    smoke_test("qwen4")
    smoke_test("inkling")
    print("\n>>> llama-swap deployment & live qwen4 <-> inkling swap verification COMPLETE!", flush=True)
