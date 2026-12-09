"""
evaluator.py — Evaluator node, conditional router, and self-healing recovery node.
"""

from typing import Any, Dict, Literal

from langchain_core.messages import AIMessage, SystemMessage
from langgraph.graph import END

from python_backend.engine.state import AgentState

# How many consecutive failing tool rounds before we inject recovery guidance.
MAX_TOOL_FAILURES = 2
# How many recovery strikes before we stop trying and end the turn.
MAX_RECOVERY_STRIKES = 2


def should_continue(state: AgentState) -> Literal["tools", "recovery", "__end__"]:
    """
    Conditional edge router evaluating the current state:
    - If AIMessage has tool_calls and tools are not repeatedly failing -> 'tools'
    - If tool calls keep failing -> 'recovery' (bounded)
    - Otherwise -> END
    """
    messages = state.get("messages", [])
    if not messages:
        return END

    last_msg = messages[-1]
    iteration = state.get("iteration", 0)

    # Prevent infinite loops (hard limit at 10 iterations)
    if iteration > 10:
        return END

    if isinstance(last_msg, AIMessage) and getattr(last_msg, "tool_calls", None):
        failures = state.get("tool_failures", 0) or 0
        recovery_count = state.get("recovery_count", 0) or 0

        if failures >= MAX_TOOL_FAILURES:
            if recovery_count >= MAX_RECOVERY_STRIKES:
                return END
            return "recovery"
        return "tools"

    return END


async def evaluator_node(state: AgentState) -> Dict[str, Any]:
    """
    Reserved hook for scoring/quality evaluation.

    Currently a no-op; the router and recovery node carry the self-healing logic.
    Kept registered so future evaluation metrics can slot in without a graph change.
    """
    return {}


async def recovery_node(state: AgentState) -> Dict[str, Any]:
    """
    Self-healing recovery node triggered when tools fail repeatedly.
    Injects reflection advice to break execution deadlocks.
    """
    recovery_count = (state.get("recovery_count", 0) or 0) + 1
    reflection_msg = SystemMessage(
        content=(
            f"[SELF-HEALING RECOVERY STRIKE {recovery_count}] "
            "Previous tool execution attempts encountered repeating issues. "
            "Re-evaluate your parameters or select an alternative tool. "
            "Do not repeat the same failing call."
        )
    )
    return {
        "messages": [reflection_msg],
        "recovery_count": recovery_count,
        "tool_failures": 0,
    }
