"""A chat session: one human PM, one run of the hierarchy, observable from outside.

The graph runs on a background thread. When it hits ``interrupt()`` the thread publishes an *ask*
and blocks until ``answer()`` is called (by the HTTP layer, or directly by tests).
Observers read two things: an append-only **feed** (every audit event, in order) and a **snapshot**
(task board, criteria, per-agent activity, live metrics) rebuilt from the latest graph state.
"""
from __future__ import annotations

import queue
import threading
import time
import uuid

from langgraph.types import Command

from ..agents.human_pm import make_criteria
from ..agents.views import verified_criteria
from ..config import CrewConfig
from ..graphs.human_strategic import build_human_strategic_graph
from ..metrics import compute_metrics
from ..report import write_run
from ..runner import DEFAULT_MODEL, RunResult, make_llm
from ..runtime import BoundaryViolation, BudgetExceeded, RunContext
from ..scenarios import Scenario
from ..state import active_tasks

FAULTS = {
    "db_missing_unique": "DB dev forgets the UNIQUE constraint (QA catches it, Tech Lead re-assigns)",
    "be_order_asc": "BE dev sorts oldest-first (QA catches it, Tech Lead re-assigns)",
    "be_realtime_unfixable": "BE dev can never deliver push updates (retries exhaust, Tech Lead escalates to you)",
}
AGENTS = [("pm", "You (PM)", 1), ("tech_lead", "Tech Lead", 1), ("db", "DB dev", 2), ("be", "BE dev", 2),
          ("fe", "FE dev", 2), ("qa", "QA", 2)]


class ChatSession:
    def __init__(self, request: str, rows: list, faults: dict, llm_kind: str = "mock", latency: float = 0.4,
                 max_retries: int = 2, max_rewrites: int = 2, out_dir: str | None = "out", model: str | None = None):
        self.id = uuid.uuid4().hex[:8]
        self.request, self.out_dir, self.llm_kind = request, out_dir, llm_kind
        self.cfg = CrewConfig(latency_scale=latency, max_retries=max_retries, max_pm_rewrites=max_rewrites,
                              model=model or DEFAULT_MODEL)
        self.scenario = Scenario(f"chat-{self.id}", "interactive session", request, faults)
        self.story_rows = make_criteria(rows, [], [])
        if not self.story_rows:
            raise ValueError("pick at least one acceptance criterion")
        self.ctx = RunContext(self.cfg, make_llm(llm_kind, self.scenario, self.cfg))
        self.ctx.listeners.append(self._on_hook)
        self.graph = build_human_strategic_graph(self.ctx)
        self.config = {"recursion_limit": self.cfg.recursion_limit, "configurable": {"thread_id": self.id}}

        self._lock = threading.Lock()
        self.feed: list[dict] = []
        self.working: dict[int, dict] = {}
        self.state: dict = {}
        self.ask: dict | None = None
        self.status = "running"            # running | waiting | done | error
        self.error = ""
        self.final: dict | None = None
        self._answers: queue.Queue = queue.Queue()
        self._started = time.perf_counter()
        self._thread = threading.Thread(target=self._run, name=f"session-{self.id}", daemon=True)

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "ChatSession":
        self._thread.start()
        return self

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def answer(self, decision: dict) -> None:
        with self._lock:
            ask = self.ask
            if ask is None:
                raise ValueError("the crew is not waiting for a decision")
            if decision.get("action") not in ("accept", "revise", "abort"):
                raise ValueError("action must be accept, revise or abort")
            if decision["action"] == "accept" and ask["kind"] != "acceptance":
                raise ValueError("there is nothing to accept yet")
            self.ask, self.status = None, "running"
        self._answers.put(decision)

    # -- observers ---------------------------------------------------------
    def _on_hook(self, kind: str, payload: dict) -> None:
        with self._lock:
            if kind == "event":
                self.feed.append(payload)
            elif kind == "call_start":
                self.working[payload["idx"]] = payload
            elif kind == "call_end":
                self.working.pop(payload["idx"], None)

    def poll(self, since: int = 0) -> dict:
        with self._lock:
            feed, ask, status, error = self.feed[since:], self.ask, self.status, self.error
            n = len(self.feed)
        return {"id": self.id, "feed": feed, "next": n, "status": status, "ask": ask, "error": error,
                "backend": {"kind": self.llm_kind, "model": None if self.llm_kind == "mock" else self.cfg.model},
                "snapshot": self.snapshot(), "final": self.final}

    def snapshot(self) -> dict:
        st, ctx = dict(self.state), self.ctx
        with self._lock:
            working = list(self.working.values())
        records = ctx.records()
        busy = {w["actor"] for w in working}
        agents = []
        for key, label, level in AGENTS:
            mine = [r for r in records if r.actor == key]
            agents.append({"key": key, "label": label, "level": level, "working": key in busy,
                           "doing": next((w["summary"] for w in working if w["actor"] == key), ""),
                           "calls": len(mine), "in": sum(r.input_tokens for r in mine),
                           "out": sum(r.output_tokens for r in mine)})
        story = st.get("story") or {}
        verified = set(verified_criteria(st)) if story and st.get("tasks") is not None else set()
        tasks = []
        for t in active_tasks(st) if story else []:
            last = next((q for q in reversed(st.get("qa_log", [])) if q["task_id"] == t["id"]), None)
            tasks.append({"id": t["id"], "role": t["role"], "title": t["title"], "status": t["status"],
                          "attempt": t["attempt"], "retries": t["retry_count"], "max_retries": self.cfg.max_retries,
                          "busy": t["role"] in busy,
                          "failed": [c for c in (last["checks"] if last else []) if not c["passed"]]})
        tin, tout = sum(r.input_tokens for r in records), sum(r.output_tokens for r in records)
        coord = sum(r.input_tokens + r.output_tokens for r in records if r.category == "coordination")
        return {
            "story": {"version": story.get("version"), "criteria": [{**c, "verified": c["id"] in verified}
                                                                    for c in story.get("criteria", [])],
                      "deferred": story.get("deferred", [])},
            "tasks": tasks, "agents": agents, "rewrites": st.get("pm_rewrites", 0),
            "calls": [{"actor": r.actor, "role": r.role, "start": r.start, "end": r.end} for r in records]
                     + [{"actor": w["actor"], "role": w["role"], "start": w["start"], "end": None} for w in working],
            "now": round(ctx.now(), 2),
            "metrics": {"llm_calls": len(records), "in": tin, "out": tout,
                        "cost": round(tin * self.cfg.price_in_per_m / 1e6 + tout * self.cfg.price_out_per_m / 1e6, 4),
                        "coord_share": round(coord / max(1, tin + tout), 3),
                        "guards": sum(1 for e in ctx.events if e["kind"] == "guard"),
                        "retries": sum(t["retry_count"] for t in st.get("tasks", {}).values()),
                        "escalations": len(st.get("escalations", [])),
                        "max_rewrites": self.cfg.max_pm_rewrites, "elapsed": round(time.perf_counter() - self._started, 1)},
        }

    def files(self) -> dict:
        st = self.state
        out = {}
        for t in (active_tasks(st) if st.get("story") else []):
            out.update(st.get("artifacts", {}).get(t["id"], {}))
        return out

    # -- the run -----------------------------------------------------------
    def _run(self) -> None:
        story = {"version": 1, "title": "Interactive story", "summary": self.request,
                 "criteria": self.story_rows, "deferred": []}
        payload = {"request": self.request, "story": story, "tasks": {}, "artifacts": {}}
        error = ""
        try:
            while True:
                for _ns, values in self.graph.stream(payload, self.config, stream_mode="values", subgraphs=True):
                    if isinstance(values, dict) and "request" in values:
                        self.state = values
                snap = self.graph.get_state(self.config)
                self.state = snap.values or self.state
                if not snap.next:
                    break
                ask = next(i.value for t in snap.tasks for i in t.interrupts)
                with self._lock:
                    self.ask, self.status = ask, "waiting"
                payload = Command(resume=self._answers.get())
        except (BudgetExceeded, BoundaryViolation) as exc:
            error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # surface anything else to the UI instead of dying silently
            error = f"{type(exc).__name__}: {exc}"
        self._finish(error)

    def _finish(self, error: str) -> None:
        st = self.state
        wall = time.perf_counter() - self._started
        metrics = compute_metrics("hierarchy-human", self.scenario.name, st, self.ctx, self.cfg, wall, error)
        result = RunResult(self.scenario.name, "hierarchy-human", st, self.ctx, metrics)
        report_dir = ""
        if self.out_dir and st.get("story"):
            report_dir = str(write_run(result, self.out_dir))
        report = (result.out_dir / "qa_report.md").read_text(encoding="utf-8") if result.out_dir else ""
        with self._lock:
            self.final = {"status": st.get("status", "aborted"), "metrics": metrics, "report": report,
                          "report_dir": report_dir, "note": st.get("final_note", "")}
            self.error, self.ask = error, None
            self.status = "error" if error else "done"
