"""End-to-end graph tests using a fake streaming LLM (no Ollama/OpenAI needed)."""

import asyncio
import json
import types

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver

import python_backend.engine.nodes.agent as agent_mod
from python_backend.engine.graph import (
    build_graph,
    seed_thread_from_checkpoint,
    set_compiled_graph,
)
from python_backend.engine.nodes.evaluator import recovery_node, should_continue


# ── Fake OpenAI-compatible streaming client ──────────────────────────────────

class _Usage:
    prompt_tokens = 10
    completion_tokens = 5


class _Delta:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class _Chunk:
    def __init__(self, content=None, tool_calls=None, usage=None):
        self.usage = usage
        has_delta = content is not None or tool_calls is not None
        self.choices = [types.SimpleNamespace(delta=_Delta(content, tool_calls))] if has_delta else []


class _Stream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        self._iter = iter(self._chunks)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class _Completions:
    def __init__(self, owner):
        self._owner = owner

    async def create(self, **kwargs):
        self._owner.seen.append(kwargs.get("messages"))
        return _Stream(self._owner.responder(kwargs))


class FakeClient:
    def __init__(self, responder):
        self.responder = responder
        self.seen = []
        self.chat = types.SimpleNamespace(completions=_Completions(self))


def text_response(text):
    return [_Chunk(text), _Chunk(usage=_Usage())]


def tool_chunk(name, args, call_id):
    tc = types.SimpleNamespace(
        index=0,
        id=call_id,
        function=types.SimpleNamespace(name=name, arguments=json.dumps(args)),
    )
    return _Chunk(tool_calls=[tc])


def install(monkeypatch, responder):
    client = FakeClient(responder)
    monkeypatch.setattr(agent_mod, "get_llm_client", lambda: (client, "fake-model"))
    return client


def run(graph, message, thread_id):
    config = {"configurable": {"thread_id": thread_id}}
    return asyncio.run(graph.ainvoke({"messages": [HumanMessage(content=message)]}, config=config))


# ── Tests ────────────────────────────────────────────────────────────────────

def test_agent_streams_text(monkeypatch):
    client = install(monkeypatch, lambda kwargs: text_response("Hello world"))
    graph = build_graph(MemorySaver())

    result = run(graph, "hi", "t-text")

    assert result["messages"][-1].content == "Hello world"
    assert client.seen[0][0]["role"] == "system"


def test_tool_loop_executes_and_returns_result(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    calls = {"n": 0}

    def responder(kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return [tool_chunk("write_file", {"filepath": "hello.txt", "content": "hi"}, "call-1")]
        return text_response("Done writing.")

    install(monkeypatch, responder)
    graph = build_graph(MemorySaver())

    result = run(graph, "write hello.txt", "t-tools")

    assert (tmp_path / "hello.txt").read_text() == "hi"
    assert any(isinstance(m, AIMessage) and m.tool_calls for m in result["messages"])
    assert result["messages"][-1].content == "Done writing."


def test_plan_is_injected_into_system_prompt(monkeypatch):
    client = install(monkeypatch, lambda kwargs: text_response("ok"))
    graph = build_graph(MemorySaver())

    run(graph, "Please search the web and write a detailed report about agents", "t-plan")

    system = client.seen[0][0]
    assert system["role"] == "system"
    assert "Execution plan" in system["content"]


def test_branch_seeds_new_thread_from_checkpoint(monkeypatch):
    install(monkeypatch, lambda kwargs: text_response("reply"))
    graph = build_graph(MemorySaver())
    set_compiled_graph(graph)
    try:
        run(graph, "first", "A")
        run(graph, "second", "A")

        snapshot = asyncio.run(graph.aget_state({"configurable": {"thread_id": "A"}}))
        checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
        source_messages = snapshot.values["messages"]

        ok = asyncio.run(seed_thread_from_checkpoint("A", checkpoint_id, "B"))
        assert ok is True

        branch_state = asyncio.run(graph.aget_state({"configurable": {"thread_id": "B"}}))
        assert [m.content for m in branch_state.values["messages"]] == [
            m.content for m in source_messages
        ]

        result = run(graph, "branch question", "B")
        contents = [m.content for m in result["messages"]]
        assert "first" in contents and "second" in contents and "branch question" in contents
    finally:
        set_compiled_graph(build_graph(MemorySaver()))


def test_should_continue_routes():
    ai_tool = AIMessage(content="", tool_calls=[{"name": "x", "args": {}, "id": "1", "type": "tool_call"}])
    assert should_continue({"messages": [ai_tool], "iteration": 1, "tool_failures": 0, "recovery_count": 0}) == "tools"
    assert should_continue({"messages": [ai_tool], "iteration": 1, "tool_failures": 2, "recovery_count": 0}) == "recovery"
    assert should_continue({"messages": [ai_tool], "iteration": 1, "tool_failures": 2, "recovery_count": 2}) == "__end__"
    assert should_continue({"messages": [AIMessage(content="done")], "iteration": 1}) == "__end__"
    assert should_continue({"messages": [ai_tool], "iteration": 11}) == "__end__"


def test_recovery_node_resets_failures_and_counts_strike():
    state = {"messages": [], "recovery_count": 1, "tool_failures": 2}
    out = asyncio.run(recovery_node(state))
    assert out["recovery_count"] == 2
    assert out["tool_failures"] == 0
    assert isinstance(out["messages"][0], SystemMessage)
    assert "RECOVERY STRIKE 2" in out["messages"][0].content
