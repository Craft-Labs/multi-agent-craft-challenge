"""Reference artifacts for the reading-list domain.

The mock LLM "writes" these. Each template has switches that reproduce realistic
mistakes (wrong ordering, missing UNIQUE constraint, missing push feed) so the
QA retry loop has something genuine to catch. The real QA harness executes the
result - nothing here is pre-marked as passing or failing.
"""

DB_PATH = "db/schema.sql"
BE_PATH = "backend/reading_list.py"
FE_PATH = "frontend/index.html"


def db_schema(unique: bool = True) -> str:
    uniq = ",\n  UNIQUE (user_id, url)" if unique else ""
    return f"""CREATE TABLE IF NOT EXISTS reading_list_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  url TEXT NOT NULL,
  title TEXT NOT NULL,
  saved_at TEXT NOT NULL{uniq}
);

CREATE INDEX IF NOT EXISTS idx_reading_list_user_saved
  ON reading_list_items (user_id, saved_at DESC);
"""


def backend(order: str = "DESC", realtime: bool = False) -> str:
    realtime_block = '''

_subscribers = {}


def subscribe(user_id):
    """Return a queue that receives {"type": "added"|"removed", ...} events for this user."""
    q = queue.Queue()
    _subscribers.setdefault(user_id, []).append(q)
    return q


def _publish(user_id, event):
    for q in _subscribers.get(user_id, []):
        q.put(event)
''' if realtime else '''

def _publish(user_id, event):
    pass
'''
    return f'''"""Reading-list backend. Stdlib only, transport-agnostic: handle_request() returns (status, payload)."""
import queue
import re
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlparse
{realtime_block}

def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _item(row):
    return {{"id": row[0], "url": row[1], "title": row[2], "saved_at": row[3]}}


def add_item(conn, user_id, url, title=None):
    """Save a URL for a user. Returns (item, created). Saving a duplicate returns the existing item."""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("url must be an absolute http(s) URL")
    row = conn.execute(
        "SELECT id, url, title, saved_at FROM reading_list_items WHERE user_id = ? AND url = ?",
        (user_id, url)).fetchone()
    if row:
        return _item(row), False
    cur = conn.execute(
        "INSERT INTO reading_list_items (user_id, url, title, saved_at) VALUES (?, ?, ?, ?)",
        (user_id, url, title or url, _now()))
    conn.commit()
    row = conn.execute(
        "SELECT id, url, title, saved_at FROM reading_list_items WHERE id = ?", (cur.lastrowid,)).fetchone()
    item = _item(row)
    _publish(user_id, {{"type": "added", "item": item}})
    return item, True


def list_items(conn, user_id):
    rows = conn.execute(
        "SELECT id, url, title, saved_at FROM reading_list_items WHERE user_id = ? "
        "ORDER BY saved_at {order}, id {order}", (user_id,)).fetchall()
    return [_item(r) for r in rows]


def remove_item(conn, user_id, item_id):
    cur = conn.execute("DELETE FROM reading_list_items WHERE id = ? AND user_id = ?", (item_id, user_id))
    conn.commit()
    if cur.rowcount:
        _publish(user_id, {{"type": "removed", "id": item_id}})
    return cur.rowcount > 0


def handle_request(conn, method, path, user_id, body=None):
    body = body or {{}}
    if path == "/api/reading-list":
        if method == "POST":
            try:
                item, created = add_item(conn, user_id, body.get("url"), body.get("title"))
            except ValueError as exc:
                return 400, {{"error": str(exc)}}
            return (201 if created else 200), item
        if method == "GET":
            return 200, {{"items": list_items(conn, user_id)}}
    match = re.fullmatch(r"/api/reading-list/(\\d+)", path)
    if match and method == "DELETE":
        if remove_item(conn, user_id, int(match.group(1))):
            return 204, None
        return 404, {{"error": "not found"}}
    return 404, {{"error": "not found"}}
'''


def frontend() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Reading list</title>
</head>
<body>
  <h1>My reading list</h1>
  <form id="add-form">
    <input id="url" type="url" required placeholder="https://example.com/article">
    <input id="title" type="text" placeholder="Title (optional)">
    <button type="submit">Save</button>
  </form>
  <p id="status" role="status"></p>
  <ul id="reading-list"></ul>

  <script>
    const API = "/api/reading-list";
    const list = document.getElementById("reading-list");
    const statusEl = document.getElementById("status");

    async function load() {
      const res = await fetch(API);
      const data = await res.json();
      render(data.items);
    }

    function render(items) {
      list.textContent = "";
      for (const item of items) {
        const li = document.createElement("li");
        const link = document.createElement("a");
        link.href = item.url;
        link.textContent = item.title;
        const btn = document.createElement("button");
        btn.className = "remove-btn";
        btn.textContent = "Remove";
        btn.addEventListener("click", () => remove(item.id));
        li.append(link, " ", btn);
        list.append(li);
      }
    }

    async function remove(id) {
      await fetch(`${API}/${id}`, { method: "DELETE" });
      await load();
    }

    document.getElementById("add-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const body = JSON.stringify({
        url: document.getElementById("url").value,
        title: document.getElementById("title").value || undefined,
      });
      const res = await fetch(API, { method: "POST", headers: { "Content-Type": "application/json" }, body });
      statusEl.textContent = res.ok ? "" : "Could not save that link.";
      event.target.reset();
      await load();
    });

    load();
  </script>
</body>
</html>
"""
