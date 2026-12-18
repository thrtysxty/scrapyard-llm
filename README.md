# scrapyard-llm

**Can a ~$60 used DDR3 office PC and a single 12 GB RTX 3060 run real, multi-file agentic coding loops without thrashing swap?**

`scrapyard-llm` is a reproducible local-inference harness, AST code-graph MCP server, SQLite/FTS5 exact-fact memory store, and deterministic 12-task calibration suite built to test and run coding agents on constrained, legacy consumer hardware.

## Reference Hardware

| Component | Spec | Notes |
| :--- | :--- | :--- |
| Host | Dell OptiPlex 9020 (Haswell i7-4790) | ~$60 used office surplus |
| System RAM | 16 GB DDR3-1600 (4×4 GB) | Memory-bandwidth constrained |
| GPU | NVIDIA RTX 3060 12 GB (SM86, CUDA 12.4) | Single used 12 GB card |
| Storage | SATA SSD | Zero-swap discipline enforced |
| Router | `llama-swap` (`ttl: 1800`) | Hot-swaps 2 bare-metal `llama.cpp` builds |

## Why Raw Tokens/sec Lies (Measured Results)

Synthetic speed benchmarks hide the failure modes that actually kill local coding agents on 12 GB VRAM. Testing the same box against real `pytest` suites and multi-file `SEARCH/REPLACE` edits produced a sharp split between fast-on-paper models and models that actually pass tests:

| Model & Quant | Footprint / Offload | Speed | Cold Swap | Real Coding Outcome | Role |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `Qwen4-35B-A3B` (`GSQ-RCO-IQ2_S` + `engram-Q8_0`) | 44 GB (`128K`, `--ple`) | `59–62 t/s` | `0–1.6 MB` | `3/3` Turn-1 multi-file `--graph` edit (`86.4s`) | Primary: surgical edits & Tool-JSON |
| `Inkling-2-Mini` (`UD-IQ3_XXS`) | 11.7 GB (`256K`, `--kvq`) | `42.7–46.2 t/s` cold / `32.5 t/s` @ 17K | `0 kB` | `11/11` greenfield `pytest`, `3/3` Turn-2 edit | Primary: long-context (`>100K`) & greenfield |
| `Qwythos-9B-v2` (`MTP-Q6_K`) | 7.14 GiB (100% VRAM, `131K`) | `67.0 t/s` (`--spec-type draft-mtp`) | `0 kB` | `1/10` greenfield `pytest`, `2/3` edit-mode | Skipped: fastest on paper, fails real code |
| `Flint-v1.1` (`UD-IQ3_XXS`) | 14.6 GB | — | `96–110 MB` | Failed `pytest` | Skipped: crosses 16 GB DDR3 swap cliff |

### Negative Results Kept On Record
- **100% VRAM + 67 t/s does not equal usable coding:** `Qwythos-9B-v2` hit `67.0 t/s` with `~1,640 t/s` prefill and `0 kB` swap, then scored `1/10` on greenfield `pytest`.
- **EMNLP 2026 Eq. 4 MoE routing (`LLAMA_MOE_EQ4_REF_K`) on DDR3-1600:** Patched into both `llama.cpp` builds and benchmarked via `scripts/bench_moe_eq4.py`; left default-off because stock `k` held up better under DDR3 memory bandwidth limits.

## What's Inside

- **`calibration/`**: Immutable 12-task, 3-tier calibration suite (`v1.0.0`, fingerprint `c9818c7200a4dcfe`, `temperature=0.0`, `seed=42`) spanning Floor (T1), Discriminator (T2), and Ceiling (T3) coding, schema, and multi-file patch tasks with automated swap-delta auditing.
- **`scripts/codegraph.py`**: Per-repo Python & Swift SQLite AST/symbol indexer. Keeps prompt context tight so a 12 GB card doesn't drown in raw repo dumps.
- **`scripts/orbital_memory.py`**: Disk-backed SQLite + FTS5 exact-fact and anchor store with automatic `fact_history` archival.
- **`scripts/aibox_mcp_server.py`**: Zero-dependency stdio MCP server exposing codegraph queries, patch-and-verify, and orbital memory to OpenCode or any MCP client.
- **`scripts/aibox_verify.py`**: Deterministic `SEARCH/REPLACE` patch loop wired to local `pytest` / `swiftc` verification.
- **`scripts/bench_*.py`**: Automated speed, `/proc` swap-delta, and MoE routing benchmarks (`bench_moe_eq4.py`, `bench_qwythos.py`, `bench_lamq.py`).
- **`llama-swap-config.example.yaml`**: Two-tier hot-swap `llama-swap` configuration (`qwen4` 128K + `inkling` 256K).

## Quickstart

1. **Copy the example configs and point `AI_HOST` at your inference box:**

```bash
cp .env.example .env
cp opencode.example.json opencode.json
cp llama-swap-config.example.yaml llama-swap-config.yaml
```

2. **Run the offline self-check (verifies all 12 calibration tasks & negative controls without a model):**

```bash
python3 calibration/run_calibration.py --self-check
```

3. **Run the deterministic calibration suite against your `llama-swap` endpoint:**

```bash
export AI_HOST=127.0.0.1
export AI_PORT=8080
python3 calibration/run_calibration.py --model qwen4
python3 calibration/run_calibration.py --model inkling
```

4. **Index a local repository into the AST code graph:**

```bash
python3 scripts/codegraph.py index /path/to/your/repo
```

5. **Launch the containerized OpenCode agent harness:**

```bash
docker compose up -d --build
docker compose exec scrapyard-agent opencode
```

## Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `AI_HOST` | `127.0.0.1` | Hostname or IP of the `llama-swap` / `llama-server` host |
| `AI_PORT` | `8080` | OpenAI-compatible HTTP port |
| `AI_ENDPOINT` | `http://${AI_HOST}:${AI_PORT}/v1` | Full OpenAI-compatible base URL |
| `AI_SSH` | `user@ai-host` | Optional SSH target for remote `/proc` swap-delta auditing |
| `AI_REMOTE_HOME` | `/home/user` | Home directory on the remote inference host |
| `CODEGRAPH_DIR` | `~/.cache/codegraph` | Directory for SQLite AST graphs and `orbital_memory.db` |
| `WORKSPACE_DIR` | `./workspace` | Host workspace directory mounted into Docker |

## License

MIT — see [LICENSE](LICENSE).
