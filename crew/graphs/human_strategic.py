"""Level 1 graph with a human PM. Same shape as strategic.py; the PM nodes wait for a person.

   START -> pm_intake -> execution_level -> pm_review --accepted/failed--> END
                              ^                 |
                              +-----revise------+
"""
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from ..agents.human_pm import make_human_intake, make_human_review
from ..runtime import RunContext
from ..state import CrewState
from .execution import build_execution_graph


def build_human_strategic_graph(ctx: RunContext, checkpointer=None):
    def after_review(state: CrewState):
        return END if state.get("status") in ("accepted", "failed") else "execution_level"

    g = StateGraph(CrewState)
    g.add_node("pm_intake", make_human_intake(ctx))
    g.add_node("execution_level", build_execution_graph(ctx))
    g.add_node("pm_review", make_human_review(ctx))
    g.add_edge(START, "pm_intake")
    g.add_edge("pm_intake", "execution_level")
    g.add_edge("execution_level", "pm_review")
    g.add_conditional_edges("pm_review", after_review, [END, "execution_level"])
    return g.compile(checkpointer=checkpointer or InMemorySaver())  # interrupt() needs a checkpointer
