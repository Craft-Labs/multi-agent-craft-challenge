"""Metrics: the point of the exercise. Everything is derived from the call log + final state."""
from collections import defaultdict

from .agents.views import verified_criteria
from .config import CrewConfig


def busy_time(calls: list) -> float:
    """Length of the union of call intervals: time during which at least one LLM call was in flight."""
    total, cur_end = 0.0, None
    cur_start = None
    for s, e in sorted((c["start"], c["end"]) for c in calls):
        if cur_end is None or s > cur_end:
            if cur_end is not None:
                total += cur_end - cur_start
            cur_start, cur_end = s, e
        else:
            cur_end = max(cur_end, e)
    if cur_end is not None:
        total += cur_end - cur_start
    return total


def peak_concurrency(calls: list) -> int:
    pts = sorted([(c["start"], 1) for c in calls] + [(c["end"], -1) for c in calls], key=lambda p: (p[0], p[1]))
    cur = peak = 0
    for _, d in pts:
        cur += d
        peak = max(peak, cur)
    return peak


def compute_metrics(arch: str, scenario: str, state: dict, ctx, cfg: CrewConfig, wall_s: float, error: str = "") -> dict:
    calls = ctx.calls_as_dicts()
    tin = sum(c["input_tokens"] for c in calls)
    tout = sum(c["output_tokens"] for c in calls)
    by_cat, by_actor = defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "max_in": 0}), defaultdict(
        lambda: {"calls": 0, "in": 0, "out": 0, "max_in": 0})
    for c in calls:
        for bucket in (by_cat[c["category"]], by_actor[c["actor"]]):
            bucket["calls"] += 1
            bucket["in"] += c["input_tokens"]
            bucket["out"] += c["output_tokens"]
            bucket["max_in"] = max(bucket["max_in"], c["input_tokens"])
    coord = by_cat["coordination"]["in"] + by_cat["coordination"]["out"]
    story = state.get("story", {})
    tasks = list(state.get("tasks", {}).values())
    verified = verified_criteria(state) if story else []
    serial = sum(c["end"] - c["start"] for c in calls)
    busy = busy_time(calls)
    status = state.get("status", "aborted") if not error else "aborted"
    escs = state.get("escalations", [])
    return {
        "arch": arch, "scenario": scenario, "status": status, "error": error,
        "success": status == "accepted" and bool(story) and len(verified) == len(story["criteria"]),
        "llm_calls": len(calls), "input_tokens": tin, "output_tokens": tout, "total_tokens": tin + tout,
        "cost_usd": round(tin * cfg.price_in_per_m / 1e6 + tout * cfg.price_out_per_m / 1e6, 5),
        "coordination_tokens": coord, "coordination_share": round(coord / max(1, tin + tout), 3),
        "coordination_calls": by_cat["coordination"]["calls"],
        "max_prompt_tokens": max((c["input_tokens"] for c in calls), default=0),
        "mean_prompt_tokens": round(tin / max(1, len(calls))),
        "by_category": dict(by_cat), "by_actor": dict(by_actor),
        "wall_s": round(wall_s, 2), "llm_serial_s": round(serial, 2), "llm_busy_s": round(busy, 2),
        "parallel_speedup": round(serial / max(busy, 1e-9), 2), "peak_concurrency": peak_concurrency(calls),
        "retries": sum(t["retry_count"] for t in tasks),
        "escalations": len(escs), "pm_rewrites": state.get("pm_rewrites", 0),
        # An escalation that reaches a *different* agent is a real hand-off of authority.
        "cross_agent_escalations": sum(1 for e in escs if e["from"] != e["to"]),
        "guards_fired": sum(1 for e in ctx.events if e["kind"] == "guard"),
        "criteria_total": len(story.get("criteria", [])), "criteria_verified": len(verified),
        "criteria_deferred": len(story.get("deferred", [])),
        "story_version": story.get("version", 0),
        "tokens_estimated": any(c["estimated"] for c in calls),
    }
