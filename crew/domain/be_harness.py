"""Black-box harness executed in a subprocess against the generated backend + schema.

usage: python be_harness.py <workdir>   (workdir holds reading_list.py and schema.sql)
Prints a JSON list of {id, passed, detail}.
"""
import importlib.util
import json
import pathlib
import sqlite3
import sys
import traceback

work = pathlib.Path(sys.argv[1])
results = []
HIDDEN = []   # database errors the generated code raised into its own try/except and then swallowed


def _note(sql, exc):
    HIDDEN.append(f"{type(exc).__name__}: {exc} (in: {' '.join(str(sql).split())[:90]})")


class TracingCursor(sqlite3.Cursor):
    def execute(self, sql, *a, **k):
        try:
            return super().execute(sql, *a, **k)
        except Exception as exc:
            _note(sql, exc)
            raise


class TracingConnection(sqlite3.Connection):
    """Remembers database errors, so a generic 'Failed to save item' can be traced to its real cause."""

    def cursor(self, factory=TracingCursor):
        return super().cursor(factory)

    def execute(self, sql, *a, **k):
        try:
            return super().execute(sql, *a, **k)
        except Exception as exc:
            _note(sql, exc)
            raise


def record(cid, passed, detail="ok"):
    results.append({"id": cid, "passed": passed, "detail": detail})


def where(exc):
    """Point at the line in the generated module that raised, like a QA engineer quoting the stack trace."""
    for frame in reversed(traceback.extract_tb(exc.__traceback__)):
        if frame.filename.endswith("reading_list.py"):
            return f" [reading_list.py line {frame.lineno}: {(frame.line or '').strip()[:100]}]"
    return ""


def check(cid):
    def deco(fn):
        HIDDEN.clear()
        try:
            fn()
            record(cid, True)
        except AssertionError as exc:
            hidden = f" | your code caught and hid this database error: {HIDDEN[-1]}" if HIDDEN else ""
            record(cid, False, (str(exc) or "assertion failed") + hidden)
        except Exception as exc:  # generated code may raise anything
            record(cid, False, f"{type(exc).__name__}: {exc}{where(exc)}")
        return fn
    return deco


try:
    spec = importlib.util.spec_from_file_location("reading_list", work / "reading_list.py")
    rl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rl)
    schema = (work / "schema.sql").read_text()
except Exception as exc:
    for cid in ("be.imports", "be.add", "be.validation", "be.dedupe", "be.order",
                "be.remove", "be.isolation", "be.realtime"):
        record(cid, False, f"backend not importable: {type(exc).__name__}: {exc}")
    print(json.dumps(results))
    sys.exit(0)

record("be.imports", True)


def fresh():
    conn = sqlite3.connect(":memory:", factory=TracingConnection)
    conn.executescript(schema)
    return conn


U = "https://example.com/"
ITEM_KEYS = {"id", "url", "title", "saved_at"}


def need_item(value, what):
    assert isinstance(value, dict) and ITEM_KEYS <= set(value), \
        f"{what} must be a dict with the keys id, url, title and saved_at (the item itself, not a message); got {repr(value)[:120]}"


def need_listing(value):
    items = value.get("items") if isinstance(value, dict) else None
    assert isinstance(items, list) and all(isinstance(i, dict) and ITEM_KEYS <= set(i) for i in items), \
        f"GET must return {{'items': [...]}} where each item is a dict with id, url, title, saved_at (convert DB rows to dicts); got {repr(value)[:120]}"


@check("be.add")
def _():
    c = fresh()
    status, item = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a", "title": "A"})
    assert status == 201, f"POST new item should return 201, got {status}"
    need_item(item, "POST response body")
    assert item["url"] == U + "a" and item["title"] == "A", f"saved item has wrong url/title: {repr(item)[:120]}"


@check("be.validation")
def _():
    c = fresh()
    status, _ = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": "not-a-url"})
    assert status == 400, f"invalid URL should return 400, got {status}"


@check("be.dedupe")
def _():
    c = fresh()
    s1, i1 = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a"})
    s2, i2 = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a"})
    need_item(i1, "POST response body")
    assert s2 == 200, f"saving the same URL twice should return 200 + the existing item, got {s2}"
    need_item(i2, "POST response body for a duplicate")
    assert i2["id"] == i1["id"], "duplicate save must return the existing item (same id), not create a new one"
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u1")
    need_listing(listing)
    assert len(listing["items"]) == 1, f"expected 1 item after duplicate save, got {len(listing['items'])}"


@check("be.order")
def _():
    c = fresh()
    for n in "abc":
        rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + n})
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u1")
    need_listing(listing)
    got = [i["url"][-1] for i in listing["items"]]
    hint = (" (exactly reversed: items saved within the same second share a saved_at, so sorting on saved_at alone keeps "
            "insertion order. Break ties on the id: ORDER BY saved_at DESC, id DESC)") if got == ["a", "b", "c"] else ""
    assert got == ["c", "b", "a"], f"expected newest first ['c','b','a'], got {got}{hint}"


@check("be.remove")
def _():
    c = fresh()
    _, item = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a"})
    need_item(item, "POST response body")
    status, _ = rl.handle_request(c, "DELETE", f"/api/reading-list/{item['id']}", "u1")
    assert status == 204, f"DELETE should return 204, got {status}"
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u1")
    need_listing(listing)
    assert listing["items"] == [], "item still listed after delete"
    status, _ = rl.handle_request(c, "DELETE", f"/api/reading-list/{item['id']}", "u1")
    assert status == 404, f"deleting a missing item should return 404, got {status}"


@check("be.isolation")
def _():
    c = fresh()
    _, item = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a"})
    need_item(item, "POST response body")
    status, _ = rl.handle_request(c, "DELETE", f"/api/reading-list/{item['id']}", "u2")
    assert status == 404, f"another user must not delete my item, got {status}"
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u2")
    need_listing(listing)
    assert listing["items"] == [], "u2 can see u1's items"


@check("be.realtime")
def _():
    assert hasattr(rl, "subscribe"), "module has no subscribe(user_id) function"
    c = fresh()
    q = rl.subscribe("u1")
    rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a"})
    event = q.get(timeout=1)
    assert event.get("type") == "added" and event["item"]["url"] == U + "a", f"unexpected event {event}"


print(json.dumps(results))
