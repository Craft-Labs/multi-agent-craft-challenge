"""Level 1 graph: PM <-> Tech Lead. The whole execution level is a single node here.

   START -> pm_intake -> execution_level (compiled Level-2 graph used as a node)
                              |
              delivered ------+------ escalated
                  v                       v
            pm_acceptance --rejected--> pm_handle_escalation --(rewrite)--> execution_level
                  | accepted                  | rewrite budget spent
                  v                           v
                 END                         END (status=failed, reported to the user)
"""
from langgraph.graph import END, START, StateGraph

from ..agents.pm import make_pm_acceptance, make_pm_handle_escalation, make_pm_intake
from ..runtime import RunContext
from ..state import CrewState
from .execution import build_execution_graph


def build_strategic_graph(ctx: RunContext, execution_graph=None):
    execution_graph = execution_graph or build_execution_graph(ctx)

    def after_execution(state: CrewState):
        return "pm_handle_escalation" if state.get("outcome") == "escalated" else "pm_acceptance"

    def after_acceptance(state: CrewState):
        return END if state.get("status") == "accepted" else "pm_handle_escalation"

    def after_handle(state: CrewState):
        return END if state.get("status") == "failed" else "execution_level"

    g = StateGraph(CrewState)
    g.add_node("pm_intake", make_pm_intake(ctx))
    g.add_node("execution_level", execution_graph)      # nested subgraph, shared typed state
    g.add_node("pm_acceptance", make_pm_acceptance(ctx))
    g.add_node("pm_handle_escalation", make_pm_handle_escalation(ctx))

    g.add_edge(START, "pm_intake")
    g.add_edge("pm_intake", "execution_level")
    g.add_conditional_edges("execution_level", after_execution, ["pm_handle_escalation", "pm_acceptance"])
    g.add_conditional_edges("pm_acceptance", after_acceptance, [END, "pm_handle_escalation"])
    g.add_conditional_edges("pm_handle_escalation", after_handle, [END, "execution_level"])
    return g.compile()
