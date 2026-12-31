"""The human-PM chat: session mechanics (pause/resume via interrupt) and the HTTP layer."""
import http.client
import json
import time
import urllib.request

import pytest

from crew.web.server import make_server
from crew.web.session import ChatSession
import threading

BASE = [{"topic": "add"}, {"topic": "dedupe"}, {"topic": "order"}]


def start(rows=BASE, faults=None, **kw):
    return ChatSession("save articles to a reading list", rows, faults or {}, latency=0, out_dir=None, **kw).start()


def wait(s, *states, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if s.status in states:
            return s
        time.sleep(0.02)
    raise AssertionError(f"timeout: status={s.status} error={s.error}")


def test_accept_flow_and_human_pm_makes_no_llm_calls():
    s = start(faults={"db_missing_unique": True})
    wait(s, "waiting")
    assert s.ask["kind"] == "acceptance" and s.ask["delivery"]["verified"] == ["AC1", "AC2", "AC3"]
    s.answer({"action": "accept"})
    wait(s, "done")
    assert s.final["status"] == "accepted" and s.final["metrics"]["success"]
    assert not any(r.actor == "pm" for r in s.ctx.records()), "the PM seat is a human: zero PM LLM calls"
    assert [e["seq"] for e in s.state["audit"]] == [e["seq"] for e in s.ctx.events], "audit trail is complete"


def test_untestable_criterion_escalates_to_the_human_who_drops_it():
    s = start(BASE + [{"topic": "custom", "text": "make it delightful"}])
    wait(s, "waiting")
    assert s.ask["kind"] == "escalation" and s.ask["escalation"]["kind"] == "cannot_decompose"
    assert s.ask["escalation"]["failing_criteria"] == ["AC4"]
    kept = [c for c in s.ask["criteria"] if c["testable"]]
    s.answer({"action": "revise", "criteria": kept, "note": "too fluffy"})
    wait(s, "waiting")
    assert s.ask["kind"] == "acceptance"
    s.answer({"action": "accept"})
    wait(s, "done")
    deferred = s.final and s.state["story"]["deferred"]
    assert [c["id"] for c in deferred] == ["AC4"] and "too fluffy" in deferred[0]["reason"]
    assert s.state["story"]["version"] == 2 and s.state["pm_rewrites"] == 1


def test_exhausted_retries_escalate_and_human_can_defer_the_blocker():
    s = start(BASE + [{"topic": "realtime"}], faults={"be_realtime_unfixable": True})
    wait(s, "waiting")
    esc = s.ask["escalation"]
    assert esc["kind"] == "retries_exhausted" and esc["failing_criteria"] == ["AC4"]
    assert any(e["kind"] == "guard" for e in s.ctx.events)
    s.answer({"action": "revise", "criteria": [c for c in s.ask["criteria"] if c["id"] != "AC4"]})
    wait(s, "waiting")
    s.answer({"action": "accept"})
    wait(s, "done")
    assert s.final["metrics"]["success"] and s.final["metrics"]["criteria_deferred"] == 1


def test_human_can_reject_a_delivery_and_send_the_story_back():
    s = start()
    wait(s, "waiting")
    s.answer({"action": "revise", "criteria": s.ask["criteria"][:2], "note": "scope it down"})
    wait(s, "waiting")
    assert s.ask["story_version"] == 2 and len(s.ask["criteria"]) == 2
    assert [e["kind"] for e in s.state["escalations"]] == ["acceptance_rejected"]
    s.answer({"action": "abort", "note": "enough"})
    wait(s, "done")
    assert s.final["status"] == "failed"


def test_pm_rewrite_budget_guard_applies_to_humans_too():
    s = start(max_rewrites=1)
    wait(s, "waiting")
    s.answer({"action": "revise", "criteria": s.ask["criteria"]})
    wait(s, "waiting")
    s.answer({"action": "revise", "criteria": s.ask["criteria"]})
    wait(s, "done")
    assert s.final["status"] == "failed"
    assert any(e["kind"] == "guard" and "rewrite budget" in e["summary"] for e in s.ctx.events)


def test_invalid_answers_are_rejected_and_do_not_unblock_the_crew():
    s = start(BASE + [{"topic": "custom", "text": "delightful"}])
    wait(s, "waiting")
    with pytest.raises(ValueError, match="nothing to accept"):
        s.answer({"action": "accept"})
    with pytest.raises(ValueError):
        s.answer({"action": "shrug"})
    assert s.status == "waiting"
    s.answer({"action": "abort"})
    wait(s, "done")
    with pytest.raises(ValueError, match="not waiting"):
        s.answer({"action": "abort"})


def test_session_reports_which_backend_and_model_it_runs_on():
    s = start()
    assert s.poll()["backend"] == {"kind": "mock", "model": None}
    wait(s, "waiting")
    s.answer({"action": "abort"})
    wait(s, "done")


def test_session_requires_a_criterion():
    with pytest.raises(ValueError):
        ChatSession("x", [{"topic": "custom", "text": "  "}], {}, latency=0, out_dir=None)


@pytest.fixture
def server():
    srv = make_server(port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, path, body=None, host=None):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
                 {"Host": host or f"127.0.0.1:{port}", "Content-Type": "application/json"})
    r = conn.getresponse()
    return r.status, json.loads(r.read() or b"{}") if "json" in r.getheader("Content-Type", "") else r.read()


def test_http_roundtrip(server):
    code, cfg = call(server, "/api/config")
    assert code == 200 and {p["name"] for p in cfg["presets"]} == {"happy", "vague", "stuck"}
    assert cfg["anthropic_model"].startswith("claude") and isinstance(cfg["ollama"], list)
    code, page = call(server, "/")
    assert code == 200 and b"you are the PM" in page
    code, made = call(server, "/api/sessions", {"request": "save articles", "latency": 0,
                                                "criteria": [{"topic": "add"}, {"topic": "order"}]})
    assert code == 200
    sid = made["id"]
    server.sessions[sid].out_dir = None
    end = time.time() + 60
    while time.time() < end:
        _, poll = call(server, f"/api/sessions/{sid}?since=0")
        if poll["status"] == "waiting":
            break
        time.sleep(0.05)
    assert poll["ask"]["kind"] == "acceptance" and poll["snapshot"]["tasks"]
    assert call(server, f"/api/sessions/{sid}/answer", {"action": "accept"})[0] == 200
    end = time.time() + 30
    while time.time() < end and call(server, f"/api/sessions/{sid}?since=0")[1]["status"] != "done":
        time.sleep(0.05)
    _, done = call(server, f"/api/sessions/{sid}?since=0")
    assert done["final"]["status"] == "accepted"
    _, files = call(server, f"/api/sessions/{sid}/files")
    assert "backend/reading_list.py" in files["files"]


def test_http_rejects_bad_input_and_foreign_hosts(server):
    assert call(server, "/api/sessions", {"request": "", "criteria": [{"topic": "add"}]})[0] == 400
    assert call(server, "/api/sessions", {"request": "x", "criteria": []})[0] == 400
    assert call(server, "/api/sessions/nope/answer", {"action": "accept"})[0] == 404
    assert call(server, "/api/config", host="evil.example.com")[0] == 403
