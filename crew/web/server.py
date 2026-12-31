"""Tiny local web server (stdlib only) for the human-PM chat.

Binds to 127.0.0.1 and rejects foreign Host headers: this process executes model-generated code
during QA, so it must not be reachable from the network or from a DNS-rebinding page.
"""
from __future__ import annotations

import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..domain import TOPIC_TEXT, TOPICS, UNTESTABLE
from ..llm import MockLLM
from ..runner import DEFAULT_MODEL, LLM_KINDS
from ..scenarios import SCENARIOS
from .session import FAULTS, ChatSession

STATIC = Path(__file__).with_name("static")
MAX_BODY = 64 * 1024


def presets() -> list[dict]:
    out = []
    for sc in SCENARIOS.values():
        crit = MockLLM()._respond("pm_intake", {"request": sc.request})["criteria"]
        out.append({"name": sc.name, "title": sc.title, "shows": sc.shows, "request": sc.request,
                    "topics": [c["topic"] for c in crit], "faults": sc.faults})
    return out


def ollama_models() -> list[str]:
    """Installed Ollama models, or [] if the server is not reachable (never raises)."""
    try:
        from ..llm.ollama_llm import OllamaLLM
        return OllamaLLM(model="").installed_models()
    except Exception:
        return []


class Handler(BaseHTTPRequestHandler):
    server_version = "CrewChat/1"

    def log_message(self, *args):  # keep the console for the user's own output
        pass

    # -- helpers -----------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in ("127.0.0.1", "localhost", "::1")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("request too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def _session(self, sid: str):
        return self.server.sessions.get(sid)

    # -- routes ------------------------------------------------------------
    def do_GET(self):
        if not self._host_ok():
            return self._json({"error": "forbidden host"}, 403)
        path, _, query = self.path.partition("?")
        if path in ("/", "/index.html"):
            return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/config":
            return self._json({
                "topics": [{"id": t, "text": TOPIC_TEXT[t], "testable": t not in UNTESTABLE} for t in TOPICS],
                "faults": [{"id": k, "label": v} for k, v in FAULTS.items()],
                "presets": presets(), "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
                "anthropic_model": DEFAULT_MODEL,
                "ollama": ollama_models(),
                "defaults": {"latency": 0.25, "max_retries": 2, "max_rewrites": 2}})
        m = re.fullmatch(r"/api/sessions/(\w+)(?:/(files))?", path)
        if m and (s := self._session(m.group(1))):
            if m.group(2) == "files":
                return self._json({"files": s.files()})
            since = int(dict(p.split("=", 1) for p in query.split("&") if "=" in p).get("since", 0))
            return self._json(s.poll(since))
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._host_ok():
            return self._json({"error": "forbidden host"}, 403)
        try:
            body = self._body()
            if self.path == "/api/sessions":
                return self._create(body)
            m = re.fullmatch(r"/api/sessions/(\w+)/answer", self.path)
            if m and (s := self._session(m.group(1))):
                s.answer(body)
                return self._json({"ok": True})
            self._json({"error": "not found"}, 404)
        except (ValueError, KeyError, json.JSONDecodeError, RuntimeError) as exc:
            self._json({"error": str(exc)}, 400)

    def _create(self, b: dict) -> None:
        request = str(b.get("request", "")).strip()
        if not request or len(request) > 2000:
            raise ValueError("write a feature request (max 2000 characters)")
        rows = [{"topic": r.get("topic"), "text": str(r.get("text", ""))[:300]} for r in b.get("criteria", [])][:12]
        faults = {k: True for k in b.get("faults", []) if k in FAULTS}
        llm = b.get("llm", "mock")
        if llm not in LLM_KINDS:
            raise ValueError("unknown llm backend")
        model = str(b.get("model", "")).strip()[:120] or None
        latency = min(max(float(b.get("latency", 0.4)), 0.0), 2.0)
        s = ChatSession(request, rows, faults, llm, latency, model=model,
                        max_retries=min(max(int(b.get("max_retries", 2)), 0), 5),
                        max_rewrites=min(max(int(b.get("max_rewrites", 2)), 0), 5)).start()
        self.server.sessions[s.id] = s
        self._json({"id": s.id})


class _Server(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR lets a second server silently share the port (requests then reach either one).
    allow_reuse_address = False


def make_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    srv = _Server((host, port), Handler)
    srv.daemon_threads = True
    srv.sessions = {}
    return srv


def serve(port: int = 8765, open_browser: bool = True) -> None:
    try:
        srv = make_server(port=port)
    except OSError as exc:
        raise SystemExit(f"cannot listen on 127.0.0.1:{port} ({exc.strerror}). Is another crew chat already running? "
                         f"Stop it, or pick another port with --port {port + 1}.")
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"Crew chat running at {url}   (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        srv.server_close()
