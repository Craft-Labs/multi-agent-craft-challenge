"""Run-wide knobs. Every loop in the system is bounded by one of these."""
from dataclasses import dataclass


@dataclass
class CrewConfig:
    # Loop guards ---------------------------------------------------------
    max_retries: int = 2          # QA-driven re-assignments allowed per task
    max_pm_rewrites: int = 2      # story rewrites the PM may do per run
    max_llm_calls: int = 80       # hard budget; BudgetExceeded aborts the run
    recursion_limit: int = 120    # LangGraph super-step ceiling (last resort)

    # Simulation ----------------------------------------------------------
    # Mock-LLM latency = scale * (0.6s + out_tokens/60 + in_tokens/8000).
    # 0 disables sleeping (unit tests); ~0.05 makes parallelism visible in a demo.
    latency_scale: float = 0.05

    # Pricing (USD per 1M tokens). Illustrative list prices - verify before quoting.
    price_in_per_m: float = 3.0
    price_out_per_m: float = 15.0
    model: str = "claude-sonnet-4-5"
