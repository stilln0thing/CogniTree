"""
pruner.py — Context Pruning, Tombstoning, and deterministic block summarization.

The goal is to keep the model's context small without losing the thread of the
conversation:

1. ``tombstone_failed_retries`` replaces a *resolved* failed tool result with a
   one-line marker once a later call of the same tool succeeds.
2. ``truncate_bulky_output`` keeps the head and tail of oversized tool output.
3. ``prune_context`` enforces an approximate token budget by compacting the
   oldest tool results first (never the system prompt or the most recent turns).

Summaries are deterministic and cached by SHA-256 so repeated pruning of the
same block is free.
"""

import hashlib
import re
from typing import Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage

# In-memory summary cache keyed by SHA-256 hash of the original content.
_SUMMARY_CACHE: Dict[str, str] = {}

_ERROR_PREFIXES = ("error", "access denied", "ast security check failed", "execution error")
_ERROR_MARKERS = ("traceback (most recent call last)",)


def _looks_like_error(text: str) -> bool:
    lowered = (text or "").lstrip().lower()
    return lowered.startswith(_ERROR_PREFIXES) or any(marker in lowered for marker in _ERROR_MARKERS)


def _approx_tokens(text: str) -> int:
    """Cheap, provider-agnostic token estimate (roughly 4 chars/token)."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def tombstone_failed_retries(messages: List[BaseMessage]) -> List[BaseMessage]:
    """
    Replaces verbose error logs and stack traces from resolved tool attempts with
    1-line tombstones.

    A failure is only tombstoned when a later call of the *same* tool succeeded,
    so unresolved failures remain visible to the model.
    """
    if len(messages) < 2:
        return messages

    pruned_messages = list(messages)

    for i, msg in enumerate(pruned_messages):
        if not isinstance(msg, ToolMessage) or not _looks_like_error(msg.content):
            continue

        for next_msg in pruned_messages[i + 1:]:
            if (
                isinstance(next_msg, ToolMessage)
                and next_msg.name == msg.name
                and not _looks_like_error(next_msg.content)
            ):
                pruned_messages[i] = ToolMessage(
                    content=f"[TOMBSTONE: Resolved error trace for tool '{msg.name}']",
                    name=msg.name,
                    tool_call_id=msg.tool_call_id,
                )
                break

    return pruned_messages


def truncate_bulky_output(text: str, max_chars: int = 2000) -> str:
    """Truncates massive tool outputs keeping head and tail snippets."""
    if not isinstance(text, str) or len(text) <= max_chars:
        return text

    head_length = max_chars // 2
    tail_length = max_chars // 2
    omitted_count = len(text) - (head_length + tail_length)

    head = text[:head_length]
    tail = text[-tail_length:]

    return f"{head}\n\n... [TRUNCATED {omitted_count} characters for context optimization] ...\n\n{tail}"


def compute_block_sha256(messages: List[BaseMessage]) -> str:
    """Computes a deterministic SHA-256 hash of a list of messages."""
    raw_text = "".join([f"{msg.type}:{msg.content}" for msg in messages])
    return hashlib.sha256(raw_text.encode("utf-8")).hexdigest()


def summarize_block(content: str, max_chars: int = 240) -> str:
    """Deterministically summarize a tool result and cache it by content hash."""
    key = hashlib.sha256(content.encode("utf-8")).hexdigest()
    if key in _SUMMARY_CACHE:
        return _SUMMARY_CACHE[key]

    first_line = next((line.strip() for line in content.splitlines() if line.strip()), "")
    preview = first_line[:max_chars]
    summary = f"{preview}\n[... summarized {len(content)} chars for context optimization ...]"
    _SUMMARY_CACHE[key] = summary
    return summary


def prune_context(messages: List[BaseMessage], max_tokens_approx: int = 4000) -> List[BaseMessage]:
    """
    Main context optimization pipeline.

    1. Tombstone resolved tool errors.
    2. Truncate bulky tool outputs.
    3. If still over budget, summarize the oldest tool outputs.
    """
    cleaned_messages = tombstone_failed_retries(messages)

    processed: List[BaseMessage] = []
    for msg in cleaned_messages:
        if isinstance(msg, ToolMessage):
            processed.append(
                ToolMessage(
                    content=truncate_bulky_output(msg.content),
                    name=msg.name,
                    tool_call_id=msg.tool_call_id,
                )
            )
        else:
            processed.append(msg)

    total_tokens = sum(_approx_tokens(str(m.content)) for m in processed)
    if total_tokens <= max_tokens_approx:
        return processed

    # Protect system prompt + the most recent turns; compact older tool output.
    protected = set(range(max(0, len(processed) - 6), len(processed)))
    result = list(processed)
    for i, msg in enumerate(result):
        if total_tokens <= max_tokens_approx:
            break
        if i in protected or not isinstance(msg, ToolMessage):
            continue
        if _looks_like_error(msg.content):
            continue  # keep unresolved failures visible
        summary = summarize_block(msg.content)
        total_tokens -= _approx_tokens(msg.content) - _approx_tokens(summary)
        result[i] = ToolMessage(
            content=summary,
            name=msg.name,
            tool_call_id=msg.tool_call_id,
        )

    # Second pass: if still over budget, compact even the protected window,
    # but always keep the final two messages intact for the current turn.
    keep_tail = set(range(max(0, len(result) - 2), len(result)))
    for i, msg in enumerate(result):
        if total_tokens <= max_tokens_approx:
            break
        if i in keep_tail or not isinstance(msg, ToolMessage):
            continue
        if _looks_like_error(msg.content):
            continue
        summary = summarize_block(msg.content, max_chars=160)
        total_tokens -= _approx_tokens(msg.content) - _approx_tokens(summary)
        result[i] = ToolMessage(
            content=summary,
            name=msg.name,
            tool_call_id=msg.tool_call_id,
        )

    return result
