"""Level 2 graph: Tech Lead <-> workers. A complete, independently runnable StateGraph.

        START -> lead_plan --(Send x N)--> db_worker | be_worker | fe_worker -> qa -> lead_review
                    |                                                    ^              |
                    | cannot decompose                                   +--- Send -----+ (rework, capped)
                    v                                                                    |
                   END <- lead_deliver <-------------------- all passed -----------------+
                   END <- lead_escalate <------------------- any exhausted ---------------+
"""
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from ..agents.lead import make_lead_deliver, make_lead_escalate, make_lead_plan, make_lead_review
from ..agents.qa import make_qa
from ..agents.workers import make_worker
from ..runtime import RunContext
from ..state import CrewState, active_tasks

LEVEL = 2
ROLES = ("db", "be", "fe")


def build_execution_graph(ctx: RunContext):
    def fan_out(state: CrewState, statuses: tuple):
        """One Send per runnable task: LangGraph runs them concurrently in the next super-step."""
        return [Send(f"{t['role']}_worker",
                     {"task": t, "contract": state["contract"], "previous_files": state["artifacts"].get(t["id"], {})})
                for t in active_tasks(state) if t["status"] in statuses]

    def after_plan(state: CrewState):
        if state.get("outcome") == "escalated":
            return END
        return fan_out(state, ("pending",))

    def after_review(state: CrewState):
        tasks = active_tasks(state)
        if any(t["status"] == "exhausted" for t in tasks):
            return "lead_escalate"
        if any(t["status"] == "needs_rework" for t in tasks):
            return fan_out(state, ("needs_rework",))
        if any(t["status"] == "submitted" for t in tasks):
            return "qa"
        return "lead_deliver"

    g = StateGraph(CrewState)
    g.add_node("lead_plan", make_lead_plan(ctx))
    for role in ROLES:
        g.add_node(f"{role}_worker", make_worker(ctx, role, LEVEL))
        g.add_edge(f"{role}_worker", "qa")
    g.add_node("qa", make_qa(ctx, LEVEL))
    g.add_node("lead_review", make_lead_review(ctx))
    g.add_node("lead_escalate", make_lead_escalate(ctx))
    g.add_node("lead_deliver", make_lead_deliver(ctx))

    g.add_edge(START, "lead_plan")
    g.add_conditional_edges("lead_plan", after_plan, [END, *[f"{r}_worker" for r in ROLES]])
    g.add_edge("qa", "lead_review")
    g.add_conditional_edges("lead_review", after_review,
                            ["lead_escalate", "qa", "lead_deliver", *[f"{r}_worker" for r in ROLES]])
    g.add_edge("lead_escalate", END)
    g.add_edge("lead_deliver", END)
    return g.compile()
