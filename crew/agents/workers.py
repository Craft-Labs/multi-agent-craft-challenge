"""Execution-level workers. One factory, three roles (db / be / fe).

A worker's prompt contains only: its own task, the contract, its own previous files (on a
retry) and QA feedback. It cannot see other workers' code or the story's history - unless the
flat baseline deliberately injects a shared transcript through ``extras``.
"""
import json
from pathlib import PurePosixPath

from ..domain.checks import ROLE_PATH
from ..runtime import RunContext
from .prompts import SYSTEM
from .views import task_for_worker


def clean_files(files, role: str) -> dict:
    """Validate a worker's output. Paths are model-chosen and later written to disk, so they must be
    plain relative paths (no absolute paths, drive letters or '..').

    Accepts the two shapes models commonly produce instead of {path: content}:
    {"path": "a.py", "content": "..."} and [{"path": "a.py", "content": "..."}].
    """
    def entry(e):
        path = next((e[k] for k in ("path", "filename", "file", "name") if isinstance(e.get(k), str)), None)
        content = next((e[k] for k in ("content", "code", "text") if k in e), None)
        return path, content

    if isinstance(files, list) and files and all(isinstance(e, dict) for e in files):
        files = dict(entry(e) for e in files)
    elif isinstance(files, dict) and any(k in files for k in ("content", "code")) and entry(files)[0]:
        path, content = entry(files)
        files = {path: content}
    if not isinstance(files, dict) or not files or None in files:
        raise ValueError(f"{role} worker returned no usable files")
    # {"a.py": {"content": "..."}}: models like to wrap each file's text in an object
    files = {p: (entry(c)[1] if isinstance(c, dict) and entry(c)[1] is not None else c) for p, c in files.items()}
    out = {}
    for path, content in files.items():
        p = PurePosixPath(str(path).replace("\\", "/"))
        if p.is_absolute() or ".." in p.parts or ":" in str(p):
            raise ValueError(f"{role} worker returned an unsafe file path: {path!r}")
        if not isinstance(content, str):
            raise ValueError(f"{role} worker returned non-text content for {path!r}")
        out[str(p)] = content
    return out


def make_worker(ctx: RunContext, role: str, level: int):
    boss = "tech_lead" if ctx.topology == "hierarchy" else "supervisor"

    def worker(payload: dict):
        task = payload["task"]
        n = task["attempt"] + 1
        user = {"role": f"worker_{role}", "task": task_for_worker(task), "contract": payload["contract"],
                "previous_files": payload.get("previous_files", {}), **payload.get("extras", {})}
        out, e1 = ctx.call(role, f"worker_{role}", level, SYSTEM[role], json.dumps(user),
                           f"{task['id']} attempt {n}" + (" (rework)" if task["feedback"] else ""))
        files = clean_files(out.get("files"), role)
        # Role boundary at the file level: a worker delivers the one file it owns; anything else is ignored.
        # (Otherwise a DB dev's stray backend file could silently overwrite the backend developer's work.)
        own = ROLE_PATH[role]
        ignored = [p for p in files if p != own]
        files = {p: c for p, c in files.items() if p == own}
        shown = ", ".join(files) or "no deliverable"
        e2 = ctx.msg(level, role, boss, f"submitted {task['id']} attempt {n}: {shown}"
                     + (f" (ignored files outside its role: {', '.join(ignored)})" if ignored else ""),
                     notes=out.get("notes", ""), ignored=ignored)
        upd = {"tasks": {task["id"]: {**task, "status": "submitted", "attempt": n, "feedback": []}},
               "artifacts": {task["id"]: files}, "audit": [e1, e2]}
        if ctx.topology == "flat":
            upd["transcript"] = [{"seq": e2["seq"], "from": role, "to": boss,
                                  "content": f"{task['id']} attempt {n} files: " + json.dumps(files)}]
        return upd
    return worker
