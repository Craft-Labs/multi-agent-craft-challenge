"""Deterministic stand-in for an LLM, driven entirely by the *prompt it receives*.

Honesty notes (also repeated in the README and article):
* The user prompt is the real JSON payload an agent would send to Claude. The mock parses it,
  so prompts are exactly as large as they would be live - **input-token and call-count
  comparisons between architectures are real structural measurements.**
* Output text is produced by templates (and optional injected faults), so **output tokens and
  latency are simulated**. Use ``--llm anthropic`` for absolute numbers.
"""
import json
import re
import time

from ..domain import (ROLE_KEYS, ROLE_TITLES, TOPIC_LAYERS, TOPIC_TEXT, TOPICS, UNTESTABLE)
from ..domain import templates as T
from .base import LLMResult, estimate_tokens

CHECK_ADVICE = {
    "db.unique": "Add UNIQUE (user_id, url) to reading_list_items so duplicates are impossible at the database level.",
    "db.columns": "reading_list_items must have columns user_id, url, title and saved_at.",
    "be.order": "list_items must return the newest item first: ORDER BY saved_at DESC, id DESC.",
    "be.dedupe": "Saving an existing URL must return 200 with the existing item and must not insert a second row.",
    "be.realtime": "Expose subscribe(user_id) returning a queue.Queue that receives {'type': 'added', 'item': ...} events after add_item().",
    "fe.structure": "Page must contain #add-form and #reading-list as stated in the contract.",
}


# -- helpers --------------------------------------------------------------------
def _criteria_from_request(request: str) -> list:
    r = request.lower()
    has = {
        "add": any(k in r for k in ("save", "saving", "reading list", "later")),
        "dedupe": "duplicate" in r,
        "order": "newest" in r,
        "remove": "remove" in r,
        "ui": "view" in r or " see " in r,
        "realtime": any(k in r for k in ("instantly", "real time", "real-time", "devices")),
        "ux_feel": any(k in r for k in ("effortless", "delightful", "feel")),
    }
    topics = [t for t in TOPICS if has[t]] or ["add"]
    return [{"id": f"AC{i}", "topic": t, "text": TOPIC_TEXT[t], "testable": t not in UNTESTABLE}
            for i, t in enumerate(topics, 1)]


def _intake(p: dict) -> dict:
    return {"title": "Reading list", "summary": p["request"], "criteria": _criteria_from_request(p["request"])}


def _next_id(criteria: list, deferred: list) -> int:
    ids = [int(c["id"][2:]) for c in criteria + deferred]
    return max(ids, default=0) + 1


def _rewrite(p: dict) -> dict:
    story, esc = p["story"], p["escalation"]
    criteria, deferred = list(story["criteria"]), list(story.get("deferred", []))
    if esc["kind"] == "cannot_decompose":
        bad = set(esc.get("unclear_criteria", []))
        criteria = [c for c in criteria if c["id"] not in bad]
        have = {c["topic"] for c in criteria}
        n = _next_id(criteria, deferred)
        for t in ("add", "dedupe", "order", "remove", "ui"):
            if t not in have:
                criteria.append({"id": f"AC{n}", "topic": t, "text": TOPIC_TEXT[t], "testable": True})
                n += 1
        note = f"Replaced unmeasurable criteria {sorted(bad)} with concrete, testable ones."
    else:
        drop = set(esc.get("failing_criteria", []))
        for c in criteria:
            if c["id"] in drop:
                deferred.append({**c, "reason": f"Deferred after escalation: {esc['reason'][:120]}"})
        criteria = [c for c in criteria if c["id"] not in drop]
        note = f"Deferred {sorted(drop)} to a follow-up story; shipping the verified remainder."
    return {"story": {"title": story["title"], "summary": story["summary"], "criteria": criteria},
            "deferred": deferred, "note": note}


def _plan(p: dict) -> dict:
    criteria = p["story"]["criteria"]
    unclear = [c["id"] for c in criteria if not c["testable"]]
    if unclear:
        return {"can_decompose": False, "unclear_criteria": unclear,
                "reason": f"Criteria {unclear} are not measurable; no developer could verify them."}
    v = p["story"]["version"]
    topics = {c["topic"] for c in criteria}
    tasks = []
    for role in ("db", "be", "fe"):
        mine = [c for c in criteria if role in TOPIC_LAYERS.get(c["topic"], [])]
        needs_storage = role == "db" and any(c["topic"] in TOPIC_LAYERS and "be" in TOPIC_LAYERS[c["topic"]] for c in criteria)
        if mine or needs_storage:
            tasks.append({"key": ROLE_KEYS[role], "role": role, "title": ROLE_TITLES[role],
                          "criteria": mine,
                          "spec": f"Implement the {ROLE_TITLES[role].lower()} for: " + "; ".join(c["text"] for c in mine)})
    routes = [{"method": "POST", "path": "/api/reading-list", "body": {"url": "string", "title": "string?"},
               "responses": {"201": "created item", "200": "existing item (duplicate URL)", "400": "invalid URL"}},
              {"method": "GET", "path": "/api/reading-list", "responses": {"200": {"items": "newest first"}}},
              {"method": "DELETE", "path": "/api/reading-list/{id}", "responses": {"204": "removed", "404": "not found / not yours"}}]
    contract = {
        "story_version": v,
        "table": {"name": "reading_list_items", "columns": ["id", "user_id", "url", "title", "saved_at"],
                  "unique": ["user_id", "url"]},
        "backend": {"file": T.BE_PATH, "entrypoint": "handle_request(conn, method, path, user_id, body=None) -> (status, payload)",
                    "routes": routes, "item": {"id": "int", "url": "str", "title": "str", "saved_at": "iso8601"}},
        "frontend": {"file": T.FE_PATH, "hooks": {"form": "#add-form", "list": "#reading-list", "remove_button": ".remove-btn"}},
        "database": {"file": T.DB_PATH},
    }
    if "realtime" in topics:
        contract["backend"]["push"] = "subscribe(user_id) -> queue.Queue of {'type': 'added'|'removed', ...}"
    return {"can_decompose": True, "contract": contract, "tasks": tasks}


def _worker(role: str, p: dict, faults: dict) -> dict:
    task = p["task"]
    retrying = bool(task.get("feedback"))
    topics = {c["topic"] for c in task["criteria"]}
    if role == "db":
        return {"files": {T.DB_PATH: T.db_schema(unique=retrying or not faults.get("db_missing_unique"))},
                "notes": "Schema with per-user URL uniqueness." if retrying else "Initial schema."}
    if role == "be":
        order = "ASC" if (faults.get("be_order_asc") and not retrying) else "DESC"
        realtime = "realtime" in topics and not faults.get("be_realtime_unfixable")
        note = "Backend implemented."
        if "realtime" in topics and not realtime:
            note = "Could not provide push delivery with the available stdlib-only, serverless design."
        return {"files": {T.BE_PATH: T.backend(order=order, realtime=realtime)}, "notes": note}
    return {"files": {T.FE_PATH: T.frontend()}, "notes": "Page implemented against contract hooks."}


def _qa_triage(p: dict) -> dict:
    failed = [c for c in p["checks"] if not c["passed"]]
    fb = [CHECK_ADVICE.get(c["id"], f"{c['id']}: {c['detail']}") for c in failed]
    return {"summary": f"{len(failed)} check(s) failed for {p['task_id']}", "feedback": fb}


def _review(p: dict) -> dict:
    return {"decisions": [
        {"task_id": r["task_id"], "action": "reassign" if r["retry_count"] < r["max_retries"] else "escalate",
         "instructions": "Fix exactly these QA findings and keep everything else unchanged: " + " | ".join(r["feedback"])}
        for r in p["results"]]}


def _decide(p: dict) -> dict:
    f = p["facts"]
    if p["phase"] == "after_workers":
        return {"next": "qa"}
    if f["exhausted"]:
        return {"next": "rewrite"}
    if f["failed"]:
        return {"next": "rework"}
    return {"next": "deliver"}


def _accept(p: dict) -> dict:
    verified = set(p["delivery"]["verified"])
    missing = [c["id"] for c in p["story"]["criteria"] if c["id"] not in verified]
    return {"accepted": not missing, "missing": missing,
            "reason": "All acceptance criteria verified by QA." if not missing else f"Unverified criteria: {missing}"}


class MockLLM:
    def __init__(self, faults: dict | None = None, latency_scale: float = 0.0):
        self.faults, self.latency_scale = faults or {}, latency_scale

    def _respond(self, role: str, p: dict) -> dict:
        if role == "pm_intake": return _intake(p)
        if role == "pm_rewrite": return _rewrite(p)
        if role == "pm_accept": return _accept(p)
        if role == "lead_plan": return _plan(p)
        if role in ("lead_review", "sup_review"): return _review(p)
        if role == "qa_triage": return _qa_triage(p)
        if role.startswith("worker_"): return _worker(role[7:], p, self.faults)
        if role == "sup_decide": return _decide(p)
        if role == "sup_plan":
            story = _intake(p)
            return {"story": story, "plan": _plan({"story": {**story, "version": 1}})}
        if role == "sup_rewrite":
            out = _rewrite(p)
            out["plan"] = _plan({"story": {**out["story"], "version": p["next_version"]}})
            return out
        raise ValueError(f"mock has no handler for role {role}")

    def complete(self, role: str, system: str, user: str) -> LLMResult:
        out = json.dumps(self._respond(role, json.loads(user)))
        in_tok, out_tok = estimate_tokens(system + user), estimate_tokens(out)
        if self.latency_scale:
            time.sleep(self.latency_scale * (0.6 + out_tok / 60 + in_tok / 8000))
        return LLMResult(out, in_tok, out_tok, estimated=True)
