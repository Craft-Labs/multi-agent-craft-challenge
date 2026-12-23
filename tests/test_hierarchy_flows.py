"""The hierarchy's four control-flow paths: fan-out, retry loop, escalation, loop guards."""
from crew.state import active_tasks


def test_happy_path_fans_out_in_parallel(runner):
    r = runner("happy", latency=0.03)
    assert r.metrics["success"]
    assert r.metrics["peak_concurrency"] >= 3, "db/be/fe workers must overlap in time"
    workers = [c for c in r.ctx.records() if c.category == "execution"][:3]
    assert max(c.start for c in workers) < min(c.end for c in workers), "first batch of workers overlaps"
    assert len({c.thread for c in workers}) == 3, "each worker ran on its own thread"


def test_qa_retry_loop_fixes_real_bugs(runner):
    r = runner("happy")
    tasks = {t["role"]: t for t in active_tasks(r.state)}
    assert tasks["db"]["retry_count"] == 1 and tasks["be"]["retry_count"] == 1 and tasks["fe"]["retry_count"] == 0
    assert tasks["be"]["attempt"] == 2
    failures = [q for q in r.state["qa_log"] if not q["passed"]]
    assert {c["id"] for q in failures for c in q["checks"] if not c["passed"]} == {"db.unique", "be.order"}
    assert all(q["feedback"] for q in failures), "a failure always carries actionable feedback"
    assert r.metrics["escalations"] == 0


def test_cannot_decompose_escalates_to_pm_who_rewrites(runner):
    r = runner("vague")
    esc = r.state["escalations"]
    assert [e["kind"] for e in esc] == ["cannot_decompose"]
    assert (esc[0]["from"], esc[0]["to"]) == ("tech_lead", "pm") and esc[0]["unclear_criteria"] == ["AC2"]
    assert r.state["story"]["version"] == 2 and r.state["pm_rewrites"] == 1
    assert r.metrics["success"]
    assert not any(t["story_version"] == 1 for t in r.state["tasks"].values()), "no work started on the bad story"


def test_exhausted_retries_escalate_with_evidence_and_pm_descopes(runner):
    r = runner("stuck")
    v1_be = r.state["tasks"]["v1-be-api"]
    assert v1_be["status"] == "exhausted" and v1_be["retry_count"] == 2 and v1_be["attempt"] == 3
    (esc,) = r.state["escalations"]
    assert esc["kind"] == "retries_exhausted" and esc["failing_criteria"] == ["AC6"]
    assert esc["evidence"][0]["attempts"] == 3
    assert [c["id"] for c in r.state["story"]["deferred"]] == ["AC6"]
    assert r.metrics["success"] and r.metrics["criteria_verified"] == r.metrics["criteria_total"] == 5
    assert any(e["kind"] == "guard" and "exhausted 2/2" in e["summary"] for e in r.ctx.events)


def test_retry_cap_is_configurable_and_enforced_in_code(runner):
    r = runner("stuck", retries=0)
    assert r.state["tasks"]["v1-be-api"]["attempt"] == 1, "0 retries => exactly one attempt before escalating"
    assert r.metrics["success"]


def test_pm_rewrite_budget_terminates_the_run(runner):
    r = runner("stuck", rewrites=0)
    assert r.metrics["status"] == "failed" and not r.metrics["success"]
    assert any(e["kind"] == "guard" and "rewrite budget" in e["summary"] for e in r.ctx.events)
    assert r.ctx.events[-1]["to"] == "user", "the failure is reported to the stakeholder, not swallowed"


def test_global_llm_budget_aborts_runaway_runs(runner):
    r = runner("happy", budget=5)
    assert r.metrics["status"] == "aborted" and "BudgetExceeded" in r.metrics["error"]
    assert r.metrics["llm_calls"] == 5
