"""QA must actually discriminate: good artifacts pass, each seeded flaw is caught, baselines are comparable."""
import json

import pytest

from crew.cli import main
from crew.domain import checks as C
from crew.domain import templates as T
from crew.report import write_run


def crit(*topics):
    return [{"id": f"AC{i}", "topic": t, "text": t} for i, t in enumerate(topics, 1)]


GOOD_DB = {T.DB_PATH: T.db_schema()}


def failed(role, topics, files):
    return {r["id"] for r in C.run_checks(role, crit(*topics), files, GOOD_DB) if not r["passed"]}


def test_reference_artifacts_pass_every_check():
    assert not failed("db", ["add", "dedupe"], GOOD_DB)
    assert not failed("be", ["add", "dedupe", "order", "remove"], {T.BE_PATH: T.backend()})
    assert not failed("be", ["realtime"], {T.BE_PATH: T.backend(realtime=True)})
    assert not failed("fe", ["add", "remove", "ui"], {T.FE_PATH: T.frontend()})


@pytest.mark.parametrize("role,topics,files,expected", [
    ("db", ["dedupe"], {T.DB_PATH: T.db_schema(unique=False)}, {"db.unique"}),
    ("be", ["order"], {T.BE_PATH: T.backend("ASC")}, {"be.order"}),
    ("be", ["realtime"], {T.BE_PATH: T.backend()}, {"be.realtime"}),
    ("fe", ["ui"], {T.FE_PATH: "<html><script>let x=</script></html>"}, {"fe.structure"}),
    ("be", ["add"], {T.BE_PATH: "def broken(:"}, {"be.imports", "be.add", "be.validation"}),
    ("db", ["add"], {}, {"db.executes", "db.columns"}),
])
def test_each_seeded_flaw_is_caught(role, topics, files, expected):
    assert expected <= failed(role, topics, files)


def test_backend_is_blocked_not_failed_when_the_schema_is_broken():
    assert C.run_checks("be", crit("add"), {T.BE_PATH: T.backend()}, {T.DB_PATH: "CREATE TABL oops"}) is None


def test_all_architectures_deliver_every_scenario(runner):
    for scenario in ("happy", "vague", "stuck"):
        for arch in ("hierarchy", "flat-shared", "flat-lean"):
            assert runner(scenario, arch).metrics["success"], (scenario, arch)


def test_measured_cost_ordering(runner):
    """Documents the finding (mock LLM): hierarchy pays a coordination tax over a tuned flat supervisor,
    but a naive shared-transcript flat supervisor is far costlier. If this ever flips, re-read the article."""
    for s in ("happy", "vague", "stuck"):
        h, fs, fl = (runner(s, a).metrics for a in ("hierarchy", "flat-shared", "flat-lean"))
        assert fl["llm_calls"] < h["llm_calls"]
        assert fl["total_tokens"] < h["total_tokens"] < fs["total_tokens"]
        assert h["cross_agent_escalations"] == h["escalations"] and fl["cross_agent_escalations"] == 0


def test_run_is_written_and_replayable(runner, tmp_path, capsys):
    d = write_run(runner("stuck"), tmp_path)
    report = (d / "qa_report.md").read_text(encoding="utf-8")
    assert "DEFERRED by PM" in report and "retries_exhausted" in report and "VERIFIED" in report
    assert (d / "src" / "backend" / "reading_list.py").exists()
    assert json.loads((d / "metrics.json").read_text())["success"] is True
    assert main(["replay", str(d)]) == 0
    assert "ESCALATE retries_exhausted" in capsys.readouterr().out
