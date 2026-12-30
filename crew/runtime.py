"""RunContext: the one object every agent node shares.

It owns three cross-cutting concerns, deliberately kept *outside* the agents:

1. Audit      - every message/action gets a run-wide ``seq`` and lands in the log.
2. Boundaries - ``msg()`` refuses routes the org chart does not allow
                (e.g. PM -> frontend developer).
3. Metering   - ``call()`` is the only way to reach an LLM; it enforces the call
                budget and records tokens + start/end timestamps per call.
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, asdict
from typing import Callable, Optional

from .config import CrewConfig

# Who may talk to whom. Directed edges: sender -> allowed receivers.
HIERARCHY_EDGES = {
    "user": {"pm"},
    "pm": {"user", "tech_lead"},
    "tech_lead": {"pm", "db", "be", "fe", "qa"},
    "db": {"tech_lead"}, "be": {"tech_lead"}, "fe": {"tech_lead"},
    "qa": {"tech_lead"},
}
FLAT_EDGES = {
    "user": {"supervisor"},
    "supervisor": {"user", "db", "be", "fe", "qa"},
    "db": {"supervisor"}, "be": {"supervisor"}, "fe": {"supervisor"}, "qa": {"supervisor"},
}

CATEGORY = {"pm": "coordination", "tech_lead": "coordination", "supervisor": "coordination",
            "db": "execution", "be": "execution", "fe": "execution", "qa": "verification"}


class BoundaryViolation(Exception):
    pass


class BudgetExceeded(Exception):
    pass


@dataclass
class CallRecord:
    idx: int
    actor: str
    role: str
    category: str
    level: int
    input_tokens: int
    output_tokens: int
    start: float
    end: float
    thread: str
    estimated: bool


class RunContext:
    def __init__(self, cfg: CrewConfig, llm, topology: str = "hierarchy",
                 verbose: bool = False, printer: Callable[[str], None] = print):
        self.cfg, self.llm, self.topology = cfg, llm, topology
        self.edges = HIERARCHY_EDGES if topology == "hierarchy" else FLAT_EDGES
        self.verbose, self._print = verbose, printer
        self.t0 = time.perf_counter()
        self._seq = 0
        self._lock = threading.RLock()   # re-entrant: call() logs a guard event while holding it
        self.events: list[dict] = []
        self.calls: list[CallRecord] = []
        self.exchanges: list[dict] = []   # raw prompts/responses, kept so a run can be inspected and replayed
        # Observers (e.g. the web UI): fn(kind, payload) for "event", "call_start", "call_end".
        # They watch the run; they never write to the audit log.
        self.listeners: list[Callable[[str, dict], None]] = []

    def _emit(self, kind: str, payload: dict) -> None:
        for fn in list(self.listeners):
            try:
                fn(kind, payload)
            except Exception:
                pass  # a broken observer must never break a run

    # -- audit ------------------------------------------------------------
    def now(self) -> float:
        return time.perf_counter() - self.t0

    def event(self, level: int, actor: str, kind: str, summary: str,
              to: Optional[str] = None, **data) -> dict:
        with self._lock:
            self._seq += 1
            ev = {"seq": self._seq, "t": round(self.now(), 3), "level": level, "actor": actor,
                  "kind": kind, "to": to, "summary": summary, "data": data}
            self.events.append(ev)
            if self.verbose:
                arrow = f"-> {to}" if to else ""
                self._print(f"[{ev['t']:7.2f}s] L{level} {actor:<10} {kind:<10} {arrow:<14} {summary}")
        self._emit("event", ev)
        return ev

    def msg(self, level: int, frm: str, to: str, summary: str, **data) -> dict:
        """A message between two agents. Raises if the org chart forbids the route."""
        if to not in self.edges.get(frm, set()):
            ev = self.event(level, frm, "violation", f"BLOCKED {frm} -> {to}: {summary}", to=to)
            raise BoundaryViolation(f"{frm} may not message {to} (seq {ev['seq']})")
        return self.event(level, frm, "message", summary, to=to, **data)

    # -- llm --------------------------------------------------------------
    def call(self, actor: str, role: str, level: int, system: str, user: str,
             summary: str = "") -> tuple[dict, dict]:
        """Single entry point to the LLM. Returns (parsed_json, audit_event)."""
        with self._lock:
            if len(self.calls) >= self.cfg.max_llm_calls:
                self.event(level, actor, "guard", f"LLM budget exhausted ({self.cfg.max_llm_calls} calls)")
                raise BudgetExceeded(f"max_llm_calls={self.cfg.max_llm_calls}")
            idx = len(self.calls)
            self.calls.append(None)  # reserve the slot so parallel calls can't overshoot
        start = self.now()
        self._emit("call_start", {"idx": idx, "actor": actor, "role": role, "summary": summary, "start": start})
        try:
            res = self.llm.complete(role, system, user)
        finally:
            self._emit("call_end", {"idx": idx})
        end = self.now()
        rec = CallRecord(idx, actor, role, CATEGORY[actor], level, res.input_tokens,
                         res.output_tokens, start, end, threading.current_thread().name, res.estimated)
        with self._lock:
            self.calls[idx] = rec
        self.last_raw = res.text
        parsed = parse_json(res.text)
        ev = self.event(level, actor, "llm_call", summary or role,
                        role=role, in_tokens=res.input_tokens, out_tokens=res.output_tokens,
                        ms=int((end - start) * 1000))
        with self._lock:
            self.exchanges.append({"idx": idx, "seq": ev["seq"], "actor": actor, "role": role, "user": user,
                                   "response": res.text})
        return parsed, ev

    def records(self) -> list[CallRecord]:
        return [c for c in self.calls if c is not None]

    def calls_as_dicts(self) -> list[dict]:
        return [asdict(c) for c in self.records()]


def parse_json(text: str) -> dict:
    """Models sometimes wrap JSON in prose or code fences; be tolerant, then strict."""
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    if not t.startswith("{"):
        s, e = t.find("{"), t.rfind("}")
        if s != -1 and e != -1:
            t = t[s:e + 1]
    return json.loads(t)
