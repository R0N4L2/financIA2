from __future__ import annotations

from typing import Any, TypedDict


class FinancIAState(TypedDict, total=False):
    task: str
    symbol: str
    market_context: dict[str, Any]
    quant_result: dict[str, Any]
    research_context: list[dict[str, Any]]
    risk_result: dict[str, Any]
    final_report: str


def build_graph():
    """Create a minimal LangGraph skeleton. Agents are intentionally not auto-wired to execution."""
    try:
        from langgraph.graph import END, StateGraph
    except ImportError as exc:
        raise RuntimeError("Install agents extra: pip install -e '.[agents]'") from exc

    def validate_request(state: FinancIAState) -> FinancIAState:
        if not state.get("task"):
            raise ValueError("task is required")
        return state

    graph = StateGraph(FinancIAState)
    graph.add_node("validate_request", validate_request)
    graph.set_entry_point("validate_request")
    graph.add_edge("validate_request", END)
    return graph.compile()
