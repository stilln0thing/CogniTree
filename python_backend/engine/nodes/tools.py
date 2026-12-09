"""
tools.py — Dynamic tool execution node.
"""

import asyncio
import json
from typing import Any, Dict, Optional

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

from python_backend.engine.state import AgentState
from python_backend.logger import setup_logger
from python_backend.tools.registry import execute_tool_by_name

logger = setup_logger("cognitree.engine.nodes.tools")

_ERROR_PREFIXES = (
    "error",
    "access denied",
    "ast security check failed",
    "execution error",
    "invalid path",
)
_ERROR_MARKERS = ("traceback (most recent call last)",)


def _is_error_result(text: str) -> bool:
    lowered = (text or "").lstrip().lower()
    return lowered.startswith(_ERROR_PREFIXES) or any(marker in lowered for marker in _ERROR_MARKERS)


async def tools_node(state: AgentState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Executes requested tool calls dynamically using registered tools.

    Tools are synchronous (blocking subprocess/network/file IO), so each call is
    dispatched to a worker thread with ``asyncio.to_thread``. This keeps the
    FastAPI event loop responsive while tools run.
    """
    messages = state.get("messages", [])
    if not messages:
        return {}

    last_msg = messages[-1]
    if not isinstance(last_msg, AIMessage) or not getattr(last_msg, "tool_calls", None):
        logger.info("tools_node called but no tool_calls requested in last message.")
        return {}

    queue = None
    if config:
        configurable = getattr(config, "configurable", None) or (
            config.get("configurable") if isinstance(config, dict) else None
        )
        if configurable and isinstance(configurable, dict):
            queue = configurable.get("queue")

    can_enqueue = queue is not None and hasattr(queue, "put") and callable(queue.put)

    tool_results = []
    failures = 0
    successes = 0
    logger.info("Executing %d tool call(s) in tools_node.", len(last_msg.tool_calls))

    for tool_call in last_msg.tool_calls:
        tool_name = tool_call.get("name")
        tool_args = tool_call.get("args", {})
        call_id = tool_call.get("id", "call_default")

        logger.info("Dispatching tool '%s' with arguments: %s", tool_name, json.dumps(tool_args, default=str))
        if can_enqueue:
            await queue.put(("tool_start", {"name": tool_name, "args": tool_args, "call_id": call_id}))

        result_output = await asyncio.to_thread(execute_tool_by_name, tool_name, tool_args)
        is_error = _is_error_result(result_output)
        if is_error:
            failures += 1
        else:
            successes += 1

        logger.info(
            "Tool '%s' completed. is_error=%s result_size=%d chars.",
            tool_name,
            is_error,
            len(result_output),
        )

        if can_enqueue:
            await queue.put(
                ("tool_done", {"name": tool_name, "result": result_output, "call_id": call_id, "error": is_error})
            )

        tool_results.append(
            ToolMessage(content=result_output, name=tool_name, tool_call_id=call_id)
        )

    # Track consecutive failing rounds so the router can trigger recovery.
    previous = state.get("tool_failures", 0) or 0
    if failures and not successes:
        tool_failures = previous + 1
    elif successes:
        tool_failures = 0
    else:
        tool_failures = previous

    logger.info("tools_node finished: successes=%d failures=%d consecutive_failures=%d", successes, failures, tool_failures)
    return {"messages": tool_results, "tool_failures": tool_failures}
