"""Execution-level workers. One factory, three roles (db / be / fe).

A worker's prompt contains only: its own task, the contract, its own previous files (on a
retry) and QA feedback. It cannot see other workers' code or the story's history - unless the
flat baseline deliberately injects a shared transcript through ``extras``.
"""
import json

from ..runtime import RunContext
from .prompts import SYSTEM
from .views import task_for_worker


def make_worker(ctx: RunContext, role: str, level: int):
    boss = "tech_lead" if ctx.topology == "hierarchy" else "supervisor"

    def worker(payload: dict):
        task = payload["task"]
        n = task["attempt"] + 1
        user = {"role": f"worker_{role}", "task": task_for_worker(task), "contract": payload["contract"],
                "previous_files": payload.get("previous_files", {}), **payload.get("extras", {})}
        out, e1 = ctx.call(role, f"worker_{role}", level, SYSTEM[role], json.dumps(user),
                           f"{task['id']} attempt {n}" + (" (rework)" if task["feedback"] else ""))
        files = out["files"]
        e2 = ctx.msg(level, role, boss, f"submitted {task['id']} attempt {n}: {', '.join(files)}",
                     notes=out.get("notes", ""))
        upd = {"tasks": {task["id"]: {**task, "status": "submitted", "attempt": n, "feedback": []}},
               "artifacts": {task["id"]: files}, "audit": [e1, e2]}
        if ctx.topology == "flat":
            upd["transcript"] = [{"seq": e2["seq"], "from": role, "to": boss,
                                  "content": f"{task['id']} attempt {n} files: " + json.dumps(files)}]
        return upd
    return worker
