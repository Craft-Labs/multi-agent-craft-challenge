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


def test_order_failure_explains_the_same_second_tie_problem():
    """A 30B model sorted on a second-resolution saved_at only; the bare 'got [a,b,c]' did not reveal why."""
    tied = ("import sqlite3\n"
            "def handle_request(conn, method, path, user_id, body=None):\n"
            "    if method == 'POST':\n"
            "        cur = conn.execute('INSERT INTO reading_list_items (user_id, url, title, saved_at) VALUES (?,?,?,?)',\n"
            "                           (user_id, body['url'], body['url'], '2026-01-01T00:00:00Z'))\n"
            "        return 201, {'id': cur.lastrowid, 'url': body['url'], 'title': body['url'], 'saved_at': 'x'}\n"
            "    rows = conn.execute('SELECT id, url, title, saved_at FROM reading_list_items WHERE user_id=? ORDER BY saved_at DESC', (user_id,)).fetchall()\n"
            "    return 200, {'items': [dict(id=r[0], url=r[1], title=r[2], saved_at=r[3]) for r in rows]}\n")
    res = {r["id"]: r["detail"] for r in C.run_checks("be", crit("order"), {T.BE_PATH: tied}, GOOD_DB)}
    assert "ORDER BY saved_at DESC, id DESC" in res["be.order"]


def test_swallowed_database_errors_are_traced_to_their_cause():
    """A 30B model wrapped its INSERT in try/except and returned 'Failed to save item'; the real cause stayed hidden."""
    swallowing = ("def handle_request(conn, method, path, user_id, body=None):\n"
                  "    if method == 'POST':\n"
                  "        try:\n"
                  "            conn.execute('INSERT INTO reading_list_items (user_id, url, title) VALUES (?, ?, ?)',\n"
                  "                         (user_id, body['url'], 'x'))\n"
                  "            conn.commit()\n"
                  "        except Exception:\n"
                  "            return 500, {'error': 'Failed to save item'}\n"
                  "    return 200, {'items': []}\n")
    res = {r["id"]: r["detail"] for r in C.run_checks("be", crit("add"), {T.BE_PATH: swallowing}, GOOD_DB)}
    assert "your code caught and hid this database error" in res["be.add"]
    assert "NOT NULL constraint failed: reading_list_items.saved_at" in res["be.add"]


def test_backend_exceptions_point_at_the_offending_line():
    """'UnboundLocalError: cursor' on every check gave the developer nothing to act on."""
    buggy = ("def handle_request(conn, method, path, user_id, body=None):\n"
             "    if method == 'POST':\n"
             "        cursor.execute('INSERT INTO reading_list_items VALUES (1)')\n"
             "        cursor = conn.cursor()\n"
             "    return 200, {'items': []}\n")
    res = {r["id"]: r["detail"] for r in C.run_checks("be", crit("add"), {T.BE_PATH: buggy}, GOOD_DB)}
    assert "UnboundLocalError" in res["be.add"] and "reading_list.py line 3: cursor.execute(" in res["be.add"]


def test_backend_failures_are_explained_in_developer_readable_terms():
    """A real 7B model returned {'message': ...} and raw tuples; the old harness reported 'KeyError: url'."""
    sloppy = ("def handle_request(conn, method, path, user_id, body=None):\n"
              "    if method == 'POST':\n        return 201, {'message': 'created'}\n"
              "    return 200, {'items': [(1, 'u', 'http://x', 't', 'now')]}\n")
    res = {r["id"]: r["detail"] for r in C.run_checks("be", crit("add", "order"), {T.BE_PATH: sloppy}, GOOD_DB)}
    assert "must be a dict with the keys id, url, title and saved_at" in res["be.add"] and "not a message" in res["be.add"]
    assert "convert DB rows to dicts" in res["be.order"]


def test_run_is_written_and_replayable(runner, tmp_path, capsys):
    d = write_run(runner("stuck"), tmp_path)
    report = (d / "qa_report.md").read_text(encoding="utf-8")
    assert "DEFERRED by PM" in report and "retries_exhausted" in report and "VERIFIED" in report
    assert (d / "src" / "backend" / "reading_list.py").exists()
    assert json.loads((d / "metrics.json").read_text())["success"] is True
    assert main(["replay", str(d)]) == 0
    assert "ESCALATE retries_exhausted" in capsys.readouterr().out
