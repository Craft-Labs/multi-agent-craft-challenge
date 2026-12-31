"""Levels are separable, roles are fenced, the audit trail is consistent."""
import pytest

from crew.agents.lead import make_review
from crew.agents.pm import make_pm_acceptance
from crew.agents.prompts import SYSTEM
from crew.config import CrewConfig
from crew.graphs.execution import build_execution_graph
from crew.llm import MockLLM
from crew.runtime import BoundaryViolation, RunContext
from crew.state import merge_by_seq


def ctx_for(topology="hierarchy", **cfg):
    return RunContext(CrewConfig(latency_scale=0, **cfg), MockLLM(), topology=topology)


@pytest.mark.parametrize("frm,to", [("pm", "fe"), ("pm", "be"), ("pm", "qa"), ("fe", "pm"), ("db", "be"),
                                    ("qa", "pm"), ("user", "tech_lead")])
def test_no_agent_skips_a_level(frm, to):
    ctx = ctx_for()
    with pytest.raises(BoundaryViolation):
        ctx.msg(1, frm, to, "hello")
    assert ctx.events[-1]["kind"] == "violation", "the attempt itself is audited"


def test_allowed_routes_pass_and_flat_topology_differs():
    ctx = ctx_for()
    ctx.msg(1, "pm", "tech_lead", "ok")
    ctx.msg(2, "tech_lead", "qa", "ok")
    with pytest.raises(BoundaryViolation):
        ctx_for("flat").msg(1, "user", "pm", "no PM exists in a flat crew")


def test_execution_level_runs_and_passes_on_its_own():
    """Level 2 is an independent graph: hand it a story, get a delivery - no PM involved."""
    ctx = ctx_for()
    story = MockLLM()._respond("pm_intake", {"request": "save articles, remove items, no duplicates, view"})
    state = build_execution_graph(ctx).invoke(
        {"story": {"version": 1, **story, "deferred": []}, "tasks": {}, "artifacts": {}})
    assert state["outcome"] == "delivered"
    assert not any(e["actor"] == "pm" for e in ctx.events)


def test_execution_level_escalates_on_its_own():
    ctx = ctx_for()
    story = {"version": 1, "title": "x", "summary": "x", "deferred": [],
             "criteria": [{"id": "AC1", "topic": "ux_feel", "text": "delightful", "testable": False}]}
    state = build_execution_graph(ctx).invoke({"story": story, "tasks": {}, "artifacts": {}})
    assert state["outcome"] == "escalated" and state["escalation"]["kind"] == "cannot_decompose"


def test_pm_never_sees_code_or_tasks_but_flat_workers_see_everything(runner):
    h = runner("happy")
    pm_prompts = [x["user"] for x in h.ctx.exchanges if x["actor"] == "pm"]
    assert pm_prompts and not any(w in p for p in pm_prompts
                                  for w in ("CREATE TABLE", "def ", "<script", "previous_files", "v1-be-api"))
    lead_prompts = [x["user"] for x in h.ctx.exchanges if x["actor"] == "tech_lead"]
    assert not any(w in p for p in lead_prompts for w in ("CREATE TABLE", "def ", "<script"))
    for x in h.ctx.exchanges:
        if x["role"] == "worker_fe":
            assert "handle_request(conn" not in x["user"].split('"contract"')[0], "fe never sees be code"

    shared = runner("happy", "flat-shared")
    be_rework = [x for x in shared.ctx.exchanges if x["role"] == "worker_be"][-1]["user"]
    assert "CREATE TABLE" in be_rework, "in a shared transcript every agent carries everyone's code"
    assert "CREATE TABLE" not in [x for x in h.ctx.exchanges if x["role"] == "worker_be"][-1]["user"]


def test_prompt_size_by_role_is_smaller_in_the_hierarchy(runner):
    h, f = runner("stuck").metrics, runner("stuck", "flat-shared").metrics
    assert h["by_actor"]["pm"]["max_in"] < f["by_actor"]["supervisor"]["max_in"]
    assert h["by_actor"]["tech_lead"]["max_in"] < f["by_actor"]["supervisor"]["max_in"]


def test_audit_trail_is_ordered_unique_and_complete(runner):
    for scenario in ("happy", "stuck"):
        r = runner(scenario)
        seqs = [e["seq"] for e in r.state["audit"]]
        assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)), "subgraph merge must not duplicate entries"
        assert seqs == [e["seq"] for e in r.ctx.events], "state audit == every event emitted"


def test_merge_by_seq_is_idempotent():
    a = [{"seq": 1}, {"seq": 3}]
    assert merge_by_seq(a, [{"seq": 2}, {"seq": 3}]) == [{"seq": 1}, {"seq": 2}, {"seq": 3}]
    assert merge_by_seq(merge_by_seq(a, a), a) == a


def test_pm_rejects_delivery_with_unverified_criteria():
    ctx = ctx_for()
    story = {"version": 1, "title": "t", "summary": "s", "deferred": [],
             "criteria": [{"id": "AC1", "topic": "add", "text": "t", "testable": True}]}
    state = {"story": story, "tasks": {"v1-be": {"id": "v1-be", "story_version": 1, "status": "failed", "retry_count": 0,
                                               "criteria": [{"id": "AC1"}]}}}
    upd = make_pm_acceptance(ctx)(state)
    assert upd["escalation"]["kind"] == "acceptance_rejected" and upd["escalation"]["failing_criteria"] == ["AC1"]
    assert "status" not in upd


def test_raw_qa_evidence_reaches_the_developer_even_if_the_tech_lead_paraphrases_it():
    """Real chain: QA model -> Tech Lead model -> developer. Each hop paraphrased; the evidence must survive."""
    from crew.agents.qa import group_evidence
    failed = [{"id": f"be.{n}", "detail": "AttributeError: 'sqlite3.Connection' has no attribute 'lastrowid' [line 15]"}
              for n in ("add", "order", "remove")] + [{"id": "be.dedupe", "detail": "got 201"}]
    assert group_evidence(failed) == ["be.add, be.order, be.remove: AttributeError: 'sqlite3.Connection' has no attribute "
                                      "'lastrowid' [line 15]", "be.dedupe: got 201"], "identical failures collapse into one line"
    ctx = ctx_for()
    task = {"id": "v1-be", "role": "be", "story_version": 1, "status": "failed", "retry_count": 0, "feedback": ["vague advice"],
            "evidence": group_evidence(failed), "last_failed": ["be.add"]}
    upd = make_review(ctx, "tech_lead", "lead_review", SYSTEM["lead"], 2)({"story": {"version": 1}, "tasks": {"v1-be": task}})
    fb = upd["tasks"]["v1-be"]["feedback"]
    assert upd["tasks"]["v1-be"]["status"] == "needs_rework"
    assert fb[0].startswith("Fix exactly these QA findings") and any("QA evidence (verbatim): be.add" in f and "lastrowid" in f for f in fb)


def test_deadlocked_tasks_are_exhausted_not_looped():
    ctx = ctx_for()
    task = {"id": "v1-be", "role": "be", "story_version": 1, "status": "submitted", "retry_count": 0, "feedback": []}
    upd = make_review(ctx, "tech_lead", "lead_review", SYSTEM["lead"], 2)(
        {"story": {"version": 1}, "tasks": {"v1-be": task}})
    assert upd["tasks"]["v1-be"]["status"] == "exhausted"
