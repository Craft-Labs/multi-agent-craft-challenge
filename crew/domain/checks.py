"""Executable QA for the reading-list domain.

QA does not "review" code by reading it. It runs it:
* DB   - executes the DDL in an in-memory SQLite and inspects the catalog.
* BE   - runs a black-box harness (subprocess, timeout) against the module + the *DB agent's* schema.
* FE   - structural checks against the Tech Lead's contract (element ids, routes) + `node --check`
         on the inline script when Node is available.

Checks are mapped to acceptance criteria through their business `topic`, so a failure can be
traced to the exact criterion it endangers - that is what makes upward escalation precise.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from . import templates as T

HARNESS = Path(__file__).with_name("be_harness.py")

# topic -> role -> check ids
TOPIC_CHECKS = {
    "add": {"db": ["db.columns"], "be": ["be.add", "be.validation"], "fe": ["fe.api_add"]},
    "dedupe": {"db": ["db.unique"], "be": ["be.dedupe"]},
    "order": {"be": ["be.order"]},
    "remove": {"be": ["be.remove", "be.isolation"], "fe": ["fe.remove"]},
    "ui": {"fe": ["fe.structure"]},
    "realtime": {"be": ["be.realtime"]},
}
BASELINE = {"db": ["db.executes", "db.columns"], "be": ["be.imports"], "fe": ["fe.syntax"]}
ROLE_PATH = {"db": T.DB_PATH, "be": T.BE_PATH, "fe": T.FE_PATH}


def _res(cid, passed, detail="ok", ac="*"):
    return {"id": cid, "ac": ac, "passed": passed, "detail": detail}


# -- DB ----------------------------------------------------------------------
def _db_checks(sql: str) -> list[dict]:
    out = []
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(sql)
        out.append(_res("db.executes", True))
    except sqlite3.Error as exc:
        return [_res("db.executes", False, f"schema does not execute: {exc}")] + [
            _res(c, False, "schema does not execute") for c in ("db.columns", "db.unique")]
    cols = {r[1] for r in conn.execute("PRAGMA table_info(reading_list_items)")}
    need = {"user_id", "url", "title", "saved_at"}
    out.append(_res("db.columns", need <= cols,
                    "ok" if need <= cols else f"table reading_list_items missing columns {sorted(need - cols)}"))
    unique = False
    for _, name, is_unique, *_ in conn.execute("PRAGMA index_list(reading_list_items)"):
        if is_unique and [r[2] for r in conn.execute(f"PRAGMA index_info({name})")] == ["user_id", "url"]:
            unique = True
    out.append(_res("db.unique", unique,
                    "ok" if unique else "no UNIQUE constraint/index on (user_id, url): duplicates are possible"))
    return out


def schema_executes(sql: str) -> bool:
    return _db_checks(sql)[0]["passed"]


# -- BE ----------------------------------------------------------------------
def _be_checks(code: str, schema_sql: str) -> list[dict]:
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "reading_list.py").write_text(code, encoding="utf-8")
        (Path(d) / "schema.sql").write_text(schema_sql, encoding="utf-8")
        try:
            proc = subprocess.run([sys.executable, "-I", str(HARNESS), d], capture_output=True,
                                  text=True, timeout=20, cwd=d)
            rows = json.loads(proc.stdout.strip().splitlines()[-1])
        except subprocess.TimeoutExpired:
            return [_res("be.imports", False, "harness timed out (>20s): infinite loop or blocking call?")]
        except Exception as exc:
            return [_res("be.imports", False, f"harness crashed: {exc}; stderr={proc.stderr[-300:] if 'proc' in locals() else ''}")]
    return [_res(r["id"], r["passed"], r["detail"]) for r in rows]


# -- FE ----------------------------------------------------------------------
def _fe_checks(html: str) -> list[dict]:
    out = []
    m = re.search(r"<script[^>]*>(.*?)</script>", html, re.S)
    script = m.group(1) if m else ""
    node = shutil.which("node")
    if not m:
        out.append(_res("fe.syntax", False, "no inline <script> found"))
    elif not node:
        out.append(_res("fe.syntax", True, "node not installed: JS syntax not checked"))
    else:
        with tempfile.TemporaryDirectory() as d:
            js = Path(d) / "app.js"
            js.write_text(script, encoding="utf-8")
            p = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, timeout=20)
            out.append(_res("fe.syntax", p.returncode == 0, "ok" if p.returncode == 0 else p.stderr.strip()[-300:]))
    missing = [h for h in ('id="add-form"', 'id="reading-list"') if h not in html]
    out.append(_res("fe.structure", not missing,
                    "ok" if not missing else f"missing contract hooks: {missing}"))
    api_ok = "/api/reading-list" in script and "POST" in script
    out.append(_res("fe.api_add", api_ok, "ok" if api_ok else "script does not POST to /api/reading-list"))
    rm_ok = "DELETE" in script and "remove-btn" in html + script
    out.append(_res("fe.remove", rm_ok, "ok" if rm_ok else "no remove button (.remove-btn) wired to DELETE"))
    return out


# -- entry point -------------------------------------------------------------
def run_checks(role: str, criteria: list, files: dict, db_files: dict):
    """Run every check this task is accountable for.

    Returns None when the task is *blocked* (BE tests need a schema that executes); the caller
    leaves the task untouched instead of burning one of its retries on someone else's bug.
    """
    path = ROLE_PATH[role]
    src = files.get(path)
    wanted: dict[str, str] = {c: "*" for c in BASELINE[role]}
    for crit in criteria:
        for cid in TOPIC_CHECKS.get(crit["topic"], {}).get(role, []):
            wanted[cid] = crit["id"]

    if src is None:
        return [_res(cid, False, f"expected file {path} was not produced", ac) for cid, ac in wanted.items()]

    if role == "db":
        found = _db_checks(src)
    elif role == "fe":
        found = _fe_checks(src)
    else:
        schema = db_files.get(T.DB_PATH)
        if schema is None or not schema_executes(schema):
            return None
        found = _be_checks(src, schema)

    by_id = {r["id"]: r for r in found}
    results = []
    for cid, ac in wanted.items():
        r = by_id.get(cid) or _res(cid, False, "check did not run")
        results.append({**r, "ac": ac})
    return results
