"""Human-readable renderings: event line, parallel timeline (Gantt), scorecard."""
from __future__ import annotations


def event_line(ev: dict) -> str:
    arrow = f"-> {ev['to']}" if ev.get("to") else ""
    return f"[{ev['t']:7.2f}s] L{ev['level']} {ev['actor']:<10} {ev['kind']:<10} {arrow:<14} {ev['summary']}"


def timeline(calls: list, width: int = 64) -> str:
    """ASCII Gantt of LLM calls. Overlapping bars = genuinely parallel execution."""
    if not calls:
        return "(no LLM calls)"
    end = max(c["end"] for c in calls)
    scale = width / max(end, 1e-9)
    lines = [f"LLM call timeline (0 .. {end:.2f}s, each column ~{1 / scale:.3f}s)"]
    for c in sorted(calls, key=lambda c: (c["start"], c["idx"])):
        a, b = int(c["start"] * scale), max(int(c["end"] * scale), int(c["start"] * scale) + 1)
        bar = " " * a + "#" * (b - a)
        lines.append(f"{c['actor']:>10}/{c['role'][:14]:<14} |{bar:<{width}}| {c['start']:5.2f}-{c['end']:5.2f}s "
                     f"{c['input_tokens']:>5} in")
    return "\n".join(lines)


def scorecard(m: dict) -> str:
    rows = [
        ("outcome", f"{m['status'].upper()}  ({m['criteria_verified']}/{m['criteria_total']} criteria verified, "
                    f"{m['criteria_deferred']} deferred, story v{m['story_version']})"),
        ("LLM calls", f"{m['llm_calls']}  (coordination {m['coordination_calls']}, "
                      f"execution {m['by_category'].get('execution', {}).get('calls', 0)}, "
                      f"qa {m['by_category'].get('verification', {}).get('calls', 0)})"),
        ("tokens", f"{m['total_tokens']:,}  (in {m['input_tokens']:,} / out {m['output_tokens']:,})"
                   + ("  [estimated]" if m["tokens_estimated"] else "")),
        ("cost", f"${m['cost_usd']:.4f}  (illustrative list price)"),
        ("coordination tax", f"{m['coordination_share']:.0%} of tokens spent by PM / Tech Lead / Supervisor"),
        ("prompt size", f"max {m['max_prompt_tokens']:,}  mean {m['mean_prompt_tokens']:,} tokens"),
        ("parallelism", f"peak {m['peak_concurrency']} concurrent calls, LLM-time speedup x{m['parallel_speedup']}"),
        ("control flow", f"{m['retries']} retries, {m['escalations']} escalations "
                         f"({m['cross_agent_escalations']} to another agent), {m['pm_rewrites']} rewrites, "
                         f"{m['guards_fired']} guards fired"),
        ("wall clock", f"{m['wall_s']}s"),
    ]
    w = max(len(k) for k, _ in rows)
    return "\n".join(f"  {k:<{w}}  {v}" for k, v in rows)
