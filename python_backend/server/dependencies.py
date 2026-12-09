"""
dependencies.py — Server configuration, rolling token telemetry counters, and helper state.
"""

import threading
import time
from typing import Any, Dict, List

# Rolling token usage tracking. Entries older than 24h are pruned so memory use
# stays bounded no matter how long the server runs.
_TOKEN_USAGE_LOGS: List[Dict[str, Any]] = []
_MAX_AGE_SECONDS = 24 * 3600
_LOCK = threading.Lock()


def record_token_usage(prompt_tokens: int, completion_tokens: int) -> None:
    """Records token consumption event with timestamp."""
    now = time.time()
    with _LOCK:
        _TOKEN_USAGE_LOGS.append(
            {
                "timestamp": now,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            }
        )
        cutoff = now - _MAX_AGE_SECONDS
        # Prune in place; keeps references stable for any readers.
        _TOKEN_USAGE_LOGS[:] = [item for item in _TOKEN_USAGE_LOGS if item["timestamp"] >= cutoff]


def get_token_telemetry() -> Dict[str, int]:
    """Computes rolling 5-hour and 24-hour token totals."""
    now = time.time()
    five_hours_ago = now - (5 * 3600)
    twenty_four_hours_ago = now - _MAX_AGE_SECONDS

    with _LOCK:
        tokens_5h = sum(
            item["total_tokens"] for item in _TOKEN_USAGE_LOGS if item["timestamp"] >= five_hours_ago
        )
        tokens_24h = sum(
            item["total_tokens"] for item in _TOKEN_USAGE_LOGS if item["timestamp"] >= twenty_four_hours_ago
        )

    return {"tokens_5h": tokens_5h, "tokens_24h": tokens_24h}


def reset_token_telemetry() -> None:
    """Clear telemetry (used by tests)."""
    with _LOCK:
        _TOKEN_USAGE_LOGS.clear()
