"""Level 2 - Tech Lead nodes: decompose, review QA, escalate, deliver.

Loop guards are enforced HERE, in code. The LLM may recommend 'reassign', but if the task's
retry_count has reached max_retries the Tech Lead escalates anyway.
"""
import json

from ..runtime import RunContext
from ..state import active_tasks, ac_ids, make_task
from .prompts import SYSTEM
from .views import story_for_lead

LEVEL = 2


def uncovered(criteria: list, tasks: list) -> list:
    covered = {i for t in tasks for i in ac_ids(t)}
    return [c["id"] for c in criteria if c["id"] not in covered]


def tasks_from_plan(story: dict, plan: dict):
    """Turn a planner's JSON into Task dicts. Returns (tasks, unclear_criteria, reason)."""
    tasks, unclear = [], list(plan.get("unclear_criteria", []))
    if plan.get("can_decompose"):
        tasks = [make_task(story["version"], t["key"], t["role"], t["title"], t["spec"],
                           [{"id": c["id"], "topic": c["topic"], "text": c["text"]} for c in t["criteria"]])
                 for t in plan["tasks"]]
        unclear = uncovered(story["criteria"], tasks)
    reason = plan.get("reason") or (f"No task covers criteria {unclear}." if unclear else "")
    return (tasks if not unclear and plan.get("can_decompose") else []), unclear, reason


def build_escalation(state: dict, ctx: RunContext) -> dict:
    """Structured reason for an upward escalation after retries are exhausted."""
    stuck = [t for t in active_tasks(state) if t["status"] == "exhausted"]
    evidence, failing = [], []
    for t in stuck:
        last = next((q for q in reversed(state["qa_log"]) if q["task_id"] == t["id"]), None)
        bad = [c for c in (last["checks"] if last else []) if not c["passed"]]
        evidence.append({"task_id": t["id"], "attempts": t["attempt"],
                         "failed_checks": [{"id": c["id"], "ac": c["ac"], "detail": c["detail"]} for c in bad]})
        failing += [c["ac"] for c in bad if c["ac"] != "*"] or ac_ids(t)
    reason = "; ".join(f"{e['task_id']} failed after {e['attempts']} attempts "
                       f"({', '.join(c['id'] for c in e['failed_checks']) or 'blocked'})" for e in evidence)
    return {"id": f"esc-{ctx.now():.3f}", "kind": "retries_exhausted", "from": "tech_lead", "to": "pm",
            "story_version": state["story"]["version"], "reason": reason,
            "failing_criteria": sorted(set(failing)), "evidence": evidence}


def make_lead_plan(ctx: RunContext):
    def lead_plan(state):
        story = state["story"]
        out, e1 = ctx.call("tech_lead", "lead_plan", LEVEL, SYSTEM["lead"],
                           json.dumps({"role": "lead_plan", "story": story_for_lead(story)}), "decompose story")
        events = [e1]
        tasks, unclear, reason = tasks_from_plan(story, out)
        if not tasks:
            esc = {"id": f"esc-{e1['seq']}", "kind": "cannot_decompose", "from": "tech_lead", "to": "pm",
                   "story_version": story["version"], "reason": reason, "unclear_criteria": unclear,
                   "failing_criteria": unclear, "evidence": []}
            e2 = ctx.msg(LEVEL, "tech_lead", "pm", f"ESCALATE cannot_decompose: {reason}", escalation=esc)
            return {"escalation": esc, "escalations": [{"seq": e2["seq"], **esc}], "outcome": "escalated",
                    "audit": events + [e2]}
        for t in tasks:
            events.append(ctx.msg(LEVEL, "tech_lead", t["role"], f"assign {t['id']}: {t['title']}",
                                  criteria=ac_ids(t)))
        return {"contract": out["contract"], "tasks": {t["id"]: t for t in tasks}, "outcome": None,
                "escalation": None, "audit": events}
    return lead_plan


def make_review(ctx: RunContext, actor: str, role: str, system: str, level: int, extras_fn=None):
    """Review QA findings and re-assign or exhaust tasks. Shared by the Tech Lead and the flat Supervisor."""
    def review(state):
        cap = ctx.cfg.max_retries
        tasks = active_tasks(state)
        failed = [t for t in tasks if t["status"] == "failed"]
        events, updates = [], {}

        # Deadlock guard: tasks still 'submitted' although QA ran and nothing is being reworked.
        if not failed and not any(t["status"] == "needs_rework" for t in tasks):
            for t in tasks:
                if t["status"] == "submitted":
                    updates[t["id"]] = {**t, "status": "exhausted",
                                        "feedback": ["blocked: a dependency never became testable"]}
                    events.append(ctx.event(level, actor, "guard",
                                            f"loop guard: {t['id']} blocked with nothing left to unblock it"))
            return {"tasks": updates, "audit": events}

        results = [{"task_id": t["id"], "role": t["role"], "retry_count": t["retry_count"], "max_retries": cap,
                    "failed_checks": t.get("last_failed", []), "feedback": t["feedback"]} for t in failed]
        decisions = {}
        if any(r["retry_count"] < cap for r in results):
            payload = {"role": role, "results": results, **(extras_fn(state) if extras_fn else {})}
            out, e1 = ctx.call(actor, role, level, system, json.dumps(payload), "review QA findings")
            events.append(e1)
            decisions = {d["task_id"]: d for d in out["decisions"]}
        for t in failed:
            d = decisions.get(t["id"], {})
            if t["retry_count"] >= cap or d.get("action") == "escalate":
                why = (f"loop guard: {t['id']} exhausted {t['retry_count']}/{cap} retries"
                       if t["retry_count"] >= cap else f"{t['id']} judged unfixable by {actor}")
                events.append(ctx.event(level, actor, "guard", why))
                updates[t["id"]] = {**t, "status": "exhausted"}
            else:
                instr = d.get("instructions") or " | ".join(t["feedback"])
                updates[t["id"]] = {**t, "status": "needs_rework", "retry_count": t["retry_count"] + 1,
                                    "feedback": [instr]}
                events.append(ctx.msg(level, actor, t["role"],
                                      f"re-assign {t['id']} (retry {t['retry_count'] + 1}/{cap}) with QA feedback"))
        return {"tasks": updates, "audit": events}
    return review


def make_lead_review(ctx: RunContext):
    return make_review(ctx, "tech_lead", "lead_review", SYSTEM["lead"], LEVEL)


def make_lead_escalate(ctx: RunContext):
    def lead_escalate(state):
        esc = build_escalation(state, ctx)
        e = ctx.msg(LEVEL, "tech_lead", "pm", f"ESCALATE retries_exhausted: {esc['reason']}", escalation=esc)
        return {"escalation": esc, "escalations": [{"seq": e["seq"], **esc}], "outcome": "escalated", "audit": [e]}
    return lead_escalate


def make_lead_deliver(ctx: RunContext):
    def lead_deliver(state):
        n = len(active_tasks(state))
        e = ctx.msg(LEVEL, "tech_lead", "pm", f"DELIVERED story v{state['story']['version']}: {n}/{n} tasks passed QA")
        return {"outcome": "delivered", "audit": [e]}
    return lead_deliver
