"""
ws.py — Real-time WebSocket streaming route for CogniTree client UI.
"""

import asyncio
import json
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from langchain_core.messages import HumanMessage

from python_backend.engine.graph import stream_graph_execution
from python_backend.logger import setup_logger

router = APIRouter()
logger = setup_logger("cognitree.server.ws")


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    Main WebSocket endpoint supporting real-time prompt receiving, LLM token streaming,
    tool execution status updates, and decision tree state checkpointing.

    Client -> server message (chat):
        {
          "type": "chat",
          "prompt": "...",
          "thread_id": "...",                # conversation/thread to continue
          "branch_from": {                   # optional: time-travel branch
             "thread_id": "...",             # source thread
             "checkpoint_id": "..."          # source checkpoint (from a prior "done")
          }
        }

    Server -> client events: token, tool_start, tool_done, done, error.
    The ``done`` event carries the final ``checkpoint_id`` so the UI can branch
    from exactly that state later.
    """
    await websocket.accept()
    connection_default_thread = f"ws-{uuid.uuid4()}"
    logger.info("Client connected to WebSocket /ws")

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                await websocket.send_text(json.dumps({"type": "error", "message": "Invalid JSON payload."}))
                continue

            msg_type = payload.get("type", "chat")

            if msg_type == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
                continue

            if msg_type != "chat":
                await websocket.send_text(
                    json.dumps({"type": "error", "message": f"Unsupported message type: {msg_type}"})
                )
                continue

            prompt = str(payload.get("prompt") or "").strip()
            if not prompt:
                await websocket.send_text(json.dumps({"type": "error", "message": "Empty prompt."}))
                continue

            thread_id = payload.get("thread_id") or connection_default_thread
            branch = payload.get("branch_from") or {}
            source_thread_id = branch.get("thread_id") or payload.get("source_thread_id")
            checkpoint_id = branch.get("checkpoint_id") or payload.get("checkpoint_id")

            queue: asyncio.Queue = asyncio.Queue()
            delta_state = {"messages": [HumanMessage(content=prompt)]}

            execution_task = asyncio.create_task(
                stream_graph_execution(
                    delta_state=delta_state,
                    queue=queue,
                    thread_id=thread_id,
                    checkpoint_id=checkpoint_id if source_thread_id else None,
                    source_thread_id=source_thread_id,
                )
            )

            try:
                while True:
                    event_type, event_payload = await queue.get()
                    if event_type == "__end__":
                        break

                    if event_type == "token":
                        response_event = {"type": "token", "content": event_payload}
                    elif event_type == "done":
                        response_event = {"type": "done", "status": "complete", **(event_payload or {})}
                    elif event_type == "error":
                        response_event = {"type": "error", "message": event_payload}
                    else:
                        response_event = {"type": event_type, "payload": event_payload}

                    await websocket.send_text(json.dumps(response_event, default=str))
            finally:
                await execution_task

    except WebSocketDisconnect:
        logger.info("Client disconnected from WebSocket /ws")
    except Exception as exc:
        logger.error("WebSocket exception: %s", str(exc), exc_info=True)
        try:
            await websocket.send_text(json.dumps({"type": "error", "message": str(exc)}))
        except Exception:
            pass
