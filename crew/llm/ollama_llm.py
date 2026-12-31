"""Local LLM via Ollama (http://127.0.0.1:11434). Same prompts and JSON contract as every other backend.

Notes for small local models:
* ``format: "json"`` makes Ollama constrain decoding to valid JSON; we still verify and retry once.
* ``num_ctx`` is raised because Ollama's default context (4096) silently truncates the longer prompts
  (the flat-shared baseline sends ~7k tokens by the end of a run).
* Requests bypass system/corporate proxy settings on purpose: Ollama is local, and a proxy that
  intercepts localhost would break it.
* Token counts come from Ollama's own usage fields (prompt_eval_count / eval_count), so they are real.
"""
import json
import os
import urllib.error
import urllib.request

from ..runtime import parse_json
from .base import LLMResult


def _normalize(host: str) -> str:
    host = host.strip().rstrip("/")
    return host if host.startswith("http") else f"http://{host}"


class OllamaLLM:
    def __init__(self, model: str, host: str | None = None, num_ctx: int = 16384, timeout: float = 900,
                 json_retries: int = 1, temperature: float = 0.0):
        self.model, self.num_ctx, self.timeout, self.json_retries = model, num_ctx, timeout, json_retries
        self.temperature = temperature
        self.base = _normalize(host or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(self, path: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        req = urllib.request.Request(self.base + path, headers={"Content-Type": "application/json"},
                                     data=json.dumps(payload).encode() if payload is not None else None)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            hint = f" (is the model installed? try `ollama list`)" if exc.code == 404 else ""
            raise RuntimeError(f"Ollama returned HTTP {exc.code}: {detail}{hint}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise RuntimeError(f"cannot reach Ollama at {self.base}: {exc}. Is `ollama serve` running?") from exc

    def installed_models(self) -> list[str]:
        return [m["name"] for m in self._request("/api/tags", timeout=5).get("models", [])]

    def complete(self, role: str, system: str, user: str, temperature: float | None = None) -> LLMResult:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        tin = tout = 0
        text = ""
        for _ in range(self.json_retries + 1):
            data = self._request("/api/chat", {
                "model": self.model, "messages": messages, "stream": False, "format": "json",
                "options": {"temperature": self.temperature if temperature is None else temperature,
                            "num_ctx": self.num_ctx}})
            text = data["message"]["content"]
            tin += data.get("prompt_eval_count", 0)
            tout += data.get("eval_count", 0)
            try:
                parse_json(text)
                break
            except ValueError:
                messages += [{"role": "assistant", "content": text},
                             {"role": "user", "content": "That was not valid JSON. Reply with ONE valid JSON object and nothing else."}]
        return LLMResult(text, tin, tout, estimated=False)
