"""Boundary tests for the context pruner beyond test_pruner.py.

Covers truncation limits, the summary cache contract, tombstone scoping,
and the protection windows of prune_context.
"""

import hashlib

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from python_backend.engine.pruner import (
    _SUMMARY_CACHE,
    compute_block_sha256,
    prune_context,
    summarize_block,
    tombstone_failed_retries,
    truncate_bulky_output,
)


def _tool(content, name="web_search", call_id="call"):
    return ToolMessage(content=content, name=name, tool_call_id=call_id)


# --- truncate_bulky_output -------------------------------------------------

def test_truncate_at_exact_limit_is_unchanged():
    text = "x" * 2000
    assert truncate_bulky_output(text, max_chars=2000) == text


def test_truncate_below_limit_is_unchanged():
    assert truncate_bulky_output("short", max_chars=10) == "short"


def test_truncate_non_string_passthrough():
    assert truncate_bulky_output(42, max_chars=10) == 42


def test_truncate_reports_exact_omitted_count_and_keeps_head_tail():
    text = "A" * 5000
    out = truncate_bulky_output(text, max_chars=2000)
    assert "TRUNCATED 3000 characters" in out
    assert out.startswith("A" * 1000)
    assert out.endswith("A" * 1000)
    assert len(out) < len(text)


# --- summarize_block -------------------------------------------------------

def test_summarize_populates_sha256_keyed_cache():
    _SUMMARY_CACHE.clear()
    content = "headline\nbody"
    summarize_block(content)
    expected_key = hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert expected_key in _SUMMARY_CACHE
    _SUMMARY_CACHE.clear()


def test_summarize_respects_max_chars_preview():
    content = "0123456789" * 10  # single 100-char line
    short = summarize_block(content, max_chars=10)
    assert short.startswith("0123456789")
    assert len(short.splitlines()[0]) == 10
    assert "summarized 100 chars" in short


def test_summarize_empty_content_is_deterministic():
    assert summarize_block("") == summarize_block("")
    assert "summarized 0 chars" in summarize_block("")


# --- tombstone_failed_retries ----------------------------------------------

def test_two_failures_of_same_tool_both_tombstoned_after_later_success():
    messages = [
        HumanMessage(content="go"),
        _tool("Error: attempt 1 failed", name="python_run", call_id="c1"),
        _tool("Error: attempt 2 failed", name="python_run", call_id="c2"),
        _tool("Success on attempt 3", name="python_run", call_id="c3"),
    ]
    pruned = tombstone_failed_retries(messages)
    assert pruned[1].content.startswith("[TOMBSTONE:")
    assert pruned[2].content.startswith("[TOMBSTONE:")
    assert pruned[3].content == "Success on attempt 3"


def test_failure_is_not_tombstoned_when_a_different_tool_succeeds():
    messages = [
        HumanMessage(content="go"),
        _tool("Error: python broke", name="python_run", call_id="c1"),
        _tool("OK: search worked", name="web_search", call_id="c2"),
    ]
    pruned = tombstone_failed_retries(messages)
    # web_search succeeded, but python_run never did -> failure stays visible.
    assert "python broke" in pruned[1].content
    assert pruned[2].content == "OK: search worked"


def test_tombstone_preserves_tool_name_and_call_id():
    messages = [
        HumanMessage(content="go"),
        _tool("Error: boom", name="python_run", call_id="call_9"),
        _tool("OK", name="python_run", call_id="call_10"),
    ]
    pruned = tombstone_failed_retries(messages)
    assert pruned[1].name == "python_run"
    assert pruned[1].tool_call_id == "call_9"


# --- prune_context ---------------------------------------------------------

def test_prune_truncates_bulky_output_even_when_budget_is_huge():
    # Truncation at 2000 chars is unconditional; the budget only gates summarization.
    messages = [HumanMessage(content="q"), _tool("y" * 5000, call_id="c1")]
    out = prune_context(messages, max_tokens_approx=10_000)
    assert "TRUNCATED" in out[1].content
    assert len(out[1].content) < 5000


def test_prune_never_summarizes_unresolved_errors():
    # The failing tool never succeeds later, so its error must stay visible verbatim.
    messages = [HumanMessage(content="q")]
    for i in range(10):
        messages.append(_tool("x" * 800, call_id=f"c{i}"))  # web_search succeeds
    messages.insert(1, _tool("Error: unresolved failure detail", name="python_run", call_id="err"))
    messages.append(HumanMessage(content="latest"))

    out = prune_context(messages, max_tokens_approx=400)
    error_msg = next(m for m in out if isinstance(m, ToolMessage) and m.tool_call_id == "err")
    assert error_msg.content == "Error: unresolved failure detail"


def test_second_pass_still_protects_final_two_messages():
    messages = [HumanMessage(content="q")]
    for i in range(10):
        messages.append(_tool("x" * 800, call_id=f"c{i}"))
    messages.append(_tool("y" * 800, call_id="recent"))  # index -2
    messages.append(HumanMessage(content="latest"))  # index -1

    out = prune_context(messages, max_tokens_approx=400)
    # The most recent tool result (-2) survives even the second compaction pass.
    assert out[-2].content == "y" * 800
    assert out[-1].content == "latest"


def test_prune_preserves_tool_metadata_on_every_message():
    messages = [HumanMessage(content="q")]
    for i in range(12):
        messages.append(_tool(("t%d " % i) + "x" * 900, call_id=f"c{i}"))
    messages.append(HumanMessage(content="latest"))

    out = prune_context(messages, max_tokens_approx=1500)
    for original, pruned in zip(messages, out):
        if isinstance(original, ToolMessage):
            assert isinstance(pruned, ToolMessage)
            assert pruned.tool_call_id == original.tool_call_id
            assert pruned.name == original.name


def test_prune_keeps_non_tool_messages_verbatim():
    messages = [
        HumanMessage(content="first question"),
        _tool("x" * 9000, call_id="c1"),
        HumanMessage(content="second question"),
        AIMessage(content="answer text"),
        _tool("z" * 9000, call_id="c2"),
        HumanMessage(content="latest"),
    ]
    out = prune_context(messages, max_tokens_approx=600)
    assert out[0].content == "first question"
    assert out[2].content == "second question"
    assert out[3].content == "answer text"
    assert out[5].content == "latest"


# --- compute_block_sha256 --------------------------------------------------

def test_block_hash_is_content_and_order_sensitive():
    a = [HumanMessage(content="one"), HumanMessage(content="two")]
    b = [HumanMessage(content="two"), HumanMessage(content="one")]
    c = [HumanMessage(content="one"), HumanMessage(content="TWO")]

    assert compute_block_sha256(a) != compute_block_sha256(b)
    assert compute_block_sha256(a) != compute_block_sha256(c)
    assert compute_block_sha256(a) == compute_block_sha256(list(a))
