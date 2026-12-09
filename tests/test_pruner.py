"""Context pruner tests."""

from langchain_core.messages import HumanMessage, ToolMessage

from python_backend.engine.pruner import (
    compute_block_sha256,
    prune_context,
    summarize_block,
    tombstone_failed_retries,
    truncate_bulky_output,
)


def _tool(content, name="python_run", call_id="call"):
    return ToolMessage(content=content, name=name, tool_call_id=call_id)


def test_tombstones_resolved_errors_only():
    messages = [
        HumanMessage(content="run"),
        _tool("Error: ModuleNotFoundError: foo", call_id="c1"),
        _tool("Success output", call_id="c2"),
    ]
    pruned = tombstone_failed_retries(messages)
    assert pruned[1].content.startswith("[TOMBSTONE:")
    assert pruned[2].content == "Success output"


def test_does_not_tombstone_unresolved_errors():
    messages = [
        HumanMessage(content="run"),
        _tool("Error: still broken", call_id="c1"),
    ]
    pruned = tombstone_failed_retries(messages)
    assert "still broken" in pruned[1].content


def test_error_word_inside_success_is_not_treated_as_error():
    messages = [
        HumanMessage(content="run"),
        _tool("log line: no error found", call_id="c1"),
        _tool("ok", call_id="c2"),
    ]
    pruned = tombstone_failed_retries(messages)
    assert "no error found" in pruned[1].content


def test_tools_error_detection_uses_prefixes():
    from python_backend.engine.nodes.tools import _is_error_result

    assert _is_error_result("Error: File missing") is True
    assert _is_error_result("Access Denied: nope") is True
    assert _is_error_result("AST Security Check Failed: bad") is True
    assert _is_error_result("found no error in this log") is False
    assert _is_error_result("Successfully wrote 2 bytes") is False


def test_truncate_bulky_output_keeps_head_tail():
    text = "A" * 5000
    out = truncate_bulky_output(text, max_chars=200)
    assert "TRUNCATED" in out
    assert out.startswith("A")
    assert out.endswith("A")
    assert len(out) < len(text)


def test_summary_is_deterministic_and_cached():
    a = summarize_block("first line\nrest of the output")
    b = summarize_block("first line\nrest of the output")
    assert a == b
    assert a.startswith("first line")


def test_compute_block_sha256_is_stable():
    messages = [HumanMessage(content="hello")]
    assert compute_block_sha256(messages) == compute_block_sha256(messages)


def test_prune_context_enforces_budget_by_compacting_old_tool_outputs():
    messages = [HumanMessage(content="start")]
    for i in range(10):
        messages.append(_tool(("line %d " % i) + "x" * 4000, call_id=f"c{i}"))
    messages.append(HumanMessage(content="latest"))

    out = prune_context(messages, max_tokens_approx=2000)
    total = sum(max(1, len(str(m.content)) // 4) for m in out)
    assert total <= 2000
    # System/Human messages are preserved.
    assert out[0].content == "start"
    assert out[-1].content == "latest"
