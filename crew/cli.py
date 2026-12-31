"""CLI:  python -m crew <run|bench|replay|graph> ..."""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

from .config import CrewConfig
from .render import event_line, scorecard, timeline
from .report import write_run
from .runner import ARCHS, DEFAULT_MODEL, LLM_KINDS, run_crew
from .scenarios import SCENARIOS


def cmd_run(a) -> int:
    cfg = CrewConfig(latency_scale=a.latency, max_retries=a.max_retries, max_pm_rewrites=a.max_rewrites,
                     model=a.model or DEFAULT_MODEL)
    sc = SCENARIOS[a.scenario]
    print(f"\n=== {sc.title} | scenario={sc.name} arch={a.arch} llm={a.llm} ===")
    print(f"request: {a.request or sc.request}\n")
    r = run_crew(sc, a.arch, cfg, a.llm, verbose=not a.quiet, request=a.request)
    d = write_run(r, a.out)
    print("\n" + timeline(r.ctx.calls_as_dicts()))
    print("\nScorecard\n" + scorecard(r.metrics))
    print(f"\nArtifacts, QA report, audit log and metrics written to: {d}")
    if r.metrics["error"]:
        print("ABORTED:", r.metrics["error"])
    return 0 if r.metrics["success"] else 1


def _median(rows: list[dict], key: str):
    return round(statistics.median(r[key] for r in rows), 2)


def cmd_bench(a) -> int:
    cfg = CrewConfig(latency_scale=a.latency, model=a.model or DEFAULT_MODEL)
    scenarios = a.scenarios or list(SCENARIOS)
    archs = a.archs or list(ARCHS)
    table, raw = [], []
    for s in scenarios:
        for arch in archs:
            runs = []
            for _ in range(a.reps):
                r = run_crew(s, arch, cfg, a.llm)
                runs.append(r.metrics)
                raw.append(r.metrics)
            m = runs[0]
            table.append({**m, "wall_s": _median(runs, "wall_s"), "reps": a.reps,
                          "success_rate": sum(x["success"] for x in runs) / len(runs)})
            print(f"  {s:<6} {arch:<12} ok={m['success']} calls={m['llm_calls']:>3} tokens={m['total_tokens']:>7,} "
                  f"wall={table[-1]['wall_s']}s", file=sys.stderr)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "bench.json").write_text(json.dumps({"llm": a.llm, "reps": a.reps, "latency_scale": a.latency,
                                                "rows": table}, indent=2), encoding="utf-8")
    md = bench_markdown(table, a.llm)
    (out / "bench.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    return 0


def bench_markdown(rows: list[dict], llm: str) -> str:
    L = [f"_LLM backend: `{llm}`" + (" (input tokens are real prompt sizes; output tokens and latency are simulated)_"
                                    if llm == "mock" else "_"), ""]
    L += ["| Scenario | Architecture | OK | LLM calls | Input tok | Output tok | Total tok | Cost (USD) | "
          "Max prompt | Coord. tax | Retries | Escal. | Wall (s) |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['scenario']} | {r['arch']} | {'yes' if r['success'] else 'NO'} | {r['llm_calls']} | "
                 f"{r['input_tokens']:,} | {r['output_tokens']:,} | {r['total_tokens']:,} | {r['cost_usd']:.4f} | "
                 f"{r['max_prompt_tokens']:,} | {r['coordination_share']:.0%} | {r['retries']} | "
                 f"{r['escalations']} | {r['wall_s']} |")
    by_arch: dict[str, list] = {}
    for r in rows:
        by_arch.setdefault(r["arch"], []).append(r)
    L += ["", "**Totals across scenarios**", "", "| Architecture | Success | LLM calls | Total tok | Cost (USD) | vs hierarchy (tokens) |",
          "|---|---|---|---|---|---|"]
    base = sum(r["total_tokens"] for r in by_arch.get("hierarchy", [])) or None
    for arch, rs in by_arch.items():
        tot = sum(r["total_tokens"] for r in rs)
        L.append(f"| {arch} | {sum(r['success'] for r in rs)}/{len(rs)} | {sum(r['llm_calls'] for r in rs)} | {tot:,} | "
                 f"{sum(r['cost_usd'] for r in rs):.4f} | {'-' if not base else f'{tot / base:.2f}x'} |")
    return "\n".join(L)


def cmd_replay(a) -> int:
    d = Path(a.run_dir)
    events = [json.loads(line) for line in (d / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    print(f"Replaying {len(events)} audit events from {d} (no LLM calls are made)\n")
    for e in events:
        print(event_line(e))
    print("\n" + (d / "timeline.txt").read_text(encoding="utf-8"))
    print("\nScorecard\n" + scorecard(json.loads((d / "metrics.json").read_text(encoding="utf-8"))))
    return 0


def cmd_graph(a) -> int:
    from .llm import MockLLM
    from .graphs.execution import build_execution_graph
    from .graphs.flat import build_flat_graph
    from .graphs.strategic import build_strategic_graph
    from .runtime import RunContext
    ctx = RunContext(CrewConfig(), MockLLM())
    fctx = RunContext(CrewConfig(), MockLLM(), topology="flat")
    parts = {
        "Level 1 - strategic graph (execution level shown as one node)": build_strategic_graph(ctx).get_graph(),
        "Level 2 - execution graph (also runnable on its own)": build_execution_graph(ctx).get_graph(),
        "Level 1 expanded (xray: subgraph inlined)": build_strategic_graph(ctx).get_graph(xray=True),
        "Flat supervisor baseline": build_flat_graph(fctx, True).get_graph(),
    }
    out = ["# Graph diagrams (generated by `python -m crew graph`)", ""]
    for title, g in parts.items():
        out += [f"## {title}", "", "```mermaid", g.draw_mermaid(), "```", ""]
    text = "\n".join(out)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {a.out}")
    else:
        print(text)
    return 0


def cmd_chat(a) -> int:
    from .web.server import serve
    serve(a.port, open_browser=not a.no_browser)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="crew", description="Hierarchical multi-agent software crew (POC)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run one scenario")
    r.add_argument("--scenario", choices=SCENARIOS, default="happy")
    r.add_argument("--arch", choices=ARCHS, default="hierarchy")
    r.add_argument("--llm", choices=LLM_KINDS, default="mock")
    r.add_argument("--model", help="model name for --llm anthropic / ollama (e.g. qwen-coder-7b)")
    r.add_argument("--request", help="override the scenario's raw feature request")
    r.add_argument("--latency", type=float, default=0.05, help="mock latency scale (0 = instant)")
    r.add_argument("--max-retries", type=int, default=2)
    r.add_argument("--max-rewrites", type=int, default=2)
    r.add_argument("--out", default="out")
    r.add_argument("--quiet", action="store_true")
    r.set_defaults(fn=cmd_run)

    b = sub.add_parser("bench", help="compare architectures across scenarios")
    b.add_argument("--scenarios", nargs="*", choices=list(SCENARIOS))
    b.add_argument("--archs", nargs="*", choices=ARCHS)
    b.add_argument("--llm", choices=LLM_KINDS, default="mock")
    b.add_argument("--model", help="model name for --llm anthropic / ollama")
    b.add_argument("--reps", type=int, default=3)
    b.add_argument("--latency", type=float, default=0.05)
    b.add_argument("--out", default="out/bench")
    b.set_defaults(fn=cmd_bench)

    rp = sub.add_parser("replay", help="re-print a stored run from its audit log")
    rp.add_argument("run_dir")
    rp.set_defaults(fn=cmd_replay)

    g = sub.add_parser("graph", help="export Mermaid diagrams of the graphs")
    g.add_argument("--out")
    g.set_defaults(fn=cmd_graph)

    c = sub.add_parser("chat", help="browser chat where YOU are the PM and the Tech Lead listens")
    c.add_argument("--port", type=int, default=8765)
    c.add_argument("--no-browser", action="store_true")
    c.set_defaults(fn=cmd_chat)

    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
