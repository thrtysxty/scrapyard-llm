"""codegraph.py: Fast, zero-dependency per-repo Python + Swift 6 code graph indexer & query CLI.

Stores one isolated SQLite graph per repo in ~/.cache/codegraph/<repo>.db
(plus a lightweight registry.json) with exact signatures, imports, line ranges,
and 1-hop symbol/call edges for LLM context injection.

Usage:
  python3 codegraph.py index /path/to/python-repo
  python3 codegraph.py index /path/to/swift-repo
  python3 codegraph.py query my-repo SymbolName
  python3 codegraph.py context my-repo /tmp/test_file.py
"""

import argparse
import ast
import json
import os
import re
import sqlite3
import sys
import time

CACHE_ROOT = os.environ.get("CODEGRAPH_DIR", os.path.expanduser("~/.cache/codegraph"))

SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
    ".build", "DerivedData", "build", "dist", ".mypy_cache", ".ruff_cache",
    "models", "models_flux2_klein", "models_3060", "_archive", ".swiftpm",
    "Pods", "Carthage", ".cache", "site-packages", "miniconda3",
}

SWIFT_DECL_RE = re.compile(
    r"^\s*(?:(?:public|private|fileprivate|internal|open|final|static|class|override|mutating|nonmutating|async|@MainActor|@Observable|@Sendable|actor)\s+)*"
    r"(struct|class|actor|enum|protocol|extension|func|typealias)\s+([A-Za-z_][A-Za-z0-9_]*)(.*)$"
)
SWIFT_IMPORT_RE = re.compile(r"^\s*import\s+([A-Za-z0-9_.]+)")
SWIFT_CALL_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*|[a-z_][A-Za-z0-9_]*)\s*\(")


def db_path_for(repo_name: str) -> str:
    os.makedirs(CACHE_ROOT, exist_ok=True)
    return os.path.join(CACHE_ROOT, f"{repo_name}.db")


def init_db(conn: sqlite3.Connection):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY,
            rel_path TEXT UNIQUE,
            abs_path TEXT,
            lang TEXT,
            mtime REAL,
            size_bytes INTEGER
        );
        CREATE TABLE IF NOT EXISTS imports (
            id INTEGER PRIMARY KEY,
            file_id INTEGER,
            module TEXT,
            name TEXT,
            line INTEGER
        );
        CREATE TABLE IF NOT EXISTS symbols (
            id INTEGER PRIMARY KEY,
            file_id INTEGER,
            parent TEXT,
            name TEXT,
            kind TEXT,
            signature TEXT,
            start_line INTEGER,
            end_line INTEGER,
            doc TEXT
        );
        CREATE TABLE IF NOT EXISTS edges (
            id INTEGER PRIMARY KEY,
            source_file_id INTEGER,
            source_symbol TEXT,
            target_name TEXT,
            kind TEXT,
            line INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
        CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_id);
        CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_name);
        CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_symbol);
        CREATE INDEX IF NOT EXISTS idx_imports_file ON imports(file_id);
        """
    )


def format_py_sig(node) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
        try:
            args_str = ast.unparse(node.args)
        except Exception:
            args_str = "..."
        ret = ""
        if node.returns is not None:
            try:
                ret = " -> " + ast.unparse(node.returns)
            except Exception:
                pass
        return f"{prefix}{node.name}({args_str}){ret}"
    if isinstance(node, ast.ClassDef):
        bases = []
        for b in node.bases:
            try:
                bases.append(ast.unparse(b))
            except Exception:
                pass
        base_str = f"({', '.join(bases)})" if bases else ""
        return f"class {node.name}{base_str}"
    return node.name


def index_python_file(conn: sqlite3.Connection, file_id: int, text: str):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                conn.execute(
                    "INSERT INTO imports (file_id, module, name, line) VALUES (?, ?, ?, ?)",
                    (file_id, alias.name, alias.asname or alias.name, node.lineno),
                )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                conn.execute(
                    "INSERT INTO imports (file_id, module, name, line) VALUES (?, ?, ?, ?)",
                    (file_id, mod, alias.name, node.lineno),
                )

    def visit_block(stmts, parent=""):
        for node in stmts:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "class" if isinstance(node, ast.ClassDef) else ("method" if parent else "function")
                sig = format_py_sig(node)
                doc = (ast.get_docstring(node) or "").splitlines()[0][:180] if ast.get_docstring(node) else ""
                end_line = getattr(node, "end_lineno", node.lineno) or node.lineno
                conn.execute(
                    "INSERT INTO symbols (file_id, parent, name, kind, signature, start_line, end_line, doc) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (file_id, parent, node.name, kind, sig, node.lineno, end_line, doc),
                )
                sym_key = f"{parent}.{node.name}" if parent else node.name
                # Extract call edges inside this symbol
                seen_calls = set()
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call):
                        target = None
                        if isinstance(sub.func, ast.Name):
                            target = sub.func.id
                        elif isinstance(sub.func, ast.Attribute):
                            target = sub.func.attr
                        if target and target not in seen_calls and not target.startswith("__"):
                            seen_calls.add(target)
                            conn.execute(
                                "INSERT INTO edges (source_file_id, source_symbol, target_name, kind, line) VALUES (?, ?, ?, ?, ?)",
                                (file_id, sym_key, target, "call", getattr(sub, "lineno", node.lineno)),
                            )
                if isinstance(node, ast.ClassDef):
                    visit_block(node.body, parent=node.name)

    visit_block(tree.body)


def index_swift_file(conn: sqlite3.Connection, file_id: int, text: str):
    lines = text.splitlines()
    current_type = ""
    for lineno, line in enumerate(lines, 1):
        im = SWIFT_IMPORT_RE.match(line)
        if im:
            conn.execute(
                "INSERT INTO imports (file_id, module, name, line) VALUES (?, ?, ?, ?)",
                (file_id, im.group(1), im.group(1), lineno),
            )
            continue
        dm = SWIFT_DECL_RE.match(line)
        if dm:
            kind, name, rest = dm.group(1), dm.group(2), dm.group(3).strip()
            sig = f"{kind} {name}{rest}".rstrip("{").strip()
            if len(sig) > 180:
                sig = sig[:177] + "..."
            parent = current_type if kind == "func" else ""
            if kind in ("struct", "class", "actor", "enum", "protocol", "extension"):
                current_type = name
            conn.execute(
                "INSERT INTO symbols (file_id, parent, name, kind, signature, start_line, end_line, doc) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (file_id, parent, name, kind, sig, lineno, lineno, ""),
            )
            continue
        if current_type:
            for cm in SWIFT_CALL_RE.finditer(line):
                callee = cm.group(1)
                if callee not in ("if", "for", "while", "switch", "guard", "return", "print", "self"):
                    conn.execute(
                        "INSERT INTO edges (source_file_id, source_symbol, target_name, kind, line) VALUES (?, ?, ?, ?, ?)",
                        (file_id, current_type, callee, "call", lineno),
                    )


def index_repo(repo_dir: str, repo_name: str = ""):
    repo_dir = os.path.abspath(repo_dir)
    if not repo_name:
        repo_name = os.path.basename(repo_dir.rstrip("/"))
    db_path = db_path_for(repo_name)
    t0 = time.time()

    if os.path.exists(db_path):
        os.remove(db_path)

    conn = sqlite3.connect(db_path)
    init_db(conn)
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('repo_dir', ?)", (repo_dir,))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('repo_name', ?)", (repo_name,))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('indexed_at', ?)", (str(int(time.time())),))

    file_count = 0
    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for fname in files:
            ext = os.path.splitext(fname)[1].lower()
            if ext not in (".py", ".swift"):
                continue
            abs_p = os.path.join(root, fname)
            rel_p = os.path.relpath(abs_p, repo_dir)
            try:
                st = os.stat(abs_p)
                if st.st_size > 512_000:
                    continue
                with open(abs_p, "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
            except OSError:
                continue

            lang = "python" if ext == ".py" else "swift"
            cur = conn.execute(
                "INSERT INTO files (rel_path, abs_path, lang, mtime, size_bytes) VALUES (?, ?, ?, ?, ?)",
                (rel_p, abs_p, lang, st.st_mtime, st.st_size),
            )
            file_id = cur.lastrowid
            if lang == "python":
                index_python_file(conn, file_id, text)
            else:
                index_swift_file(conn, file_id, text)
            file_count += 1

    conn.commit()
    sym_cnt = conn.execute("SELECT count(*) FROM symbols").fetchone()[0]
    edge_cnt = conn.execute("SELECT count(*) FROM edges").fetchone()[0]
    conn.close()

    # Update registry
    reg_path = os.path.join(CACHE_ROOT, "registry.json")
    reg = {}
    if os.path.exists(reg_path):
        try:
            reg = json.load(open(reg_path))
        except Exception:
            reg = {}
    reg[repo_name] = {
        "repo_dir": repo_dir,
        "db_path": db_path,
        "files": file_count,
        "symbols": sym_cnt,
        "edges": edge_cnt,
        "indexed_at": int(time.time()),
    }
    json.dump(reg, open(reg_path, "w"), indent=2)
    print(f"[codegraph] indexed '{repo_name}' ({repo_dir}) -> {db_path} | files={file_count} symbols={sym_cnt} edges={edge_cnt} in {time.time()-t0:.2f}s")


def extract_referenced_names(target_path: str) -> set:
    if not os.path.exists(target_path):
        return set()
    text = open(target_path, "r", encoding="utf-8", errors="ignore").read()
    names = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b", text))
    return names


def build_context_for_target(repo_name: str, target_path: str, extra_symbols=None, max_chars: int = 12000) -> str:
    db_path = db_path_for(repo_name)
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"Code graph not found for '{repo_name}'. Run: python3 codegraph.py index <repo_dir>")

    conn = sqlite3.connect(db_path)
    names = extract_referenced_names(target_path)
    if extra_symbols:
        names.update(extra_symbols)

    matched_files = {}
    for name in sorted(names):
        rows = conn.execute(
            """
            SELECT f.rel_path, f.abs_path, s.parent, s.name, s.kind, s.signature, s.start_line, s.end_line, s.doc
            FROM symbols s JOIN files f ON s.file_id = f.id
            WHERE s.name = ?
            LIMIT 6
            """,
            (name,),
        ).fetchall()
        for rel_p, abs_p, parent, sname, kind, sig, sl, el, doc in rows:
            if os.path.abspath(abs_p) == os.path.abspath(target_path):
                continue
            matched_files.setdefault(rel_p, {"abs": abs_p, "symbols": []})
            matched_files[rel_p]["symbols"].append((parent, sname, kind, sig, sl, el, doc))

    lines = [f"=== Code Graph Context ({repo_name}) ==="]
    total_chars = 0
    for rel_p, info in sorted(matched_files.items(), key=lambda kv: -len(kv[1]["symbols"])):
        # Get all symbols in that matched file so LLM sees full class/module API
        file_syms = conn.execute(
            """
            SELECT s.parent, s.name, s.kind, s.signature, s.start_line, s.end_line, s.doc
            FROM symbols s JOIN files f ON s.file_id = f.id
            WHERE f.rel_path = ?
            ORDER BY s.start_line
            """,
            (rel_p,),
        ).fetchall()
        file_imports = conn.execute(
            """
            SELECT DISTINCT i.module, i.name
            FROM imports i JOIN files f ON i.file_id = f.id
            WHERE f.rel_path = ?
            LIMIT 25
            """,
            (rel_p,),
        ).fetchall()

        block = [f"\n## File: {rel_p}"]
        if file_imports:
            imp_str = ", ".join(f"{m}.{n}" if m and m != n else (m or n) for m, n in file_imports[:15])
            block.append(f"Imports: {imp_str}")
        block.append("Symbols:")
        for parent, sname, kind, sig, sl, el, doc in file_syms[:40]:
            indent = "  " if parent else ""
            doc_s = f"  # {doc}" if doc else ""
            block.append(f"{indent}- L{sl}-{el} [{kind}] `{sig}`{doc_s}")

        # Include exact source excerpts for matched functions/classes if budget allows
        try:
            src_lines = open(info["abs"], "r", encoding="utf-8", errors="ignore").read().splitlines()
            seen_ranges = set()
            for parent, sname, kind, sig, sl, el, doc in info["symbols"]:
                if (sl, el) in seen_ranges or (el - sl) > 120:
                    continue
                seen_ranges.add((sl, el))
                snippet = "\n".join(src_lines[max(0, sl - 1): min(len(src_lines), el)])
                if total_chars + len(snippet) < max_chars:
                    block.append(f"\n### Source: {rel_p}:{sl}-{el} ({sname})\n```python\n{snippet}\n```")
        except OSError:
            pass

        chunk = "\n".join(block)
        if total_chars + len(chunk) > max_chars:
            break
        lines.append(chunk)
        total_chars += len(chunk)

    conn.close()
    return "\n".join(lines)


def query_symbol(repo_name: str, term: str):
    db_path = db_path_for(repo_name)
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        """
        SELECT f.rel_path, s.parent, s.name, s.kind, s.signature, s.start_line, s.end_line
        FROM symbols s JOIN files f ON s.file_id = f.id
        WHERE s.name LIKE ?
        ORDER BY f.rel_path, s.start_line
        LIMIT 30
        """,
        (f"%{term}%",),
    ).fetchall()
    print(f"=== Matches for '{term}' in '{repo_name}' ({len(rows)}) ===")
    for rel_p, parent, name, kind, sig, sl, el in rows:
        qual = f"{parent}.{name}" if parent else name
        print(f"  {rel_p}:{sl}-{el} [{kind}] {sig}")
    callers = conn.execute(
        """
        SELECT DISTINCT f.rel_path, e.source_symbol, e.line
        FROM edges e JOIN files f ON e.source_file_id = f.id
        WHERE e.target_name = ?
        LIMIT 20
        """,
        (term,),
    ).fetchall()
    if callers:
        print(f"=== Callers of '{term}' ({len(callers)}) ===")
        for rel_p, src, ln in callers:
            print(f"  {rel_p}:{ln} <- {src}")
    conn.close()


def main():
    p = argparse.ArgumentParser(description="Per-repo Python + Swift 6 code graph CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("index", help="Index a repository into ~/.cache/codegraph/<repo>.db")
    pi.add_argument("repo_dir", help="Path to repository")
    pi.add_argument("--name", default="", help="Override repo name")

    pq = sub.add_parser("query", help="Query symbols and callers in a repo graph")
    pq.add_argument("repo", help="Repo name")
    pq.add_argument("term", help="Symbol name or substring")

    pc = sub.add_parser("context", help="Generate compact LLM code-graph context for a target file")
    pc.add_argument("repo", help="Repo name")
    pc.add_argument("target", help="Target file path")
    pc.add_argument("--max-chars", type=int, default=12000)

    args = p.parse_args()
    if args.cmd == "index":
        index_repo(args.repo_dir, args.name)
    elif args.cmd == "query":
        query_symbol(args.repo, args.term)
    elif args.cmd == "context":
        print(build_context_for_target(args.repo, args.target, max_chars=args.max_chars))


if __name__ == "__main__":
    main()
