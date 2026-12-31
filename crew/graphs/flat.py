"""Flat-supervisor baselines: ONE coordinator does the PM's and the Tech Lead's jobs.

Two variants, because "flat" is not one thing:

* flat-shared (``shared_context=True``)  - the common langgraph-supervisor shape: the supervisor makes an
  LLM routing decision after every step, and every agent receives the *whole* conversation transcript.
* flat-lean   (``shared_context=False``) - a tuned flat design: deterministic routing for obvious steps,
  each worker sees only its own task. This is the strongest honest competitor on cost.

Both use the same workers, QA, contract and loop guards as the hierarchy.
What is structurally *missing* is a second authority: the supervisor writes the story, plans it,
grades its own work, and has nobody above it to escalate to - when stuck it rewrites its own goals.
"""
import json

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from ..agents.lead import build_escalation, contract_from_plan, make_review, tasks_from_plan
from ..agents.pm import _story_criteria
from ..agents.prompts import SYSTEM
from ..agents.qa import make_qa
from ..agents.views import verified_criteria
from ..agents.workers import make_worker
from ..domain import TOPICS
from ..runtime import RunContext
from ..state import CrewState, active_tasks, ac_ids

LEVEL = 1
ROLES = ("db", "be", "fe")


def build_flat_graph(ctx: RunContext, shared_context: bool):
    def extras(state):
        return {"transcript": state.get("transcript", [])} if shared_context else {}

    def apply_plan(state, story, plan, events, e_llm, extra):
        tasks, unclear, reason = tasks_from_plan(story, plan)
        tr = [{"seq": e_llm["seq"], "from": "supervisor", "to": "supervisor",
               "content": f"story v{story['version']} + plan: " + json.dumps(plan)}]
        base = {**extra, "story": story, "transcript": tr}
        if not tasks:
            esc = {"id": f"esc-{e_llm['seq']}", "kind": "cannot_decompose", "from": "supervisor", "to": "supervisor",
                   "story_version": story["version"], "reason": reason, "unclear_criteria": unclear,
                   "failing_criteria": unclear, "evidence": []}
            e2 = ctx.event(LEVEL, "supervisor", "action", f"cannot decompose story v{story['version']}: {reason}",
                           escalation=esc)
            return {**base, "escalation": esc, "escalations": [{"seq": e2["seq"], **esc}], "outcome": "escalated",
                    "audit": events + [e2]}
        for t in tasks:
            events.append(ctx.msg(LEVEL, "supervisor", t["role"], f"assign {t['id']}: {t['title']}", criteria=ac_ids(t)))
        return {**base, "contract": contract_from_plan(story, plan), "tasks": {t["id"]: t for t in tasks},
                "escalation": None, "outcome": None, "audit": events}

    def sup_plan(state):
        e0 = ctx.msg(LEVEL, "user", "supervisor", "raw feature request", request=state["request"])
        out, e1 = ctx.call("supervisor", "sup_plan", LEVEL, SYSTEM["supervisor"],
                           json.dumps({"role": "sup_plan", "request": state["request"], "allowed_topics": TOPICS}),
                           "refine request + decompose")
        story = {"version": 1, "title": str(out["story"].get("title") or "Story"), "summary": str(out["story"].get("summary") or state["request"]),
                 "criteria": _story_criteria(out["story"], [], []), "deferred": []}
        return apply_plan(state, story, out["plan"], [e0, e1], e1,
                          {"pm_rewrites": 0, "status": "running"})

    def sup_rewrite(state):
        esc, used, cap = state["escalation"], state.get("pm_rewrites", 0), ctx.cfg.max_pm_rewrites
        if used >= cap:
            e1 = ctx.event(LEVEL, "supervisor", "guard", f"loop guard: rewrite budget exhausted ({used}/{cap})")
            e2 = ctx.msg(LEVEL, "supervisor", "user", f"FAILED: {esc['reason']}")
            return {"status": "failed", "final_note": esc["reason"], "audit": [e1, e2]}
        story = state["story"]
        payload = {"role": "sup_rewrite", "allowed_topics": TOPICS, "escalation": esc,
                   "next_version": story["version"] + 1, "story": story, **extras(state)}
        out, e1 = ctx.call("supervisor", "sup_rewrite", LEVEL, SYSTEM["supervisor"], json.dumps(payload),
                           f"self-rewrite story after '{esc['kind']}'")
        new = {"version": story["version"] + 1, "title": story["title"], "summary": story["summary"],
               "criteria": _story_criteria(out["story"], story["criteria"], out["deferred"]), "deferred": out["deferred"]}
        e2 = ctx.event(LEVEL, "supervisor", "action", f"story v{story['version']} -> v{new['version']}: {out['note']}")
        return apply_plan(state, new, out["plan"], [e1, e2], e1, {"pm_rewrites": used + 1})

    def sup_after_workers(state):
        if not shared_context:
            return {}
        tasks = active_tasks(state)
        facts = {"submitted": [t["id"] for t in tasks if t["status"] == "submitted"]}
        _, e = ctx.call("supervisor", "sup_decide", LEVEL, SYSTEM["supervisor"],
                        json.dumps({"role": "sup_decide", "phase": "after_workers", "facts": facts, **extras(state)}),
                        "route after workers")
        return {"audit": [e]}

    review = make_review(ctx, "supervisor", "sup_review", SYSTEM["supervisor"], LEVEL, extras_fn=extras)

    def sup_after_qa(state):
        events = []
        if shared_context:
            tasks = active_tasks(state)
            facts = {"failed": [t["id"] for t in tasks if t["status"] == "failed"],
                     "exhausted": [t["id"] for t in tasks if t["status"] == "exhausted"]}
            _, e = ctx.call("supervisor", "sup_decide", LEVEL, SYSTEM["supervisor"],
                            json.dumps({"role": "sup_decide", "phase": "after_qa", "facts": facts, **extras(state)}),
                            "route after QA")
            events.append(e)
        upd = review(state)
        upd["audit"] = events + upd["audit"]
        return upd

    def sup_escalate_self(state):
        esc = build_escalation(state, ctx)
        esc["from"] = esc["to"] = "supervisor"
        e = ctx.event(LEVEL, "supervisor", "action", f"stuck: {esc['reason']}", escalation=esc)
        return {"escalation": esc, "escalations": [{"seq": e["seq"], **esc}], "outcome": "escalated", "audit": [e]}

    def sup_finish(state):
        verified = verified_criteria(state)
        ok = len(verified) == len(state["story"]["criteria"])
        e = ctx.msg(LEVEL, "supervisor", "user",
                    ("DONE (self-approved): " if ok else "FAILED: ") + f"{len(verified)}/{len(state['story']['criteria'])} criteria verified")
        return {"status": "accepted" if ok else "failed", "final_note": "self-approved by supervisor", "audit": [e]}

    def fan_out(state, statuses):
        return [Send(f"{t['role']}_worker",
                     {"task": t, "contract": state["contract"], "previous_files": state["artifacts"].get(t["id"], {}),
                      "extras": extras(state)})
                for t in active_tasks(state) if t["status"] in statuses]

    def after_plan(state):
        if state.get("outcome") == "escalated":
            return "sup_rewrite"
        return fan_out(state, ("pending",))

    def after_rewrite(state):
        if state.get("status") == "failed":
            return END
        return after_plan(state)

    def after_review(state):
        tasks = active_tasks(state)
        if any(t["status"] == "exhausted" for t in tasks):
            return "sup_escalate_self"
        if any(t["status"] == "needs_rework" for t in tasks):
            return fan_out(state, ("needs_rework",))
        if any(t["status"] == "submitted" for t in tasks):
            return "qa"
        return "sup_finish"

    g = StateGraph(CrewState)
    g.add_node("sup_plan", sup_plan)
    g.add_node("sup_rewrite", sup_rewrite)
    for role in ROLES:
        g.add_node(f"{role}_worker", make_worker(ctx, role, LEVEL))
        g.add_edge(f"{role}_worker", "sup_after_workers")
    g.add_node("sup_after_workers", sup_after_workers)
    g.add_node("qa", make_qa(ctx, LEVEL, extras_fn=extras))
    g.add_node("sup_after_qa", sup_after_qa)
    g.add_node("sup_escalate_self", sup_escalate_self)
    g.add_node("sup_finish", sup_finish)

    workers = [f"{r}_worker" for r in ROLES]
    g.add_edge(START, "sup_plan")
    g.add_conditional_edges("sup_plan", after_plan, ["sup_rewrite", *workers])
    g.add_edge("sup_after_workers", "qa")
    g.add_edge("qa", "sup_after_qa")
    g.add_conditional_edges("sup_after_qa", after_review, ["sup_escalate_self", "qa", "sup_finish", *workers])
    g.add_edge("sup_escalate_self", "sup_rewrite")
    g.add_conditional_edges("sup_rewrite", after_rewrite, [END, "sup_rewrite", *workers])
    g.add_edge("sup_finish", END)
    return g.compile()
