"""Level 1 with a human in the PM's chair.

The PM's three LLM nodes become two human nodes. Everything below the PM (Tech Lead, workers, QA) is
the unchanged Level-2 graph - which is the practical payoff of keeping the levels separable.

Human input uses LangGraph's ``interrupt``: the graph pauses *inside* ``human_review``, the checkpointer
keeps the state, and ``Command(resume=decision)`` continues it. Gotcha worth knowing: on resume the node
re-runs from its first line, so everything before ``interrupt()`` must be free of side effects. That is
why the audit events are emitted only after the decision arrives.

The PM still talks only to the Tech Lead (and the stakeholder): the same boundary table applies to a
human as to an LLM.
"""
from langgraph.types import interrupt

from ..domain import TOPIC_LAYERS, TOPIC_TEXT, UNTESTABLE
from ..runtime import RunContext
from .views import pm_delivery_view

LEVEL = 1


def make_criteria(rows: list, existing: list, deferred: list) -> list:
    """Turn the PM's form rows into criteria. Rows that carry a known id keep it; new rows get fresh ids.

    A criterion is testable only if its topic maps to layers the Tech Lead knows how to build and verify;
    free-text ("custom") criteria are therefore not testable, which is how a human PM can trigger the
    Tech Lead's 'cannot decompose' escalation.
    """
    known = {c["id"] for c in existing}
    n = max((int(c["id"][2:]) for c in existing + deferred), default=0) + 1
    out = []
    for row in rows:
        topic = row.get("topic") or "custom"
        text = (row.get("text") or TOPIC_TEXT.get(topic, "")).strip()
        if not text:
            continue
        cid = row.get("id") if row.get("id") in known else None
        if cid is None:
            cid, n = f"AC{n}", n + 1
        out.append({"id": cid, "topic": topic, "text": text[:300],
                    "testable": topic in TOPIC_LAYERS and topic not in UNTESTABLE})
    return out


def make_human_intake(ctx: RunContext):
    def human_intake(state):
        story = state["story"]
        e1 = ctx.msg(LEVEL, "user", "pm", "raw feature request", request=state["request"], human=True)
        e2 = ctx.msg(LEVEL, "pm", "tech_lead",
                     f"work order: story v{story['version']}, {len(story['criteria'])} acceptance criteria",
                     criteria=[c["id"] for c in story["criteria"]], human=True)
        return {"status": "running", "pm_rewrites": 0, "escalation": None, "outcome": None, "audit": [e1, e2]}
    return human_intake


def make_human_review(ctx: RunContext):
    """The PM's single decision point: accept a delivery, or react to an escalation / reject a delivery."""
    def human_review(state):
        story, esc = state["story"], state.get("escalation")
        delivered = state.get("outcome") == "delivered"
        used, cap = state.get("pm_rewrites", 0), ctx.cfg.max_pm_rewrites
        ask = {"kind": "acceptance" if delivered else "escalation", "story_version": story["version"],
               "criteria": story["criteria"], "deferred": story.get("deferred", []),
               "rewrites_used": used, "rewrites_cap": cap, "escalation": esc,
               "delivery": pm_delivery_view(state) if delivered else None}

        decision = interrupt(ask)          # <- the graph pauses here until the human answers
        action, note = decision.get("action"), (decision.get("note") or "").strip()

        if action == "accept" and delivered:
            e = ctx.msg(LEVEL, "pm", "user", f"ACCEPTED story v{story['version']}" + (f": {note}" if note else ""),
                        human=True)
            return {"status": "accepted", "final_note": note or "accepted by the PM", "escalation": None, "audit": [e]}

        if action == "revise":
            if used >= cap:
                e1 = ctx.event(LEVEL, "pm", "guard", f"loop guard: PM rewrite budget exhausted ({used}/{cap})")
                e2 = ctx.msg(LEVEL, "pm", "user", "FAILED: rewrite budget exhausted; escalating to the stakeholder",
                             human=True)
                return {"status": "failed", "final_note": "PM rewrite budget exhausted", "audit": [e1, e2]}
            criteria = make_criteria(decision.get("criteria", []), story["criteria"], story.get("deferred", []))
            if criteria:
                kept = {c["id"] for c in criteria}
                why = note or (esc["reason"] if esc else "changed by the PM")
                dropped = [{**c, "reason": f"Deferred by PM: {why[:120]}"} for c in story["criteria"] if c["id"] not in kept]
                new = {"version": story["version"] + 1, "title": story["title"], "summary": story["summary"],
                       "criteria": criteria, "deferred": story.get("deferred", []) + dropped}
                events, escalations = [], []
                if delivered:
                    rej = {"id": f"esc-pm-{ctx.now():.3f}", "kind": "acceptance_rejected", "from": "pm", "to": "pm",
                           "story_version": story["version"], "reason": note or "PM requested changes",
                           "failing_criteria": [], "evidence": []}
                    e0 = ctx.event(LEVEL, "pm", "escalation", f"PM rejected the delivery: {rej['reason']}",
                                   escalation=rej, human=True)
                    events.append(e0)
                    escalations.append({"seq": e0["seq"], **rej})
                changes = f"{len(dropped)} criteria deferred" if dropped else "criteria revised"
                events.append(ctx.event(LEVEL, "pm", "action",
                                        f"story v{story['version']} -> v{new['version']}: {changes}"
                                        + (f" ({note})" if note else ""), human=True))
                events.append(ctx.msg(LEVEL, "pm", "tech_lead", f"work order: revised story v{new['version']}",
                                      criteria=[c["id"] for c in criteria], human=True))
                return {"story": new, "pm_rewrites": used + 1, "escalation": None, "outcome": None,
                        "escalations": escalations, "audit": events}

        e = ctx.msg(LEVEL, "pm", "user", "FAILED: PM gave up on this story" + (f" ({note})" if note else ""), human=True)
        return {"status": "failed", "final_note": note or "abandoned by the PM", "audit": [e]}
    return human_review
