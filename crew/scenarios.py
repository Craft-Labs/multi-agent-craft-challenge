"""Demo scenarios. Each is a raw feature request plus *simulated LLM mistakes* (faults).

Faults are only honoured by the mock LLM; they exist so each control-flow path is exercised by
real QA failures on real generated code, not by hard-coded verdicts.
"""
from dataclasses import dataclass, field


@dataclass
class Scenario:
    name: str
    title: str
    request: str
    faults: dict = field(default_factory=dict)
    shows: str = ""


SCENARIOS = {
    "happy": Scenario(
        "happy", "Parallel fan-out + QA retry loop",
        "Let logged-in users save articles to a reading list, view their list (newest first), "
        "remove items, and never store duplicates.",
        {"db_missing_unique": True, "be_order_asc": True},
        "DB and BE first attempts contain real bugs; QA catches them, Tech Lead re-assigns with feedback, "
        "both retries run in parallel and pass.",
    ),
    "vague": Scenario(
        "vague", "Escalation: Tech Lead cannot decompose the story",
        "Make saving articles for later feel effortless and delightful for our readers.",
        {},
        "The PM's first story has an unmeasurable criterion. The Tech Lead refuses to plan it and escalates; "
        "the PM rewrites it into testable criteria.",
    ),
    "stuck": Scenario(
        "stuck", "Escalation: retries exhausted -> PM descopes",
        "Let logged-in users save articles to a reading list, view their list (newest first), remove items, "
        "never store duplicates, and update instantly on all their devices.",
        {"be_realtime_unfixable": True},
        "The backend developer can never satisfy the push-update criterion. The loop guard stops retries at "
        "the cap, the Tech Lead escalates with evidence, and the PM defers that criterion and ships the rest.",
    ),
}
