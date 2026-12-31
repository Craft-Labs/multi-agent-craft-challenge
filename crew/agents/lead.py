"""Level 2 - Tech Lead nodes: decompose, review QA, escalate, deliver.

Loop guards are enforced HERE, in code. The LLM may recommend 'reassign', but if the task's
retry_count has reached max_retries the Tech Lead escalates anyway.
"""
import json

from ..domain import ROLE_KEYS, ROLE_TITLES, ROLES, TOPIC_LAYERS, platform_contract
from ..runtime import RunContext
from ..state import active_tasks, ac_ids, make_task
from .prompts import SYSTEM
from .views import story_for_lead

LEVEL = 2


ROLE_ALIASES = {"database": "db", "data": "db", "backend": "be", "back-end": "be", "api": "be", "server": "be",
                "frontend": "fe", "front-end": "fe", "ui": "fe", "client": "fe"}


def normalize_role(raw) -> str | None:
    """Models write roles as 'FE', 'Backend', ...; roles are a closed set, so accept case and common aliases."""
    r = str(raw or "").strip().lower()
    r = ROLE_ALIASES.get(r, r)
    return r if r in ROLES else None


def tasks_from_plan(story: dict, plan: dict):
    """Turn a planner's JSON into Task dicts. Returns (tasks, unclear_criteria, reason).

    What each layer must verify is a platform fact (TOPIC_LAYERS), not something a model gets to decide.
    A real model labelled every task 'FE'; trusting that would have let 'no duplicates' be "verified" by a
    frontend task that has no check for it. So:
    * a criterion the platform cannot verify (not testable, or a topic with no layer) is reported as unclear,
      whatever the plan says;
    * each layer's task carries exactly the criteria whose topic needs that layer, and the layer's task
      exists whenever it has obligations (the backend also needs a schema, so it implies a db task);
    * the model's decomposition contributes titles and spec text for the role it names, nothing else.
    """
    unclear = list(plan.get("unclear_criteria", []))
    if not plan.get("can_decompose"):
        return [], unclear, plan.get("reason") or "The Tech Lead could not decompose the story."
    unclear = [c["id"] for c in story["criteria"] if not c.get("testable") or c["topic"] not in TOPIC_LAYERS]
    if unclear:
        return [], unclear, f"Criteria {unclear} cannot be verified by the platform (not measurable, or no layer owns them)."

    notes: dict[str, dict] = {}
    for t in plan.get("tasks") or []:
        role = normalize_role(t.get("role")) if isinstance(t, dict) else None
        if role:
            n = notes.setdefault(role, {"title": None, "specs": []})
            n["title"] = n["title"] or (str(t["title"]) if t.get("title") else None)
            if t.get("spec"):
                n["specs"].append(str(t["spec"]))

    tasks = []
    for role in ROLES:
        mine = [c for c in story["criteria"] if role in TOPIC_LAYERS[c["topic"]]]
        needs_storage = role == "db" and any("be" in TOPIC_LAYERS[c["topic"]] for c in story["criteria"])
        if not (mine or needs_storage):
            continue
        title = (notes.get(role) or {}).get("title") or ROLE_TITLES[role]
        spec = f"Implement the {ROLE_TITLES[role].lower()} for: " + "; ".join(c["text"] for c in mine)
        extra = [s for s in (notes.get(role) or {}).get("specs", []) if s != spec]
        if extra:
            spec += "\nTech Lead notes: " + " ".join(extra)
        tasks.append(make_task(story["version"], ROLE_KEYS[role], role, title, spec,
                               [{"id": c["id"], "topic": c["topic"], "text": c["text"]} for c in mine]))
    return tasks, [], ""


def contract_from_plan(story: dict, plan: dict) -> dict:
    """The model's contract may add detail (or be a bare string), but the platform fields always win."""
    own = plan.get("contract")
    own = own if isinstance(own, dict) else ({"notes": str(own)} if own else {})
    return {**own, **platform_contract(story["version"], {c["topic"] for c in story["criteria"]})}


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
        return {"contract": contract_from_plan(story, out), "tasks": {t["id"]: t for t in tasks}, "outcome": None,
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
            decisions = {d["task_id"]: d for d in (out.get("decisions") or []) if isinstance(d, dict) and "task_id" in d}
        for t in failed:
            d = decisions.get(t["id"], {})
            if t["retry_count"] >= cap or d.get("action") == "escalate":
                why = (f"loop guard: {t['id']} exhausted {t['retry_count']}/{cap} retries"
                       if t["retry_count"] >= cap else f"{t['id']} judged unfixable by {actor}")
                events.append(ctx.event(level, actor, "guard", why))
                updates[t["id"]] = {**t, "status": "exhausted"}
            else:
                instr = d.get("instructions") or " | ".join(t["feedback"])
                # The model-written instructions may paraphrase the evidence away: always forward it verbatim.
                evidence = [f"QA evidence (verbatim): {e}" for e in t.get("evidence", [])]
                updates[t["id"]] = {**t, "status": "needs_rework", "retry_count": t["retry_count"] + 1,
                                    "feedback": [instr] + evidence}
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
