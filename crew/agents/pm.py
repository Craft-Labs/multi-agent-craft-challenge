"""Level 1 - Product Manager nodes. The PM talks to the user and to the Tech Lead. Nobody else."""
import json

from ..domain import TOPICS
from ..runtime import RunContext
from .human_pm import make_criteria
from .prompts import SYSTEM
from .views import pm_delivery_view

LEVEL = 1


def _story_criteria(out: dict, existing: list, deferred: list) -> list:
    """Validate a model-written story. Ids, topics and testability are normalised in code, not trusted:
    a topic the domain has no checks for is untestable, otherwise it would be 'verified' vacuously."""
    rows = out.get("criteria") if isinstance(out, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"PM returned a malformed story: {str(out)[:200]}")
    criteria = make_criteria(rows, existing, deferred)
    if not criteria:
        raise ValueError("PM returned a story without acceptance criteria")
    return criteria


def make_pm_intake(ctx: RunContext):
    def pm_intake(state):
        e1 = ctx.msg(LEVEL, "user", "pm", "raw feature request", request=state["request"])
        out, e2 = ctx.call("pm", "pm_intake", LEVEL, SYSTEM["pm"],
                           json.dumps({"role": "pm_intake", "request": state["request"], "allowed_topics": TOPICS}),
                           "refine request into a story")
        story = {"version": 1, "title": str(out.get("title") or "Story"), "summary": str(out.get("summary") or state["request"]),
                 "criteria": _story_criteria(out, [], []), "deferred": []}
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
        # The PM may be stricter than QA, never looser: unverified criteria can't be accepted.
        accepted = bool(out.get("accepted")) and not delivery["unverified"]
        missing = delivery["unverified"] or [str(m) for m in (out.get("missing") or [])]
        reason = str(out.get("reason") or ("All acceptance criteria verified by QA." if accepted else f"Unverified criteria: {missing}"))
        if accepted:
            e2 = ctx.msg(LEVEL, "pm", "user", f"ACCEPTED story v{state['story']['version']}: {reason}")
            return {"status": "accepted", "final_note": reason, "escalation": None, "audit": [e1, e2]}
        esc = {"id": f"esc-pm-{e1['seq']}", "kind": "acceptance_rejected", "from": "pm", "to": "pm",
               "story_version": state["story"]["version"], "reason": reason,
               "failing_criteria": missing, "evidence": []}
        e2 = ctx.event(LEVEL, "pm", "escalation", f"acceptance rejected: {reason}", escalation=esc)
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
        new_story = out.get("story")
        if not isinstance(new_story, dict):
            raise ValueError(f"PM returned a rewrite without a story: {str(out)[:200]}")
        deferred = out.get("deferred")
        if not (isinstance(deferred, list) and all(isinstance(d, dict) for d in deferred)):
            deferred = story.get("deferred", [])
        new = {"version": story["version"] + 1, "title": str(new_story.get("title") or story["title"]),
               "summary": str(new_story.get("summary") or story["summary"]),
               "criteria": _story_criteria(new_story, story["criteria"], deferred), "deferred": deferred}
        e2 = ctx.event(LEVEL, "pm", "action", f"story v{story['version']} -> v{new['version']}: {out.get('note') or 'story revised'}")
        e3 = ctx.msg(LEVEL, "pm", "tech_lead", f"work order: revised story v{new['version']}",
                     criteria=[c["id"] for c in new["criteria"]])
        return {"story": new, "pm_rewrites": used + 1, "escalation": None, "outcome": None, "audit": [e1, e2, e3]}
    return pm_handle_escalation
