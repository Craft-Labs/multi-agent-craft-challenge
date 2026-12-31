"""Model output is untrusted: the code normalises it or rejects it. Shapes below come from a real local model."""
import json

import pytest

from crew.agents.lead import contract_from_plan, tasks_from_plan
from crew.agents.pm import _story_criteria, make_pm_acceptance
from crew.agents.workers import clean_files, make_worker
from crew.config import CrewConfig
from crew.llm import MockLLM
from crew.llm.base import LLMResult
from crew.runtime import RunContext
from crew.state import make_task

STORY = {"version": 1, "criteria": [
    {"id": "AC1", "topic": "add", "text": "save", "testable": True},
    {"id": "AC2", "topic": "dedupe", "text": "no dupes", "testable": True},
    {"id": "AC3", "topic": "order", "text": "newest first", "testable": True}]}


def test_task_obligations_come_from_the_platform_not_the_models_labels():
    """A real model labelled every task 'FE'. Dedupe would then have been 'verified' by a task with no check for it."""
    plan = {"can_decompose": True, "contract": "just a string", "tasks": [
        {"role": "FE", "title": "everything", "spec": "do it all", "criteria": ["AC1", "AC2", "AC3"]},
        {"role": "Frontend", "spec": "more ui", "criteria": ["AC2"]}]}
    tasks, unclear, _ = tasks_from_plan(STORY, plan)
    by_role = {t["role"]: t for t in tasks}
    assert [t["id"] for t in tasks] == ["v1-db-schema", "v1-be-api", "v1-fe-ui"] and not unclear
    assert [c["id"] for c in by_role["db"]["criteria"]] == ["AC1", "AC2"], "dedupe needs the schema"
    assert [c["id"] for c in by_role["be"]["criteria"]] == ["AC1", "AC2", "AC3"]
    assert [c["id"] for c in by_role["fe"]["criteria"]] == ["AC1"], "the frontend is not accountable for dedupe or ordering"
    assert "do it all" in by_role["fe"]["spec"] and by_role["fe"]["title"] == "everything"


def test_backend_without_a_storage_criterion_still_gets_a_schema_task():
    story = {"version": 1, "criteria": [{"id": "AC1", "topic": "order", "text": "newest first", "testable": True}]}
    tasks, _, _ = tasks_from_plan(story, {"can_decompose": True, "tasks": []})
    assert [t["role"] for t in tasks] == ["db", "be"] and tasks[0]["criteria"] == []


def test_criteria_the_platform_cannot_verify_always_escalate_whatever_the_plan_says():
    story = {"version": 1, "criteria": [{"id": "AC1", "topic": "add", "text": "save", "testable": True},
                                        {"id": "AC2", "topic": "vibes", "text": "delightful", "testable": True},
                                        {"id": "AC3", "topic": "ui", "text": "pretty", "testable": False}]}
    tasks, unclear, reason = tasks_from_plan(story, {"can_decompose": True, "tasks": [
        {"role": "fe", "criteria": ["AC1", "AC2", "AC3"]}]})
    assert tasks == [] and unclear == ["AC2", "AC3"] and "AC2" in reason


def test_unknown_roles_in_a_plan_are_ignored_they_carry_no_obligations():
    tasks, unclear, _ = tasks_from_plan(STORY, {"can_decompose": True, "tasks": [{"role": "devops", "criteria": ["AC1"]}]})
    assert [t["role"] for t in tasks] == ["db", "be", "fe"] and not unclear


def test_platform_contract_always_wins_over_the_models_contract():
    c = contract_from_plan(STORY, {"contract": {"notes": "ok", "backend": {"file": "evil.py"}}})
    assert c["notes"] == "ok" and c["backend"]["file"] == "backend/reading_list.py"
    assert contract_from_plan(STORY, {"contract": "a string"})["notes"] == "a string"


@pytest.mark.parametrize("path", ["../../evil.py", "/etc/passwd", "C:\\Windows\\x.py", "a/../../b"])
def test_unsafe_worker_paths_are_rejected(path):
    with pytest.raises(ValueError, match="unsafe"):
        clean_files({path: "x"}, "be")


def test_worker_files_are_validated_and_normalised():
    assert clean_files({"backend\\reading_list.py": "code"}, "be") == {"backend/reading_list.py": "code"}
    for bad in (None, {}, "text", {"a.py": {"not": "text"}}, [{"content": "no path"}]):
        with pytest.raises(ValueError):
            clean_files(bad, "be")


@pytest.mark.parametrize("shape", [
    {"path": "frontend/index.html", "content": "<html>"},          # what Qwen returned for the FE task
    {"filename": "frontend/index.html", "code": "<html>"},
    [{"path": "frontend/index.html", "content": "<html>"}],
    {"frontend/index.html": {"content": "<html>"}}])               # what Qwen returned for the BE task
def test_common_wrong_file_shapes_are_accepted(shape):
    assert clean_files(shape, "fe") == {"frontend/index.html": "<html>"}


class StubLLM:
    def __init__(self, reply):
        self.reply = reply

    def complete(self, role, system, user):
        return LLMResult(json.dumps(self.reply), 1, 1)


def test_worker_delivers_only_the_file_it_owns():
    """A real DB dev also wrote backend/reading_list.py, which could overwrite the backend developer's file."""
    ctx = RunContext(CrewConfig(latency_scale=0),
                     StubLLM({"files": {"db/schema.sql": "CREATE TABLE t(x);", "backend/reading_list.py": "stray"}}))
    task = make_task(1, "db-schema", "db", "Database schema", "spec", [])
    upd = make_worker(ctx, "db", 2)({"task": task, "contract": {}})
    assert upd["artifacts"][task["id"]] == {"db/schema.sql": "CREATE TABLE t(x);"}
    assert "ignored files outside its role: backend/reading_list.py" in upd["audit"][-1]["summary"]


def test_a_worker_that_names_its_file_wrongly_delivers_nothing_and_qa_says_which_file_was_expected():
    ctx = RunContext(CrewConfig(latency_scale=0), StubLLM({"files": {"reading_list.py": "x = 1"}}))
    task = make_task(1, "be-api", "be", "Backend", "spec", [])
    upd = make_worker(ctx, "be", 2)({"task": task, "contract": {}})
    assert upd["artifacts"][task["id"]] == {}
    from crew.domain.checks import run_checks
    res = run_checks("be", [], {}, {"db/schema.sql": "CREATE TABLE reading_list_items(id);"})
    assert any("backend/reading_list.py was not produced" in r["detail"] for r in res)


def test_invented_topic_is_untestable_so_it_cannot_be_verified_vacuously():
    crit = _story_criteria({"criteria": [{"id": "x", "topic": "vibes", "text": "feels good", "testable": True},
                                         {"topic": "add", "text": "save", "testable": False}]}, [], [])
    assert [(c["id"], c["testable"]) for c in crit] == [("AC1", False), ("AC2", True)], \
        "testability comes from the domain pack, never from the model's own flag"


@pytest.mark.parametrize("bad", [{}, {"criteria": []}, {"criteria": ["AC1"]}, "nope"])
def test_malformed_story_is_unusable_output(bad):
    with pytest.raises(ValueError):
        _story_criteria(bad, [], [])


def test_pm_cannot_accept_what_qa_has_not_verified():
    class EagerPM(MockLLM):
        def _respond(self, role, p):
            return {"accepted": True, "reason": "looks great"} if role == "pm_accept" else super()._respond(role, p)
    ctx = RunContext(CrewConfig(latency_scale=0), EagerPM())
    state = {"story": {"version": 1, "criteria": [{"id": "AC1", "topic": "add", "text": "t", "testable": True}]},
             "tasks": {"v1-be": {"id": "v1-be", "story_version": 1, "status": "failed", "retry_count": 0,
                                 "criteria": [{"id": "AC1"}]}}}
    upd = make_pm_acceptance(ctx)(state)
    assert "status" not in upd and upd["escalation"]["kind"] == "acceptance_rejected"
    assert upd["escalation"]["failing_criteria"] == ["AC1"]
