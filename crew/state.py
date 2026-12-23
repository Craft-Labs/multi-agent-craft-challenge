"""Shared, typed state for every graph (strategic, execution, flat baseline).

Two reducers matter more than anything else here:

* ``merge_dict``   - parallel workers each write *their own* task/artifact key.
* ``merge_by_seq`` - list channels (audit, qa_log, ...) are de-duplicated by a
  run-wide ``seq`` number. Without this, a subgraph that shares keys with its
  parent would append its whole list a second time when it returns
  (``operator.add`` duplicates entries). Unique seq numbers make merges
  idempotent *and* keep the log ordered even when workers run in parallel.
"""
from typing import Annotated, Optional, TypedDict


def merge_dict(left: Optional[dict], right: Optional[dict]) -> dict:
    return {**(left or {}), **(right or {})}


def merge_by_seq(left: Optional[list], right: Optional[list]) -> list:
    merged = {e["seq"]: e for e in (left or [])}
    merged.update({e["seq"]: e for e in (right or [])})
    return [merged[k] for k in sorted(merged)]


class CrewState(TypedDict, total=False):
    request: str
    story: dict                                     # version, title, summary, criteria, deferred
    contract: dict                                  # API/schema contract owned by the Tech Lead
    tasks: Annotated[dict, merge_dict]              # task_id -> task (see make_task)
    artifacts: Annotated[dict, merge_dict]          # task_id -> {path: content}
    qa_log: Annotated[list, merge_by_seq]
    audit: Annotated[list, merge_by_seq]            # ordered record of every action/message
    transcript: Annotated[list, merge_by_seq]       # only used by the flat baseline
    escalation: Optional[dict]                      # pending upward escalation
    escalations: Annotated[list, merge_by_seq]      # history
    outcome: Optional[str]                          # execution level: delivered | escalated
    pm_rewrites: int
    status: str                                     # running | accepted | failed
    final_note: str


# Task statuses: pending -> submitted -> passed | needs_rework -> submitted ... | exhausted
def make_task(story_version: int, key: str, role: str, title: str, spec: str, criteria: list) -> dict:
    return {
        "id": f"v{story_version}-{key}", "key": key, "role": role, "title": title,
        "spec": spec, "criteria": criteria, "story_version": story_version,
        "status": "pending", "attempt": 0, "retry_count": 0, "feedback": [],
    }


def active_tasks(state: dict) -> list:
    """Tasks belonging to the current story version, in plan order."""
    v = state.get("story", {}).get("version")
    return [t for t in state.get("tasks", {}).values() if t.get("story_version") == v]


def ac_ids(task: dict) -> list:
    return [c["id"] for c in task.get("criteria", [])]
