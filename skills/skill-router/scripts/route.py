#!/usr/bin/env python3
"""Offline zero-LLM skill and MCP resource router.

Ranks entries in resources.json against a short task query using token
overlap, keyword boosts, and title matches. Designed for Python 3.9+ with
stdlib only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in",
    "into", "is", "it", "my", "of", "on", "or", "that", "the", "this", "to",
    "with", "use", "using", "run", "build", "make", "check", "help",
}


def tokenize(text: str) -> set[str]:
    raw = TOKEN_RE.findall(text.lower())
    tokens: set[str] = set()
    for tok in raw:
        if tok not in STOPWORDS and len(tok) > 1:
            tokens.add(tok)
        for part in re.split(r"[-_.]", tok):
            if part and part not in STOPWORDS and len(part) > 1:
                tokens.add(part)
    return tokens


def score_entry(entry: dict, query_tokens: set[str], raw_query: str) -> float:
    score = 0.0
    name = entry.get("name", "").lower()
    if name and name in raw_query.lower():
        score += 10.0

    name_tokens = tokenize(name)
    kw_tokens = set()
    for kw in entry.get("keywords", []):
        kw_tokens.update(tokenize(kw))
    summary_tokens = tokenize(entry.get("summary", ""))
    check_tokens = tokenize(entry.get("check", ""))

    score += 4.0 * len(query_tokens & name_tokens)
    score += 3.0 * len(query_tokens & kw_tokens)
    score += 1.5 * len(query_tokens & summary_tokens)
    score += 1.0 * len(query_tokens & check_tokens)
    return score


def load_resources(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("resources.json must contain a JSON list")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline skill & MCP router")
    parser.add_argument("query", nargs="*", help="Short task description")
    parser.add_argument("--top", type=int, default=5, help="Max results (default 5)")
    parser.add_argument("--context", action="store_true", help="Include full summary, path, and acceptance check")
    parser.add_argument("--list", action="store_true", help="List all indexed resources")
    parser.add_argument(
        "--index",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "resources.json",
        help="Path to resources.json",
    )
    args = parser.parse_args()

    try:
        resources = load_resources(args.index)
    except Exception as exc:
        print(f"ERROR loading {args.index}: {exc}", file=sys.stderr)
        return 1

    if args.list:
        for item in resources:
            print(f"[{item.get('kind', 'skill')}] {item['name']} - {item.get('check', '')}")
        return 0

    raw_query = " ".join(args.query).strip()
    if not raw_query:
        parser.error("Provide a search query or --list")

    q_tokens = tokenize(raw_query)
    ranked = []
    for entry in resources:
        sc = score_entry(entry, q_tokens, raw_query)
        if sc > 0:
            ranked.append((sc, entry))

    ranked.sort(key=lambda pair: (-pair[0], pair[1].get("name", "")))
    selected = ranked[: max(1, min(args.top, 5))]

    if not selected:
        print("No matching skills or tools found. Try broader domain keywords.")
        return 0

    for rank, (sc, item) in enumerate(selected, start=1):
        print(f"{rank}. {item['name']} [{item.get('kind', 'skill')}] (score={sc:.1f})")
        if args.context:
            print(f"   path: {item.get('path', 'n/a')}")
            print(f"   summary: {item.get('summary', '')}")
            print(f"   check: {item.get('check', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
