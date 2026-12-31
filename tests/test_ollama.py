"""Ollama backend, tested against a fake Ollama server (no real model needed)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from crew.config import CrewConfig
from crew.llm import MockLLM
from crew.llm.ollama_llm import OllamaLLM
from crew.runner import make_llm, run_crew
from crew.scenarios import SCENARIOS


class FakeOllama:
    """Speaks just enough of the Ollama API. Replies come from the mock crew logic, so the whole
    hierarchy can run over real HTTP. `garbage_first` makes the first reply invalid JSON."""

    def __init__(self, faults=None, garbage_first=False):
        self.mock, self.garbage_first = MockLLM(faults=faults or {}), garbage_first
        self.requests = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._reply({"models": [{"name": "fake-model:latest"}]} if self.path == "/api/tags" else {}, 200)

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(req)
                if req["model"] != "fake-model":
                    return self._reply({"error": "model not found"}, 404)
                if fake.garbage_first and len(fake.requests) == 1:
                    return self._reply({"message": {"content": "Sure! here you go"}, "prompt_eval_count": 7, "eval_count": 3})
                payload = json.loads(req["messages"][1]["content"])
                out = json.dumps(fake.mock._respond(payload["role"], payload))
                self._reply({"message": {"content": out}, "prompt_eval_count": 100, "eval_count": 50})

        self.server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake(monkeypatch):
    f = FakeOllama()
    monkeypatch.setenv("OLLAMA_HOST", f.url)
    yield f
    f.close()


def test_adapter_requests_json_mode_big_context_and_reports_real_tokens(fake):
    res = OllamaLLM("fake-model").complete("pm_intake", "sys", json.dumps({"role": "pm_intake", "request": "save articles"}))
    sent = fake.requests[0]
    assert sent["format"] == "json" and sent["stream"] is False
    assert sent["options"]["temperature"] == 0 and sent["options"]["num_ctx"] >= 8192
    assert (res.input_tokens, res.output_tokens, res.estimated) == (100, 50, False)


def test_invalid_json_is_retried_once_with_a_nudge_and_tokens_are_summed(monkeypatch):
    f = FakeOllama(garbage_first=True)
    monkeypatch.setenv("OLLAMA_HOST", f.url)
    try:
        res = OllamaLLM("fake-model").complete("pm_intake", "sys", json.dumps({"role": "pm_intake", "request": "save articles"}))
    finally:
        f.close()
    assert len(f.requests) == 2 and "not valid JSON" in f.requests[1]["messages"][-1]["content"]
    assert json.loads(res.text)["criteria"] and res.input_tokens == 107 and res.output_tokens == 53


def test_helpful_errors(fake, monkeypatch):
    assert OllamaLLM("x").installed_models() == ["fake-model:latest"]
    with pytest.raises(RuntimeError, match="ollama list"):
        OllamaLLM("not-installed").complete("r", "s", "{}")
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:1")
    with pytest.raises(RuntimeError, match="cannot reach Ollama"):
        OllamaLLM("fake-model", timeout=2).complete("r", "s", "{}")


def test_ollama_requires_an_explicit_model():
    with pytest.raises(RuntimeError, match="--model"):
        make_llm("ollama", SCENARIOS["happy"], CrewConfig())


def test_chat_session_reports_the_ollama_model_it_runs_on(fake):
    from crew.web.session import ChatSession
    s = ChatSession("save articles", [{"topic": "add"}], {}, llm_kind="ollama", latency=0, out_dir=None, model="fake-model")
    assert s.poll()["backend"] == {"kind": "ollama", "model": "fake-model"}


def test_whole_hierarchy_runs_over_the_ollama_http_path(monkeypatch):
    f = FakeOllama(faults=SCENARIOS["happy"].faults)
    monkeypatch.setenv("OLLAMA_HOST", f.url)
    try:
        r = run_crew("happy", "hierarchy", CrewConfig(latency_scale=0, model="fake-model"), llm_kind="ollama")
    finally:
        f.close()
    m = r.metrics
    assert m["success"] and m["retries"] == 2
    assert not m["tokens_estimated"] and m["cost_usd"] == 0.0, "real usage counts, zero price for local inference"
    assert m["input_tokens"] == 100 * m["llm_calls"]


def test_unusable_model_output_aborts_cleanly_instead_of_crashing(monkeypatch):
    f = FakeOllama(garbage_first=True)
    monkeypatch.setenv("OLLAMA_HOST", f.url)

    class Stubborn(OllamaLLM):          # model that never produces JSON
        def complete(self, role, system, user):
            res = super().complete(role, system, user)
            res.text = "not json at all"
            return res
    monkeypatch.setattr("crew.llm.ollama_llm.OllamaLLM", Stubborn)
    try:
        r = run_crew("happy", "hierarchy", CrewConfig(latency_scale=0, model="fake-model"), llm_kind="ollama")
    finally:
        f.close()
    assert r.metrics["status"] == "aborted" and "ModelOutputError" in r.metrics["error"]
