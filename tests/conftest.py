import functools

import pytest

from crew.config import CrewConfig
from crew.runner import run_crew


@functools.lru_cache(maxsize=None)
def run(scenario: str, arch: str = "hierarchy", latency: float = 0.0, retries: int = 2, rewrites: int = 2,
        budget: int = 80):
    cfg = CrewConfig(latency_scale=latency, max_retries=retries, max_pm_rewrites=rewrites, max_llm_calls=budget)
    return run_crew(scenario, arch, cfg)


@pytest.fixture
def runner():
    return run
