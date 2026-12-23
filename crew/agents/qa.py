"""QA agent: runs executable checks (tools), then uses the LLM only to turn raw failures into feedback."""
import json

from ..domain.checks import run_checks
from ..domain import templates as T
from ..runtime import RunContext
from ..state import active_tasks
from .prompts import SYSTEM

ORDER = {"db": 0, "be": 1, "fe": 2}


def make_qa(ctx: RunContext, level: int, extras_fn=None):
    boss = "tech_lead" if ctx.topology == "hierarchy" else "supervisor"

    def qa(state):
        tasks = sorted((t for t in active_tasks(state) if t["status"] == "submitted"), key=lambda t: ORDER[t["role"]])
        db_task = next((t for t in active_tasks(state) if t["role"] == "db"), None)
        db_files = state["artifacts"].get(db_task["id"], {}) if db_task else {}
        events, task_updates, log = [], {}, []
        for t in tasks:
            files = state["artifacts"].get(t["id"], {})
            checks = run_checks(t["role"], t["criteria"], files, db_files)
            if checks is None:
                events.append(ctx.event(level, "qa", "action", f"{t['id']} blocked: schema it depends on does not execute"))
                continue
            failed = [c for c in checks if not c["passed"]]
            feedback = []
            if failed:
                payload = {"role": "qa_triage", "task_id": t["id"], "checks": checks, "files": files,
                           **(extras_fn(state) if extras_fn else {})}
                out, e1 = ctx.call("qa", "qa_triage", level, SYSTEM["qa"], json.dumps(payload), f"triage {t['id']}")
                events.append(e1)
                feedback = out["feedback"]
            verdict = "PASS" if not failed else f"FAIL ({', '.join(c['id'] for c in failed)})"
            e2 = ctx.msg(level, "qa", boss, f"{t['id']} attempt {t['attempt']}: {verdict}",
                         passed=not failed, checks=len(checks))
            events.append(e2)
            log.append({"seq": e2["seq"], "task_id": t["id"], "role": t["role"], "attempt": t["attempt"],
                        "passed": not failed, "checks": checks, "feedback": feedback})
            task_updates[t["id"]] = {**t, "status": "failed" if failed else "passed", "feedback": feedback,
                                     "last_failed": [c["id"] for c in failed]}
        upd = {"tasks": task_updates, "qa_log": log, "audit": events}
        if ctx.topology == "flat" and log:
            upd["transcript"] = [{"seq": q["seq"], "from": "qa", "to": "supervisor",
                                  "content": f"{q['task_id']} {'PASS' if q['passed'] else 'FAIL'}: "
                                             + "; ".join(q["feedback"])} for q in log]
        return upd
    return qa
