"""
planner.py — Task decomposition planner node.

The planner is intentionally a deterministic heuristic (see decisions.md): the
main agent already reasons and selects tools, so a second LLM call for planning
would add latency and cost for little gain today. The generated plan is passed to
the agent through the system prompt.
"""

from typing import Any, Dict

from langchain_core.messages import HumanMessage

from python_backend.engine.state import AgentState

PLANNER_SYSTEM_PROMPT = """You are an expert AI execution planner.
Given a user query, analyze if it requires multi-step tool execution.
If so, break down the execution into 2-4 concise, ordered steps.
If the query is a simple question or chat, return an empty plan.
Format your output as a numbered list of steps or simple bullets.
"""

ACTION_KEYWORDS = (
    "search",
    "write",
    "read",
    "run",
    "execute",
    "calculate",
    "find",
    "create",
    "build",
    "analyze",
    "research",
)


async def planner_node(state: AgentState) -> Dict[str, Any]:
    """
    Analyzes the latest user message and initializes execution plan if needed.

    Also resets per-turn counters (iteration/recovery/failures) so a new user
    turn never inherits a previous turn's recovery state.
    """
    messages = state.get("messages", [])
    if not messages:
        return {}

    latest_message = messages[-1]
    if not isinstance(latest_message, HumanMessage):
        return {}

    user_text = latest_message.content or ""
    reset = {"iteration": 0, "recovery_count": 0, "tool_failures": 0}

    # For short simple prompts, skip planning overhead
    if len(user_text.split()) < 8 and not any(kw in user_text.lower() for kw in ACTION_KEYWORDS):
        return {"plan": [], **reset}

    plan_steps = [
        f"1. Understand and analyze request: '{user_text[:60]}...'",
        "2. Execute relevant tools if required.",
        "3. Synthesize findings into clear final output.",
    ]

    return {"plan": plan_steps, **reset}
