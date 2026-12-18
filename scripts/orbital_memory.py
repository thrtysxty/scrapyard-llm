#!/usr/bin/env python3
"""orbital_memory.py: Disk-backed exact-fact & anchor store for aibox-harness.

Inspired by Semantic Gravity Fields' orbital memory tier: preserves exact
high-entropy details (paths, numbers, symbol contracts, config flags, tracebacks,
decisions) in a lightweight SQLite + FTS5 store so lossy context compaction
never erases ground truth. Tracks superseded values in `fact_history`.
"""

import argparse
import json
import os
import sqlite3
import time

DEFAULT_DB = os.environ.get(
    "ORBITAL_MEMORY_DB",
    os.path.join(os.environ.get("CODEGRAPH_DIR", os.path.expanduser("~/.cache/codegraph")), "orbital_memory.db"),
)


def connect(db_path: str = DEFAULT_DB) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            namespace TEXT NOT NULL,
            key TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'fact',
            value TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            recall_count INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(namespace, key)
        );
        CREATE TABLE IF NOT EXISTS fact_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            namespace TEXT NOT NULL,
            key TEXT NOT NULL,
            old_value TEXT NOT NULL,
            superseded_at INTEGER NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
            namespace, key, kind, value, tags,
            content='facts', content_rowid='id'
        );
        CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
            INSERT INTO facts_fts(rowid, namespace, key, kind, value, tags)
            VALUES (new.id, new.namespace, new.key, new.kind, new.value, new.tags);
        END;
        CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
            INSERT INTO facts_fts(facts_fts, rowid, namespace, key, kind, value, tags)
            VALUES ('delete', old.id, old.namespace, old.key, old.kind, old.value, old.tags);
        END;
        CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE ON facts BEGIN
            INSERT INTO facts_fts(facts_fts, rowid, namespace, key, kind, value, tags)
            VALUES ('delete', old.id, old.namespace, old.key, old.kind, old.value, old.tags);
            INSERT INTO facts_fts(rowid, namespace, key, kind, value, tags)
            VALUES (new.id, new.namespace, new.key, new.kind, new.value, new.tags);
        END;
        """
    )
    return conn


def store_fact(
    namespace: str,
    key: str,
    value: str,
    kind: str = "fact",
    tags: str = "",
    pinned: bool = False,
    db_path: str = DEFAULT_DB,
) -> dict:
    now = int(time.time())
    conn = connect(db_path)
    existing = conn.execute(
        "SELECT id, value FROM facts WHERE namespace = ? AND key = ?",
        (namespace, key),
    ).fetchone()
    action = "created"
    if existing:
        if existing["value"] != value:
            conn.execute(
                "INSERT INTO fact_history (namespace, key, old_value, superseded_at) VALUES (?, ?, ?, ?)",
                (namespace, key, existing["value"], now),
            )
            action = "updated"
        else:
            action = "unchanged"
        conn.execute(
            """
            UPDATE facts
            SET kind = ?, value = ?, tags = ?, pinned = ?, updated_at = ?
            WHERE id = ?
            """,
            (kind, value, tags, 1 if pinned else 0, now, existing["id"]),
        )
    else:
        conn.execute(
            """
            INSERT INTO facts (namespace, key, kind, value, tags, pinned, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (namespace, key, kind, value, tags, 1 if pinned else 0, now, now),
        )
    conn.commit()
    conn.close()
    return {"status": action, "namespace": namespace, "key": key, "kind": kind, "pinned": pinned}


def _fts_query(raw: str) -> str:
    tokens = [t.strip('"\'()*:^') for t in raw.split() if t.strip('"\'()*:^')]
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens[:12])


def recall_facts(
    query: str,
    namespace: str = "",
    limit: int = 8,
    include_anchors: bool = True,
    db_path: str = DEFAULT_DB,
) -> list[dict]:
    conn = connect(db_path)
    results = []
    seen_ids = set()

    if include_anchors:
        if namespace:
            anchor_rows = conn.execute(
                "SELECT * FROM facts WHERE pinned = 1 AND namespace IN (?, 'global') ORDER BY updated_at DESC LIMIT ?",
                (namespace, max(4, limit)),
            ).fetchall()
        else:
            anchor_rows = conn.execute(
                "SELECT * FROM facts WHERE pinned = 1 ORDER BY updated_at DESC LIMIT ?",
                (max(4, limit),),
            ).fetchall()
        for r in anchor_rows:
            seen_ids.add(r["id"])
            results.append(dict(r))

    q = _fts_query(query)
    if q:
        try:
            if namespace:
                rows = conn.execute(
                    """
                    SELECT f.* FROM facts_fts fts
                    JOIN facts f ON f.id = fts.rowid
                    WHERE facts_fts MATCH ? AND f.namespace IN (?, 'global')
                    ORDER BY bm25(facts_fts), f.updated_at DESC
                    LIMIT ?
                    """,
                    (q, namespace, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT f.* FROM facts_fts fts
                    JOIN facts f ON f.id = fts.rowid
                    WHERE facts_fts MATCH ?
                    ORDER BY bm25(facts_fts), f.updated_at DESC
                    LIMIT ?
                    """,
                    (q, limit),
                ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for r in rows:
            if r["id"] not in seen_ids:
                seen_ids.add(r["id"])
                results.append(dict(r))

    # Substring fallback if FTS returned nothing
    if len(results) < limit and query.strip():
        like = f"%{query.strip()}%"
        if namespace:
            rows = conn.execute(
                """
                SELECT * FROM facts
                WHERE namespace IN (?, 'global') AND (key LIKE ? OR value LIKE ? OR tags LIKE ?)
                ORDER BY updated_at DESC LIMIT ?
                """,
                (namespace, like, like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM facts
                WHERE key LIKE ? OR value LIKE ? OR tags LIKE ?
                ORDER BY updated_at DESC LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
        for r in rows:
            if r["id"] not in seen_ids:
                seen_ids.add(r["id"])
                results.append(dict(r))

    if seen_ids:
        conn.executemany(
            "UPDATE facts SET recall_count = recall_count + 1 WHERE id = ?",
            [(i,) for i in seen_ids],
        )
        conn.commit()
    conn.close()
    return results[: limit + (4 if include_anchors else 0)]


def get_anchors(namespace: str = "", limit: int = 20, db_path: str = DEFAULT_DB) -> list[dict]:
    conn = connect(db_path)
    if namespace:
        rows = conn.execute(
            """
            SELECT * FROM facts
            WHERE namespace IN (?, 'global') AND (pinned = 1 OR kind = 'decision')
            ORDER BY pinned DESC, updated_at DESC LIMIT ?
            """,
            (namespace, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM facts
            WHERE pinned = 1 OR kind = 'decision'
            ORDER BY pinned DESC, updated_at DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def forget_fact(namespace: str, key: str, db_path: str = DEFAULT_DB) -> dict:
    conn = connect(db_path)
    cur = conn.execute("DELETE FROM facts WHERE namespace = ? AND key = ?", (namespace, key))
    conn.commit()
    conn.close()
    return {"deleted": cur.rowcount, "namespace": namespace, "key": key}


def format_facts(rows: list[dict]) -> str:
    if not rows:
        return "(no orbital facts matched)"
    lines = []
    for r in rows:
        pin = " [PINNED]" if r.get("pinned") else ""
        tags = f" tags={r['tags']}" if r.get("tags") else ""
        lines.append(f"- [{r['namespace']}/{r['kind']}{pin}] `{r['key']}`: {r['value']}{tags}")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description="Orbital Memory exact-fact CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("store")
    ps.add_argument("namespace")
    ps.add_argument("key")
    ps.add_argument("value")
    ps.add_argument("--kind", default="fact")
    ps.add_argument("--tags", default="")
    ps.add_argument("--pinned", action="store_true")

    pr = sub.add_parser("recall")
    pr.add_argument("query")
    pr.add_argument("--namespace", default="")
    pr.add_argument("--limit", type=int, default=8)
    pr.add_argument("--no-anchors", action="store_true")

    pa = sub.add_parser("anchors")
    pa.add_argument("--namespace", default="")

    pf = sub.add_parser("forget")
    pf.add_argument("namespace")
    pf.add_argument("key")

    args = p.parse_args()
    if args.cmd == "store":
        print(json.dumps(store_fact(args.namespace, args.key, args.value, args.kind, args.tags, args.pinned)))
    elif args.cmd == "recall":
        print(format_facts(recall_facts(args.query, args.namespace, args.limit, not args.no_anchors)))
    elif args.cmd == "anchors":
        print(format_facts(get_anchors(args.namespace)))
    elif args.cmd == "forget":
        print(json.dumps(forget_fact(args.namespace, args.key)))


if __name__ == "__main__":
    main()
