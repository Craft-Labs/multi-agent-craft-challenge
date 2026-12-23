"""Write a run to disk: code artifacts, QA report, audit log, metrics, timeline."""
from __future__ import annotations

import json
from pathlib import Path

from .agents.views import verified_criteria
from .render import event_line, scorecard, timeline
from .state import active_tasks


def qa_report(result) -> str:
    st, m = result.state, result.metrics
    story = st.get("story", {})
    tasks = active_tasks(st)
    verified = set(verified_criteria(st)) if story else set()
    latest: dict[str, dict] = {}
    for q in st.get("qa_log", []):
        latest[q["task_id"]] = q

    L = [f"# QA Report - {story.get('title', 'n/a')}", "",
         f"- **Scenario:** `{result.scenario}`  |  **Architecture:** `{result.arch}`",
         f"- **Outcome:** {'ACCEPTED' if m['success'] else m['status'].upper()}"
         f"  |  story v{m['story_version']}  |  {m['criteria_verified']}/{m['criteria_total']} criteria verified"
         f"  |  {m['criteria_deferred']} deferred",
         f"- **Original request:** {st.get('request', '')}", ""]

    L += ["## Acceptance criteria", "", "| ID | Criterion | Status | Evidence (check -> result) |", "|---|---|---|---|"]
    for c in story.get("criteria", []):
        ev = []
        for t in tasks:
            q = latest.get(t["id"])
            for ch in (q["checks"] if q else []):
                if ch["ac"] == c["id"]:
                    ev.append(f"`{ch['id']}` {'pass' if ch['passed'] else 'FAIL'}")
        status = "VERIFIED" if c["id"] in verified else "NOT VERIFIED"
        L.append(f"| {c['id']} | {c['text']} | {status} | {', '.join(ev) or '-'} |")
    for c in story.get("deferred", []):
        L.append(f"| {c['id']} | {c['text']} | DEFERRED by PM | {c.get('reason', '')} |")
    L.append("")

    L += ["## Task history (every attempt, in order)", ""]
    for t in tasks:
        L += [f"### `{t['id']}` ({t['role']}) - final status: **{t['status']}**, "
              f"{t['attempt']} attempt(s), {t['retry_count']} retr{'y' if t['retry_count'] == 1 else 'ies'}", ""]
        L += ["| Attempt | Verdict | Failed checks | QA feedback |", "|---|---|---|---|"]
        for q in (x for x in st.get("qa_log", []) if x["task_id"] == t["id"]):
            bad = [c for c in q["checks"] if not c["passed"]]
            L.append(f"| {q['attempt']} | {'PASS' if q['passed'] else 'FAIL'} | "
                     f"{', '.join(f'`{c['id']}`' for c in bad) or '-'} | {' '.join(q['feedback']) or '-'} |")
        L.append("")

    older = [t for t in st.get("tasks", {}).values() if t["story_version"] != story.get("version")]
    if older:
        L += ["## Tasks from superseded story versions", ""]
        L += [f"- `{t['id']}`: {t['status']} after {t['attempt']} attempt(s)" for t in older]
        L.append("")

    L += ["## Escalations", ""]
    if st.get("escalations"):
        for e in st["escalations"]:
            L.append(f"- **{e['kind']}** ({e['from']} -> {e['to']}, story v{e['story_version']}): {e['reason']}")
            for ev in e.get("evidence", []):
                L.append(f"  - evidence: `{ev['task_id']}` {ev['attempts']} attempts; failed "
                         + ", ".join(f"`{c['id']}` ({c['detail']})" for c in ev["failed_checks"]))
    else:
        L.append("None.")
    L += ["", "## Loop guards fired", ""]
    guards = [e for e in result.ctx.events if e["kind"] == "guard"]
    L += [f"- t={g['t']}s {g['actor']}: {g['summary']}" for g in guards] or ["None."]
    L += ["", "## Run metrics", "", "```", scorecard(m), "```", "",
          "## Limits of this QA", "",
          "- DB: DDL executed in SQLite and introspected. BE: black-box harness executed in a subprocess against "
          "the DB agent's schema. FE: static contract checks plus `node --check` when Node is installed - "
          "the page is **not** rendered in a browser.",
          "- Generated code is executed locally with a timeout but without OS-level sandboxing.", ""]
    return "\n".join(L)


def write_run(result, base: str | Path = "out") -> Path:
    d = Path(base) / f"{result.scenario}-{result.arch}"
    d.mkdir(parents=True, exist_ok=True)
    st = result.state
    for t in active_tasks(st):
        for path, content in st.get("artifacts", {}).get(t["id"], {}).items():
            p = d / "src" / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
    (d / "qa_report.md").write_text(qa_report(result), encoding="utf-8")
    (d / "audit.jsonl").write_text("\n".join(json.dumps(e) for e in result.ctx.events), encoding="utf-8")
    (d / "llm_calls.jsonl").write_text("\n".join(json.dumps(x) for x in result.ctx.exchanges), encoding="utf-8")
    (d / "metrics.json").write_text(json.dumps(result.metrics, indent=2), encoding="utf-8")
    (d / "timeline.txt").write_text(timeline(result.ctx.calls_as_dicts()), encoding="utf-8")
    (d / "events.txt").write_text("\n".join(event_line(e) for e in result.ctx.events), encoding="utf-8")
    result.out_dir = d
    return d
