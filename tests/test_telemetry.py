"""Token telemetry tests."""

from python_backend.server.dependencies import (
    get_token_telemetry,
    record_token_usage,
    reset_token_telemetry,
)


def test_telemetry_sums_tokens():
    reset_token_telemetry()
    record_token_usage(10, 5)
    record_token_usage(20, 5)
    telemetry = get_token_telemetry()
    assert telemetry["tokens_5h"] == 40
    assert telemetry["tokens_24h"] == 40
    reset_token_telemetry()
