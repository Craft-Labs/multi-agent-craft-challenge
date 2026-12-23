"""Level 1 - Product Manager nodes. The PM talks to the user and to the Tech Lead. Nobody else."""
import json

from ..domain import TOPICS
from ..runtime import RunContext
from .prompts import SYSTEM
from .views import pm_delivery_view

LEVEL = 1


def _check_story(out: dict) -> dict:
    crit = out.get("criteria")
    if not crit or not all({"id", "topic", "text", "testable"} <= set(c) for c in crit):
        raise ValueError(f"PM returned a malformed story: {out}")
    return out


def make_pm_intake(ctx: RunContext):
    def pm_intake(state):
        e1 = ctx.msg(LEVEL, "user", "pm", "raw feature request", request=state["request"])
        out, e2 = ctx.call("pm", "pm_intake", LEVEL, SYSTEM["pm"],
                           json.dumps({"role": "pm_intake", "request": state["request"], "allowed_topics": TOPICS}),
                           "refine request into a story")
        _check_story(out)
        story = {"version": 1, "title": out["title"], "summary": out["summary"],
                 "criteria": out["criteria"], "deferred": []}
        e3 = ctx.msg(LEVEL, "pm", "tech_lead", f"work order: story v1, {len(story['criteria'])} acceptance criteria",
                     criteria=[c["id"] for c in story["criteria"]])
        return {"story": story, "pm_rewrites": 0, "status": "running", "escalation": None,
                "outcome": None, "audit": [e1, e2, e3]}
    return pm_intake


def make_pm_acceptance(ctx: RunContext):
    def pm_acceptance(state):
        delivery = pm_delivery_view(state)
        out, e1 = ctx.call("pm", "pm_accept", LEVEL, SYSTEM["pm"],
                           json.dumps({"role": "pm_accept", "story": {"version": state["story"]["version"],
                                                                     "criteria": state["story"]["criteria"]},
                                       "delivery": delivery}), "acceptance review")
        if out["accepted"]:
            e2 = ctx.msg(LEVEL, "pm", "user", f"ACCEPTED story v{state['story']['version']}: {out['reason']}")
            return {"status": "accepted", "final_note": out["reason"], "escalation": None, "audit": [e1, e2]}
        esc = {"id": f"esc-pm-{e1['seq']}", "kind": "acceptance_rejected", "from": "pm", "to": "pm",
               "story_version": state["story"]["version"], "reason": out["reason"],
               "failing_criteria": out["missing"], "evidence": []}
        e2 = ctx.event(LEVEL, "pm", "escalation", f"acceptance rejected: {out['reason']}", escalation=esc)
        return {"escalation": esc, "escalations": [{"seq": e2["seq"], **esc}], "audit": [e1, e2]}
    return pm_acceptance


def make_pm_handle_escalation(ctx: RunContext):
    """The PM's reaction to an upward escalation. Bounded by max_pm_rewrites."""
    def pm_handle_escalation(state):
        esc, used, cap = state["escalation"], state.get("pm_rewrites", 0), ctx.cfg.max_pm_rewrites
        if used >= cap:
            e1 = ctx.event(LEVEL, "pm", "guard", f"loop guard: PM rewrite budget exhausted ({used}/{cap})")
            e2 = ctx.msg(LEVEL, "pm", "user", f"FAILED: cannot deliver after {used} rewrites; escalating to stakeholder. "
                                              f"Last blocker: {esc['reason']}")
            return {"status": "failed", "final_note": f"PM rewrite budget exhausted. Last blocker: {esc['reason']}",
                    "audit": [e1, e2]}
        story = state["story"]
        out, e1 = ctx.call("pm", "pm_rewrite", LEVEL, SYSTEM["pm"],
                           json.dumps({"role": "pm_rewrite", "allowed_topics": TOPICS, "escalation": esc,
                                       "story": {"version": story["version"], "title": story["title"],
                                                 "summary": story["summary"], "criteria": story["criteria"],
                                                 "deferred": story.get("deferred", [])}}),
                           f"rewrite story after '{esc['kind']}'")
        _check_story(out["story"])
        new = {"version": story["version"] + 1, "title": out["story"]["title"], "summary": out["story"]["summary"],
               "criteria": out["story"]["criteria"], "deferred": out.get("deferred", story.get("deferred", []))}
        e2 = ctx.event(LEVEL, "pm", "action", f"story v{story['version']} -> v{new['version']}: {out['note']}")
        e3 = ctx.msg(LEVEL, "pm", "tech_lead", f"work order: revised story v{new['version']}",
                     criteria=[c["id"] for c in new["criteria"]])
        return {"story": new, "pm_rewrites": used + 1, "escalation": None, "outcome": None, "audit": [e1, e2, e3]}
    return pm_handle_escalation
