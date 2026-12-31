"""Run one scenario on one architecture and return everything needed to explain it."""
from __future__ import annotations

import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import CrewConfig
from .graphs.flat import build_flat_graph
from .graphs.strategic import build_strategic_graph
from .llm import MockLLM
from .metrics import compute_metrics
from .runtime import BudgetExceeded, BoundaryViolation, RunContext
from .scenarios import SCENARIOS, Scenario

ARCHS = ("hierarchy", "flat-shared", "flat-lean")


@dataclass
class RunResult:
    scenario: str
    arch: str
    state: dict
    ctx: RunContext
    metrics: dict
    out_dir: Optional[Path] = None


LLM_KINDS = ("mock", "anthropic", "ollama")
DEFAULT_MODEL = CrewConfig().model


def make_llm(kind: str, scenario: Scenario, cfg: CrewConfig):
    if kind == "mock":
        return MockLLM(faults=scenario.faults, latency_scale=cfg.latency_scale)
    if kind == "anthropic":
        from .llm.anthropic_llm import AnthropicLLM
        return AnthropicLLM(model=cfg.model)
    if kind == "ollama":
        if cfg.model == DEFAULT_MODEL:
            raise RuntimeError("--llm ollama needs --model <name>; see `ollama list` for installed models.")
        from .llm.ollama_llm import OllamaLLM
        cfg.price_in_per_m = cfg.price_out_per_m = 0.0   # local inference: no per-token price
        return OllamaLLM(model=cfg.model)
    raise ValueError(f"unknown llm backend {kind!r}")


# Errors that mean "the model produced something the crew cannot use" (bad JSON, wrong shape, missing keys).
# Deterministic mock runs never hit these, so a failure there is a code bug and the test suite catches it.
MODEL_OUTPUT_ERRORS = (ValueError, KeyError, TypeError, AttributeError, IndexError)


def _where(exc: BaseException) -> str:
    tb = traceback.extract_tb(exc.__traceback__)
    return f"{Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else "?"


def run_crew(scenario: str | Scenario, arch: str = "hierarchy", cfg: CrewConfig | None = None,
             llm_kind: str = "mock", verbose: bool = False, request: str | None = None) -> RunResult:
    cfg = cfg or CrewConfig()
    sc = SCENARIOS[scenario] if isinstance(scenario, str) else scenario
    topology = "hierarchy" if arch == "hierarchy" else "flat"
    ctx = RunContext(cfg, make_llm(llm_kind, sc, cfg), topology=topology, verbose=verbose)
    graph = build_strategic_graph(ctx) if arch == "hierarchy" else build_flat_graph(ctx, shared_context=(arch == "flat-shared"))

    state, error = {}, ""
    t0 = time.perf_counter()
    try:
        for state in graph.stream({"request": request or sc.request, "tasks": {}, "artifacts": {}},
                                  {"recursion_limit": cfg.recursion_limit}, stream_mode="values"):
            pass
    except (BudgetExceeded, BoundaryViolation) as exc:
        error = f"{type(exc).__name__}: {exc}"
    except MODEL_OUTPUT_ERRORS as exc:
        error = f"ModelOutputError: the LLM returned unusable output ({type(exc).__name__}: {exc} at {_where(exc)})"
    wall = time.perf_counter() - t0
    metrics = compute_metrics(arch, sc.name, state, ctx, cfg, wall, error)
    return RunResult(sc.name, arch, state, ctx, metrics)
