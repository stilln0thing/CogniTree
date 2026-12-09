"""
graph.py — Multi-node LangGraph compilation and execution streaming.
"""

import asyncio
from typing import Any, Dict, List, Optional

from langchain_core.messages import BaseMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from python_backend.engine.nodes.agent import agent_node
from python_backend.engine.nodes.evaluator import evaluator_node, recovery_node, should_continue
from python_backend.engine.nodes.planner import planner_node
from python_backend.engine.nodes.tools import tools_node
from python_backend.engine.state import AgentState
from python_backend.logger import setup_logger

logger = setup_logger("cognitree.engine.graph")


def build_graph(checkpointer: Optional[Any] = None) -> Any:
    """
    Constructs and compiles the multi-node StateGraph:
    planner -> agent -> should_continue -> (tools -> agent | recovery -> agent | END)
    """
    logger.info("Initializing multi-node StateGraph workflow compilation.")
    workflow = StateGraph(AgentState)

    workflow.add_node("planner", planner_node)
    workflow.add_node("agent", agent_node)
    workflow.add_node("tools", tools_node)
    workflow.add_node("evaluator", evaluator_node)
    workflow.add_node("recovery", recovery_node)

    workflow.set_entry_point("planner")
    workflow.add_edge("planner", "agent")

    workflow.add_conditional_edges(
        "agent",
        should_continue,
        {
            "tools": "tools",
            "recovery": "recovery",
            END: END,
        },
    )
    workflow.add_edge("tools", "agent")
    workflow.add_edge("recovery", "agent")

    compiled = workflow.compile(checkpointer=checkpointer)
    logger.info("Multi-node StateGraph workflow compiled successfully.")
    return compiled


# Fallback in-process graph so imports (tests, examples) work without a server.
compiled_graph = build_graph(checkpointer=MemorySaver())


def set_compiled_graph(graph: Any) -> None:
    """Updates active compiled graph instance."""
    global compiled_graph
    compiled_graph = graph
    logger.info("Updated active compiled graph instance with new checkpointer.")


def get_compiled_graph() -> Any:
    """Returns active compiled graph instance."""
    return compiled_graph


def _checkpoint_id_from_snapshot(snapshot: Any) -> Optional[str]:
    try:
        return snapshot.config["configurable"].get("checkpoint_id")
    except Exception:
        return None


async def seed_thread_from_checkpoint(
    source_thread_id: str,
    checkpoint_id: str,
    target_thread_id: str,
) -> bool:
    """
    Copy the state at ``checkpoint_id`` in ``source_thread_id`` into a brand-new
    ``target_thread_id``. This is what powers time-travel branching: the new
    thread starts with the exact conversation/plan state of the chosen turn.

    Returns True when state was copied, False when the source was missing/empty.
    """
    graph = get_compiled_graph()
    if not source_thread_id or not checkpoint_id or not target_thread_id:
        return False

    source_config = {"configurable": {"thread_id": source_thread_id, "checkpoint_id": checkpoint_id}}
    try:
        snapshot = await graph.aget_state(source_config)
    except Exception as exc:
        logger.error("Could not read source checkpoint %s/%s: %s", source_thread_id, checkpoint_id, exc)
        return False

    values = getattr(snapshot, "values", None) or {}
    if not values.get("messages"):
        logger.warning("Branch requested from empty checkpoint %s/%s", source_thread_id, checkpoint_id)
        return False

    target_config = {"configurable": {"thread_id": target_thread_id}}
    try:
        existing = await graph.aget_state(target_config)
        if getattr(existing, "values", None) and existing.values.get("messages"):
            logger.info("Target branch thread '%s' already exists; keeping its state.", target_thread_id)
            return True
    except Exception:
        pass

    copy_keys = {
        "messages",
        "plan",
        "attached_files",
        "iteration",
        "recovery_count",
        "tool_failures",
        "warned_signatures",
    }
    payload = {k: v for k, v in values.items() if k in copy_keys}
    try:
        await graph.aupdate_state(target_config, payload)
    except Exception as exc:
        logger.error("Could not seed branch thread '%s': %s", target_thread_id, exc)
        return False

    logger.info(
        "Seeded branch thread '%s' from checkpoint %s/%s (messages=%d).",
        target_thread_id,
        source_thread_id,
        checkpoint_id,
        len(payload.get("messages", [])),
    )
    return True


async def stream_graph_execution(
    delta_state: Dict[str, Any],
    queue: asyncio.Queue,
    thread_id: Optional[str] = None,
    checkpoint_id: Optional[str] = None,
    source_thread_id: Optional[str] = None,
) -> List[BaseMessage]:
    """
    Executes the multi-node graph with stateful checkpoints and logging.

    If ``source_thread_id`` + ``checkpoint_id`` are supplied, the target
    ``thread_id`` is first seeded from that checkpoint (branching).
    """
    thread_id = thread_id or "default_thread"
    logger.info(
        "Beginning graph execution for thread_id='%s', branch_from='%s/%s'",
        thread_id,
        source_thread_id,
        checkpoint_id,
    )

    if source_thread_id and checkpoint_id:
        seeded = await seed_thread_from_checkpoint(source_thread_id, checkpoint_id, thread_id)
        if not seeded:
            message = (
                "Could not restore the selected checkpoint. "
                "The branch was not started; please pick another node."
            )
            logger.error(message)
            await queue.put(("error", message))
            await queue.put(("__end__", None))
            return delta_state.get("messages", [])

    configurable: Dict[str, Any] = {"queue": queue, "thread_id": thread_id}
    config: Dict[str, Any] = {"configurable": configurable}

    try:
        graph = get_compiled_graph()
        final_state = await graph.ainvoke(delta_state, config=config)
        messages = final_state.get("messages", [])

        checkpoint_id_out = None
        try:
            snapshot = await graph.aget_state(config)
            checkpoint_id_out = _checkpoint_id_from_snapshot(snapshot)
        except Exception as exc:
            logger.debug("Could not read final checkpoint id: %s", exc)

        logger.info(
            "Graph execution completed successfully. Output messages count: %d, checkpoint_id=%s",
            len(messages),
            checkpoint_id_out,
        )
        await queue.put(
            ("done", {"messages": messages, "checkpoint_id": checkpoint_id_out, "thread_id": thread_id})
        )
        return messages
    except Exception as exc:
        logger.error("Graph execution encountered failure: %s", str(exc), exc_info=True)
        await queue.put(("error", str(exc)))
        return delta_state.get("messages", [])
    finally:
        await queue.put(("__end__", None))
