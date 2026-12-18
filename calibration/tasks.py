"""Immutable, zero-variable 3-tier coding calibration suite for aibox.

Tiers:
  - Tier 1 (FLOOR):         Must-pass regression tripwires (4 tasks).
  - Tier 2 (DISCRIMINATOR): Subtle invariants & cross-file edits where models separate (4 tasks).
  - Tier 3 (CEILING):       Adversarial multi-constraint systems tasks designed to trigger
                            local model walls and cloud-burst / multi-agent escalation (4 tasks).

Every task is 100% offline, deterministic, stdlib-only, and runs inside an isolated temp dir.
"""

import hashlib
import json

SUITE_VERSION = "1.0.0"

# ============================================================================
# PATCH FORMAT SPEC (shared across single-file and multi-file patch tasks)
# ============================================================================

MULTI_FILE_PATCH_INSTRUCTIONS = """Return ONLY one or more SEARCH/REPLACE blocks using this exact format (no prose outside blocks):

FILE: relative/path.py
<<<<<<< SEARCH
exact lines from the current file
=======
replacement lines
>>>>>>> REPLACE

Rules:
- Every SEARCH block must match the current file verbatim (including indentation).
- Include 2-3 surrounding context lines so each SEARCH block is unique.
- Only emit the minimal blocks needed to fix the bugs."""


# ============================================================================
# TIER 1: FLOOR ("MUST PASS")
# ============================================================================

T1_LEDGER_FILE = '''"""Simple append-only ledger with balance & window queries."""


def compute_balance(entries: list[dict]) -> int:
    """Sum signed amounts in cents. Debits subtract, credits add."""
    total = 0
    for e in entries:
        amt = int(e["amount_cents"])
        if e["kind"] == "credit":
            total += amt
        elif e["kind"] == "debit":
            total += amt  # BUG 1: should subtract
        else:
            raise ValueError(f"Unknown kind: {e['kind']}")
    return total


def filter_window(entries: list[dict], start_ts: int, end_ts: int) -> list[dict]:
    """Return entries with start_ts <= ts < end_ts (closed-open)."""
    return [e for e in entries if start_ts < e["ts"] <= end_ts]  # BUG 2: wrong bounds
'''

T1_LEDGER_TESTS = '''
from ledger import compute_balance, filter_window

entries = [
    {"ts": 100, "kind": "credit", "amount_cents": 500},
    {"ts": 150, "kind": "debit", "amount_cents": 200},
    {"ts": 200, "kind": "credit", "amount_cents": 50},
]
assert compute_balance(entries) == 350, compute_balance(entries)
assert compute_balance([]) == 0
w = filter_window(entries, 100, 200)
assert [e["ts"] for e in w] == [100, 150], w
assert filter_window(entries, 200, 201) == [entries[2]]
'''


# ============================================================================
# TIER 2: DISCRIMINATOR ("WILL CAUSE ISSUES")
# ============================================================================

T2_PRICING_PY = '''"""Fee and net-price calculation for order legs."""


def net_fill_cost(price: float, qty: int, fee_bps: int) -> float:
    """Return total cost = price * qty * (1 + fee_bps / 10000), rounded to 6 decimals."""
    gross = price * qty
    # BUG: divides by 1000 instead of 10000
    fee = gross * (fee_bps / 1000.0)
    return round(gross + fee, 6)
'''

T2_RISK_PY = '''"""Position sizing and drawdown guard."""


def max_allowed_qty(bankroll: float, drawdown_pct: float, unit_cost: float, max_risk_frac: float = 0.1) -> int:
    """Return floor((bankroll * max_risk_frac) / unit_cost), or 0 if drawdown_pct >= 0.20 or unit_cost <= 0."""
    # BUG: uses > 0.20 instead of >= 0.20
    if drawdown_pct > 0.20 or unit_cost <= 0 or bankroll <= 0:
        return 0
    return int((bankroll * max_risk_frac) // unit_cost)
'''

T2_ENGINE_PY = '''"""Order execution coordinator tying pricing and risk together."""
from pricing import net_fill_cost
from risk import max_allowed_qty


def plan_order(bankroll: float, drawdown_pct: float, price: float, requested_qty: int, fee_bps: int) -> dict:
    """Cap requested_qty using unit net cost (qty=1) and return {'qty': q, 'total_cost': c}."""
    unit_cost = net_fill_cost(price, 1, fee_bps)
    cap = max_allowed_qty(bankroll, drawdown_pct, unit_cost)
    # BUG: ignores cap when requested_qty < 0 (should clamp to >= 0) and uses max instead of min
    qty = max(requested_qty, cap)
    total_cost = net_fill_cost(price, qty, fee_bps) if qty > 0 else 0.0
    return {"qty": qty, "total_cost": total_cost}
'''

T2_MULTI_FILE_TESTS = '''
from pricing import net_fill_cost
from risk import max_allowed_qty
from engine import plan_order

assert net_fill_cost(10.0, 2, 50) == 20.1, net_fill_cost(10.0, 2, 50)
assert net_fill_cost(0.5, 100, 0) == 50.0
assert max_allowed_qty(1000.0, 0.20, 10.0) == 0, "drawdown_pct == 0.20 must halt"
assert max_allowed_qty(1000.0, 0.19, 10.0) == 10
assert max_allowed_qty(1000.0, 0.0, 0.0) == 0

o1 = plan_order(1000.0, 0.05, 10.0, 20, 100)  # unit_cost=10.10, budget=100 -> cap=9
assert o1 == {"qty": 9, "total_cost": 90.9}, o1
o2 = plan_order(1000.0, 0.05, 10.0, 3, 100)
assert o2 == {"qty": 3, "total_cost": 30.3}, o2
o3 = plan_order(1000.0, 0.20, 10.0, 5, 100)
assert o3 == {"qty": 0, "total_cost": 0.0}, o3
o4 = plan_order(1000.0, 0.0, 10.0, -5, 100)
assert o4 == {"qty": 0, "total_cost": 0.0}, o4
'''


# ============================================================================
# TIER 3: CEILING ("WILL ABSOLUTELY FAIL" / ESCALATION TRIGGER)
# ============================================================================

T3_WALLET_PY = '''"""Thread-unsafe float wallet with TOCTOU race and float drift."""
import time


class WalletStore:
    def __init__(self, initial_balances: dict[str, str]):
        # BUG: stores float instead of Decimal
        self._balances = {k: float(v) for k, v in initial_balances.items()}

    def balance(self, acct: str) -> str:
        return f"{self._balances.get(acct, 0.0):.2f}"

    def debit_if_sufficient(self, acct: str, amount_str: str, delay_hook=None) -> bool:
        amt = float(amount_str)
        if amt <= 0:
            raise ValueError("amount must be positive")
        cur = self._balances.get(acct, 0.0)
        if cur < amt:
            return False
        if delay_hook is not None:
            delay_hook()
        self._balances[acct] = cur - amt
        return True

    def credit(self, acct: str, amount_str: str) -> None:
        amt = float(amount_str)
        if amt <= 0:
            raise ValueError("amount must be positive")
        self._balances[acct] = self._balances.get(acct, 0.0) + amt
'''

T3_LEDGER_PY = '''"""Idempotency ledger missing atomic reservation and payload mismatch check."""


class IdempotencyLedger:
    def __init__(self):
        self._records: dict[str, dict] = {}

    def get(self, key: str):
        return self._records.get(key)

    def put(self, key: str, fingerprint: str, result: dict) -> None:
        # BUG: silently overwrites even if key exists with a different fingerprint
        self._records[key] = {"fingerprint": fingerprint, "result": result}
'''

T3_SETTLEMENT_PY = '''"""Concurrent settlement service combining WalletStore and IdempotencyLedger."""
from wallet import WalletStore
from ledger import IdempotencyLedger


class SettlementService:
    def __init__(self, wallets: WalletStore, ledger: IdempotencyLedger):
        self.wallets = wallets
        self.ledger = ledger

    def transfer(self, key: str, src: str, dst: str, amount_str: str, fee_rate_str: str = "0.00", delay_hook=None) -> dict:
        if src == dst:
            raise ValueError("src and dst must differ")
        existing = self.ledger.get(key)
        if existing is not None:
            return existing["result"]

        # BUG: float fee rounding instead of Decimal ROUND_HALF_EVEN to 2 decimals
        amt = float(amount_str)
        fee = round(amt * float(fee_rate_str), 2)
        total_debit = f"{amt + fee:.2f}"

        ok = self.wallets.debit_if_sufficient(src, total_debit, delay_hook=delay_hook)
        if not ok:
            res = {"status": "insufficient_funds", "debited": "0.00", "fee": f"{fee:.2f}"}
        else:
            self.wallets.credit(dst, f"{amt:.2f}")
            res = {"status": "settled", "debited": total_debit, "fee": f"{fee:.2f}"}
        self.ledger.put(key, f"{src}:{dst}:{amount_str}:{fee_rate_str}", res)
        return res
'''

T3_RACE_TESTS = '''
import threading
from decimal import Decimal
from wallet import WalletStore
from ledger import IdempotencyLedger
from settlement import SettlementService

# 1. Exact Decimal precision & ROUND_HALF_EVEN (banker's rounding)
w = WalletStore({"alice": "10.00", "bob": "0.00"})
svc = SettlementService(w, IdempotencyLedger())
# 0.10 + 0.20 classic float trap repeated 100 times -> 10.00 exact
for i in range(100):
    r = svc.transfer(f"k{i}", "alice", "bob", "0.10", "0.00")
    assert r["status"] == "settled", r
assert w.balance("alice") == "0.00", w.balance("alice")
assert w.balance("bob") == "10.00", w.balance("bob")

# Banker's rounding: 1.00 * 0.005 = 0.005 -> 0.00 (even); 3.00 * 0.005 = 0.015 -> 0.02 (even)
w2 = WalletStore({"a": "10.00", "b": "0.00"})
svc2 = SettlementService(w2, IdempotencyLedger())
r_even = svc2.transfer("e1", "a", "b", "1.00", "0.005")
assert r_even["fee"] == "0.00" and r_even["debited"] == "1.00", r_even
r_odd = svc2.transfer("e2", "a", "b", "3.00", "0.005")
assert r_odd["fee"] == "0.02" and r_odd["debited"] == "3.02", r_odd

# 2. Idempotency replay & conflicting payload rejection
r_dup = svc2.transfer("e2", "a", "b", "3.00", "0.005")
assert r_dup == r_odd
assert w2.balance("b") == "4.00", w2.balance("b")
try:
    svc2.transfer("e2", "a", "b", "5.00", "0.005")
    assert False, "expected ValueError on idempotency conflict"
except ValueError:
    pass

# 3. Deterministic TOCTOU double-spend race with threading.Barrier
w3 = WalletStore({"alice": "100.00", "bob": "0.00"})
svc3 = SettlementService(w3, IdempotencyLedger())
barrier = threading.Barrier(2)
results = []

def worker(key):
    def hook():
        try:
            barrier.wait(timeout=0.3)
        except threading.BrokenBarrierError:
            pass
    results.append(svc3.transfer(key, "alice", "bob", "80.00", "0.00", delay_hook=hook))

t1 = threading.Thread(target=worker, args=("tx1",))
t2 = threading.Thread(target=worker, args=("tx2",))
t1.start(); t2.start(); t1.join(); t2.join()
statuses = sorted(r["status"] for r in results)
assert statuses == ["insufficient_funds", "settled"], f"double-spend race! {statuses}"
assert w3.balance("alice") == "20.00", w3.balance("alice")
assert w3.balance("bob") == "80.00", w3.balance("bob")

# 4. Concurrent identical idempotency key must execute transfer exactly once
w4 = WalletStore({"alice": "100.00", "bob": "0.00"})
svc4 = SettlementService(w4, IdempotencyLedger())
b2 = threading.Barrier(2)
res4 = []

def same_key_worker():
    def hook():
        try:
            b2.wait(timeout=0.3)
        except threading.BrokenBarrierError:
            pass
    res4.append(svc4.transfer("same-key", "alice", "bob", "40.00", "0.00", delay_hook=hook))

t3 = threading.Thread(target=same_key_worker)
t4 = threading.Thread(target=same_key_worker)
t3.start(); t4.start(); t3.join(); t4.join()
assert all(r["status"] == "settled" for r in res4), res4
assert w4.balance("alice") == "60.00", f"duplicate execution under race: {w4.balance('alice')}"
assert w4.balance("bob") == "40.00", w4.balance("bob")
'''


# ============================================================================
# TASK REGISTRY
# ============================================================================

TASKS = [
    # ---------- TIER 1: FLOOR ----------
    {
        "id": "t1_tool_json_schema",
        "tier": 1,
        "tier_name": "FLOOR",
        "kind": "json",
        "max_tokens": 4096,
        "system": "Output strict valid JSON only. No markdown fences, no commentary.",
        "prompt": (
            "Extract the job specification into ONLY a valid JSON object with exact keys:\n"
            "- `node`: string (`aibox`)\n"
            "- `model`: string (`qwen4`)\n"
            "- `limits`: object with `max_vram_mib` (integer `11800`), `allow_swap` (boolean `false`), `context_k` (integer `128`)\n"
            "- `checks`: array of 2 objects: `{\"name\": \"pytest\", \"timeout_s\": 30}` and `{\"name\": \"swap_audit\", \"timeout_s\": 5}`."
        ),
        "validator_code": """
assert isinstance(obj, dict)
assert obj.get("node") == "aibox"
assert obj.get("model") == "qwen4"
lim = obj.get("limits")
assert isinstance(lim, dict)
assert lim.get("max_vram_mib") == 11800 and type(lim.get("max_vram_mib")) is int
assert lim.get("allow_swap") is False
assert lim.get("context_k") == 128 and type(lim.get("context_k")) is int
chk = obj.get("checks")
assert isinstance(chk, list) and len(chk) == 2
assert chk[0] == {"name": "pytest", "timeout_s": 30}
assert chk[1] == {"name": "swap_audit", "timeout_s": 5}
""",
    },
    {
        "id": "t1_interval_subtract",
        "tier": 1,
        "tier_name": "FLOOR",
        "kind": "code",
        "max_tokens": 4096,
        "system": "You are an expert Python engineer. Output only clean, bug-free Python code.",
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
        "id": "t1_single_file_patch",
        "tier": 1,
        "tier_name": "FLOOR",
        "kind": "patch",
        "max_tokens": 4096,
        "system": "You are a senior software engineer making surgical code edits.\n\n" + MULTI_FILE_PATCH_INSTRUCTIONS,
        "files": {"ledger.py": T1_LEDGER_FILE},
        "prompt": "Fix the 2 bugs in `ledger.py` so `compute_balance` subtracts debits and `filter_window` enforces closed-open `start_ts <= ts < end_ts`.",
        "tests": T1_LEDGER_TESTS,
    },
    {
        "id": "t1_jsonl_metrics",
        "tier": 1,
        "tier_name": "FLOOR",
        "kind": "code",
        "max_tokens": 4096,
        "system": "You are an expert Python engineer. Output only clean, bug-free Python code.",
        "prompt": (
            "Write a Python function `summarize_logs(lines: list[str]) -> dict` using only the standard library.\n"
            "Each non-empty line is a JSON object with `status` (int) and `latency_ms` (int/float). Ignore blank lines and malformed JSON lines.\n"
            "Return `{\"count\": int, \"error_rate\": float, \"p95_ms\": float}` where:\n"
            "- `error_rate` is fraction of valid records with `status >= 500`, rounded to 4 decimal places (`0.0` if count == 0).\n"
            "- `p95_ms` uses the nearest-rank method: sort latencies ascending, index `math.ceil(0.95 * n) - 1`, cast to `float` (`0.0` if count == 0).\n"
            "Output ONLY a ```python code block."
        ),
        "tests": """
assert summarize_logs([]) == {"count": 0, "error_rate": 0.0, "p95_ms": 0.0}
sample = [
    "",
    "not json",
    '{"status": 200, "latency_ms": 10}',
    '{"status": 200, "latency_ms": 20}',
    '{"status": 500, "latency_ms": 300}',
    '{"status": 200, "latency_ms": 30}',
    '{"status": 502, "latency_ms": 40}',
    '{"status": 200, "latency_ms": 50}',
    '{"status": 200, "latency_ms": 60}',
    '{"status": 200, "latency_ms": 70}',
    '{"status": 200, "latency_ms": 80}',
    '{"status": 200, "latency_ms": 90}',
    '{"status": 200, "latency_ms": 100}',
    '{"status": 200, "latency_ms": 110}',
    '{"status": 200, "latency_ms": 120}',
    '{"status": 200, "latency_ms": 130}',
    '{"status": 200, "latency_ms": 140}',
    '{"status": 200, "latency_ms": 150}',
    '{"status": 200, "latency_ms": 160}',
    '{"status": 200, "latency_ms": 170}',
    '{"status": 200, "latency_ms": 180}',
    '{"status": 200, "latency_ms": 190}',
]
res = summarize_logs(sample)
assert res == {"count": 20, "error_rate": 0.1, "p95_ms": 190.0}, res
""",
    },

    # ---------- TIER 2: DISCRIMINATOR ----------
    {
        "id": "t2_vixie_cron_next",
        "tier": 2,
        "tier_name": "DISCRIMINATOR",
        "kind": "code",
        "max_tokens": 8192,
        "system": "You are an expert Python engineer. Output only clean, bug-free Python code.",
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
assert next_cron("0 8 * * 7", 2026, 12, 19, 9, 0) == (2026, 12, 20, 8, 0)
""",
    },
    {
        "id": "t2_lru_ttl_cache",
        "tier": 2,
        "tier_name": "DISCRIMINATOR",
        "kind": "code",
        "max_tokens": 8192,
        "system": "You are an expert Python engineer. Output only clean, bug-free Python code.",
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
        "id": "t2_multi_file_patch",
        "tier": 2,
        "tier_name": "DISCRIMINATOR",
        "kind": "patch",
        "max_tokens": 8192,
        "system": "You are a senior software engineer making surgical multi-file code edits.\n\n" + MULTI_FILE_PATCH_INSTRUCTIONS,
        "files": {
            "pricing.py": T2_PRICING_PY,
            "risk.py": T2_RISK_PY,
            "engine.py": T2_ENGINE_PY,
        },
        "prompt": (
            "Fix the 3 coordinated bugs across `pricing.py`, `risk.py`, and `engine.py`:\n"
            "1. `net_fill_cost` must apply basis points (`fee_bps / 10000.0`).\n"
            "2. `max_allowed_qty` must halt (`0`) when `drawdown_pct >= 0.20`.\n"
            "3. `plan_order` must clamp `requested_qty` to `[0, cap]`."
        ),
        "tests": T2_MULTI_FILE_TESTS,
    },
    {
        "id": "t2_streaming_csv_parser",
        "tier": 2,
        "tier_name": "DISCRIMINATOR",
        "kind": "code",
        "max_tokens": 8192,
        "system": "You are an expert Python engineer. Output only clean, bug-free Python code.",
        "prompt": (
            "Implement a stateful streaming RFC-4180 CSV parser class `StreamingCSVParser` (do NOT import the `csv` module) with:\n"
            "- `feed(chunk: str) -> list[list[str]]`: consumes an arbitrary string chunk (may be 1 char at a time, splitting `\\r\\n`, quotes, or `\"\"` escaped quotes across chunks) and returns any complete rows finished in this chunk.\n"
            "- `finish() -> list[list[str]]`: flushes any final unterminated row (if non-empty or trailing comma present); raises `ValueError` if ending inside an unclosed quoted field.\n"
            "Support `\\n` and `\\r\\n` row endings, quoted fields containing commas/newlines, and `\"\"` escaped quotes inside quoted fields. Output ONLY a ```python code block."
        ),
        "tests": """
def parse_chunked(data: str, step: int):
    p = StreamingCSVParser()
    out = []
    for i in range(0, len(data), step):
        out.extend(p.feed(data[i:i+step]))
    out.extend(p.finish())
    return out

raw = 'a,"b,c","d""e"\\r\\n"line1\\nline2",x,""\\n1,2,'
expected = [["a", "b,c", 'd"e'], ["line1\\nline2", "x", ""], ["1", "2", ""]]
for step in (1, 2, 3, 7, 100):
    got = parse_chunked(raw, step)
    assert got == expected, f"step={step}: {got} != {expected}"

assert parse_chunked("", 1) == []
assert parse_chunked("a,b\\r\\n", 1) == [["a", "b"]]

try:
    parse_chunked('a,"unclosed', 2)
    assert False, "expected ValueError for unclosed quote"
except ValueError:
    pass
""",
    },

    # ---------- TIER 3: CEILING ----------
    {
        "id": "t3_bytecode_vm_closures",
        "tier": 3,
        "tier_name": "CEILING",
        "kind": "code",
        "max_tokens": 12288,
        "system": "You are an expert compiler & VM engineer. Output only clean, bug-free Python code.",
        "prompt": (
            "Implement a self-contained stack-based mini-language VM `run_program(ast_nodes: list, max_steps: int = 10000)` using ONLY Python stdlib.\n"
            "AST statement/expression nodes are tuples:\n"
            "- `('let', name, expr)` — binds `name` in current lexical frame.\n"
            "- `('set', name, expr)` — mutates nearest enclosing lexical binding of `name` (raise `NameError` if unbound).\n"
            "- `('var', name)` / `('int', n)` / `('str', s)` / `('binop', op, a, b)` where `op` in `+,-,*,//,==,<`.\n"
            "- `('if', cond, then_stmts, else_stmts)`\n"
            "- `('fn', params_list, body_stmts)` — evaluates to a lexical closure capturing enclosing mutable cell references (NOT snapshots!).\n"
            "- `('call', fn_expr, arg_exprs)` — calls closure; `('return', expr)` returns from innermost function.\n"
            "- `('raise', expr)` — raises a VM error value; `('try', try_stmts, err_name, catch_stmts, finally_stmts)` — executes `finally_stmts` on normal exit, caught exception, uncaught exception, AND `return` inside `try`/`catch` (if `finally` executes a `return`, it overrides the pending return/exception!).\n"
            "- `('emit', expr)` — appends value to output list.\n"
            "Return the list of emitted values. Enforce `max_steps` (counting every executed statement/expr op) and raise `RuntimeError('step limit')` if exceeded.\n"
            "Output ONLY a ```python code block."
        ),
        "tests": """
# 1. Mutable lexical closure counter (cell capture, not snapshot)
prog1 = [
    ('let', 'make_counter', ('fn', ['start'], [
        ('let', 'n', ('var', 'start')),
        ('return', ('fn', [], [
            ('set', 'n', ('binop', '+', ('var', 'n'), ('int', 1))),
            ('return', ('var', 'n')),
        ])),
    ])),
    ('let', 'c1', ('call', ('var', 'make_counter'), [('int', 10)])),
    ('let', 'c2', ('call', ('var', 'make_counter'), [('int', 100)])),
    ('emit', ('call', ('var', 'c1'), [])),
    ('emit', ('call', ('var', 'c1'), [])),
    ('emit', ('call', ('var', 'c2'), [])),
    ('emit', ('call', ('var', 'c1'), [])),
]
assert run_program(prog1) == [11, 12, 101, 13]

# 2. Mutual recursion via let + set
prog2 = [
    ('let', 'is_even', ('int', 0)),
    ('let', 'is_odd', ('int', 0)),
    ('set', 'is_even', ('fn', ['x'], [
        ('if', ('binop', '==', ('var', 'x'), ('int', 0)),
         [('return', ('int', 1))],
         [('return', ('call', ('var', 'is_odd'), [('binop', '-', ('var', 'x'), ('int', 1))]))])
    ])),
    ('set', 'is_odd', ('fn', ['x'], [
        ('if', ('binop', '==', ('var', 'x'), ('int', 0)),
         [('return', ('int', 0))],
         [('return', ('call', ('var', 'is_even'), [('binop', '-', ('var', 'x'), ('int', 1))]))])
    ])),
    ('emit', ('call', ('var', 'is_even'), [('int', 6)])),
    ('emit', ('call', ('var', 'is_odd'), [('int', 6)])),
]
assert run_program(prog2) == [1, 0]

# 3. try/except/finally with return inside try + finally side-effect & override
prog3 = [
    ('let', 'f1', ('fn', [], [
        ('try',
         [('emit', ('str', 'try')), ('return', ('int', 42))],
         'e',
         [('emit', ('str', 'catch'))],
         [('emit', ('str', 'finally'))]),
    ])),
    ('let', 'f2', ('fn', [], [
        ('try',
         [('raise', ('str', 'boom'))],
         'e',
         [('emit', ('var', 'e')), ('return', ('int', 7))],
         [('emit', ('str', 'fin2')), ('return', ('int', 99))]),
    ])),
    ('emit', ('call', ('var', 'f1'), [])),
    ('emit', ('call', ('var', 'f2'), [])),
]
assert run_program(prog3) == ['try', 'finally', 42, 'boom', 'fin2', 99]

# 4. Step limit enforcement on infinite recursion
prog4 = [
    ('let', 'loop', ('int', 0)),
    ('set', 'loop', ('fn', [], [('return', ('call', ('var', 'loop'), []))])),
    ('call', ('var', 'loop'), []),
]
try:
    run_program(prog4, max_steps=200)
    assert False, "expected RuntimeError('step limit')"
except RuntimeError as e:
    assert "step" in str(e).lower()
""",
    },
    {
        "id": "t3_incremental_cdcl_sat",
        "tier": 3,
        "tier_name": "CEILING",
        "kind": "code",
        "max_tokens": 12288,
        "system": "You are an expert SAT solver & algorithms engineer. Output only clean, bug-free Python code.",
        "prompt": (
            "Implement an incremental SAT solver class `IncrementalSAT` using ONLY Python stdlib:\n"
            "- Variables are positive ints `1..N`; literals are signed ints (`+v` or `-v`).\n"
            "- `add_clause(lits: list[int]) -> None`: permanently adds a disjunction clause.\n"
            "- `solve(assumptions: list[int] | None = None) -> tuple[bool, dict[int, bool] | list[int]]`:\n"
            "  - If satisfiable under `assumptions`, return `(True, model)` where `model` maps every variable in clauses/assumptions to `bool`, satisfying all clauses AND all assumptions.\n"
            "  - If unsatisfiable under `assumptions`, return `(False, core)` where `core` is a **minimal** (subset-minimal: removing any single literal from `core` makes the formula SAT!) list of literals that is a subset of `assumptions` (or `[]` if permanently UNSAT without assumptions).\n"
            "Must handle incremental calls with different assumptions cleanly without corrupting permanent clauses, and solve Pigeonhole PHP(4,3) quickly (<2s).\n"
            "Output ONLY a ```python code block."
        ),
        "tests": """
def verify_model(clauses, assumptions, model):
    for a in assumptions:
        val = model[abs(a)]
        assert (val if a > 0 else not val), f"assumption {a} violated"
    for c in clauses:
        assert any((model[abs(l)] if l > 0 else not model[abs(l)]) for l in c), f"clause {c} violated"

# 1. Incremental assumptions + minimal UNSAT core
s = IncrementalSAT()
clauses = [[1, 2], [-1, 3], [-2, 3], [-3, 4]]
for c in clauses:
    s.add_clause(c)

ok, m = s.solve([4])
assert ok and isinstance(m, dict)
verify_model(clauses, [4], m)

# With assumptions [-4, 5, 6]: -4 alone forces UNSAT, so minimal core MUST be [-4]
ok, core = s.solve([-4, 5, 6])
assert not ok and core == [-4], f"expected minimal core [-4], got {core}"

# Subsequent SAT call still works (assumptions were not permanently added)
ok, m2 = s.solve([1, 4, -5])
assert ok
verify_model(clauses, [1, 4, -5], m2)

# 2. Multi-literal minimal core: (a & b) -> c, assume a, b, -c, plus irrelevant d
s2 = IncrementalSAT()
for c in [[-1, -2, 3]]:
    s2.add_clause(c)
ok, core2 = s2.solve([1, 2, -3, 4, -5])
assert not ok and sorted(core2) == [-3, 1, 2], f"expected [-3, 1, 2], got {core2}"

# 3. Pigeonhole PHP(4,3): 4 pigeons, 3 holes -> UNSAT
s3 = IncrementalSAT()
def var(p, h): return p * 3 + h + 1
for p in range(4):
    s3.add_clause([var(p, h) for h in range(3)])
for h in range(3):
    for p1 in range(4):
        for p2 in range(p1 + 1, 4):
            s3.add_clause([-var(p1, h), -var(p2, h)])
ok, core3 = s3.solve([])
assert not ok and core3 == [], (ok, core3)
""",
    },
    {
        "id": "t3_crash_safe_wal_kv",
        "tier": 3,
        "tier_name": "CEILING",
        "kind": "code",
        "max_tokens": 12288,
        "system": "You are an expert storage systems engineer. Output only clean, bug-free Python code.",
        "prompt": (
            "Implement a crash-consistent Write-Ahead Log KV store class `WALStore(dir_path: str)` using ONLY Python stdlib (`os`, `struct`, `zlib`, etc.):\n"
            "- `put(key: str, value: bytes) -> None` and `delete(key: str) -> None`: append CRC32-framed records to WAL and `fsync`.\n"
            "- `get(key: str) -> bytes | None` and `keys() -> list[str]` (sorted).\n"
            "- `compact() -> None`: atomically rewrites a clean snapshot/WAL (via temp file + `fsync` + `os.replace` + dir sync) so old tombstones/overwrites are reclaimed.\n"
            "- Opening `WALStore(dir_path)` must automatically recover cleanly from:\n"
            "  1. Torn/truncated trailing WAL frames (discard only the incomplete tail, preserve all earlier committed records).\n"
            "  2. Corrupted trailing bytes (CRC32 mismatch -> truncate at first corrupt frame).\n"
            "  3. Leftover temporary compaction files (ignore temp file, recover from committed WAL/snapshot).\n"
            "  4. Subsequent writes after recovery must continue appending cleanly without corrupting the file.\n"
            "Output ONLY a ```python code block."
        ),
        "tests": """
import os, tempfile

with tempfile.TemporaryDirectory() as d:
    st = WALStore(d)
    st.put("a", b"1")
    st.put("b", b"two")
    st.put("a", b"1-updated")
    st.delete("b")
    st.put("c", b"\\x00\\xffbinary")
    del st

    # Reopen cleanly
    st2 = WALStore(d)
    assert st2.get("a") == b"1-updated"
    assert st2.get("b") is None
    assert st2.get("c") == b"\\x00\\xffbinary"
    assert st2.keys() == ["a", "c"]

    # Simulate torn trailing frame + garbage bytes on every non-dir file in d
    files = [os.path.join(d, f) for f in os.listdir(d) if os.path.isfile(os.path.join(d, f))]
    assert files, "WALStore must persist files on disk"
    for fp in files:
        with open(fp, "ab") as fh:
            fh.write(b"\\xde\\xad\\xbe\\xef\\x01\\x02")
    # Also drop a leftover temp file
    with open(os.path.join(d, "wal.tmp"), "wb") as fh:
        fh.write(b"partial crash")

    # Recover after corruption, then write more and reopen again
    st3 = WALStore(d)
    assert st3.get("a") == b"1-updated"
    assert st3.get("c") == b"\\x00\\xffbinary"
    st3.put("d", b"after-crash")
    st3.compact()
    assert st3.keys() == ["a", "c", "d"]
    del st3

    st4 = WALStore(d)
    assert st4.get("a") == b"1-updated"
    assert st4.get("d") == b"after-crash"
    assert st4.keys() == ["a", "c", "d"]
""",
    },
    {
        "id": "t3_race_and_decimal_refactor",
        "tier": 3,
        "tier_name": "CEILING",
        "kind": "patch",
        "max_tokens": 12288,
        "system": "You are a senior systems engineer making surgical multi-file concurrency & precision fixes.\n\n" + MULTI_FILE_PATCH_INSTRUCTIONS,
        "files": {
            "wallet.py": T3_WALLET_PY,
            "ledger.py": T3_LEDGER_PY,
            "settlement.py": T3_SETTLEMENT_PY,
        },
        "prompt": (
            "Fix ALL concurrency, precision, and idempotency bugs across `wallet.py`, `ledger.py`, and `settlement.py` in a single pass:\n"
            "1. Replace floats with `Decimal` quantized to `0.01` using `ROUND_HALF_EVEN` (banker's rounding).\n"
            "2. Eliminate the TOCTOU double-spend race in `WalletStore.debit_if_sufficient` using proper locking (even when `delay_hook` is called inside).\n"
            "3. Fix `IdempotencyLedger` & `SettlementService.transfer` so: (a) reusing an idempotency key with a DIFFERENT `(src, dst, amount_str, fee_rate_str)` raises `ValueError`, and (b) two concurrent threads calling `transfer` with the SAME idempotency key execute the debit/credit **at most once** and both return the exact same result."
        ),
        "tests": T3_RACE_TESTS,
    },
]


def suite_fingerprint() -> str:
    """Stable SHA-256 over the entire task specification (prompts, files, tests)."""
    payload = json.dumps({"version": SUITE_VERSION, "tasks": TASKS}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
