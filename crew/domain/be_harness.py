"""Black-box harness executed in a subprocess against the generated backend + schema.

usage: python be_harness.py <workdir>   (workdir holds reading_list.py and schema.sql)
Prints a JSON list of {id, passed, detail}.
"""
import importlib.util
import json
import pathlib
import sqlite3
import sys

work = pathlib.Path(sys.argv[1])
results = []


def record(cid, passed, detail="ok"):
    results.append({"id": cid, "passed": passed, "detail": detail})


def check(cid):
    def deco(fn):
        try:
            fn()
            record(cid, True)
        except AssertionError as exc:
            record(cid, False, str(exc) or "assertion failed")
        except Exception as exc:  # generated code may raise anything
            record(cid, False, f"{type(exc).__name__}: {exc}")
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
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema)
    return conn


U = "https://example.com/"


@check("be.add")
def _():
    c = fresh()
    status, item = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a", "title": "A"})
    assert status == 201, f"POST new item should return 201, got {status}"
    assert item["url"] == U + "a" and item["title"] == "A" and "id" in item, f"bad item shape: {item}"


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
    assert s2 == 200 and i2["id"] == i1["id"], f"duplicate save should return 200 + existing item, got {s2}"
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u1")
    assert len(listing["items"]) == 1, f"expected 1 item after duplicate save, got {len(listing['items'])}"


@check("be.order")
def _():
    c = fresh()
    for n in "abc":
        rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + n})
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u1")
    got = [i["url"][-1] for i in listing["items"]]
    assert got == ["c", "b", "a"], f"expected newest first ['c','b','a'], got {got}"


@check("be.remove")
def _():
    c = fresh()
    _, item = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a"})
    status, _ = rl.handle_request(c, "DELETE", f"/api/reading-list/{item['id']}", "u1")
    assert status == 204, f"DELETE should return 204, got {status}"
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u1")
    assert listing["items"] == [], "item still listed after delete"
    status, _ = rl.handle_request(c, "DELETE", f"/api/reading-list/{item['id']}", "u1")
    assert status == 404, f"deleting a missing item should return 404, got {status}"


@check("be.isolation")
def _():
    c = fresh()
    _, item = rl.handle_request(c, "POST", "/api/reading-list", "u1", {"url": U + "a"})
    status, _ = rl.handle_request(c, "DELETE", f"/api/reading-list/{item['id']}", "u2")
    assert status == 404, f"another user must not delete my item, got {status}"
    _, listing = rl.handle_request(c, "GET", "/api/reading-list", "u2")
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
