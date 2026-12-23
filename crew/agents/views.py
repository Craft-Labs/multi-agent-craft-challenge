"""Pure helpers that derive what each level is allowed to *see* from the shared state."""
from ..state import active_tasks, ac_ids


def verified_criteria(state: dict) -> list:
    """A criterion is verified only if every task that carries it has passed QA."""
    tasks = active_tasks(state)
    out = []
    for c in state["story"]["criteria"]:
        carriers = [t for t in tasks if c["id"] in ac_ids(t)]
        if carriers and all(t["status"] == "passed" for t in carriers):
            out.append(c["id"])
    return out


def pm_delivery_view(state: dict) -> dict:
    """What the PM sees about delivery: outcomes, never code, tasks or schemas."""
    verified = verified_criteria(state)
    tasks = active_tasks(state)
    return {
        "verified": verified,
        "unverified": [c["id"] for c in state["story"]["criteria"] if c["id"] not in verified],
        "retries_used": sum(t["retry_count"] for t in tasks),
    }


def story_for_lead(story: dict) -> dict:
    return {"version": story["version"], "criteria": story["criteria"]}


def task_for_worker(task: dict) -> dict:
    keep = ("id", "title", "spec", "criteria", "feedback", "attempt")
    return {k: task[k] for k in keep}
