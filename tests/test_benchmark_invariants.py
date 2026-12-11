"""Benchmark invariants: pruning must never increase prompt tokens.

Guards the benchmark scenarios and the pruner against regressions: if a
pruner change makes some workload *bigger* (e.g. tombstone markers larger
than the original error), these tests fail.
"""

from benchmarks.benchmark_context_pruning import SCENARIOS, VIEWS, measure_cumulative


def test_every_scenario_reduces_cumulative_prompt_tokens():
    for name, build in SCENARIOS.items():
        messages = build()
        raw = measure_cumulative(messages, VIEWS["S0 raw"])
        pruned = measure_cumulative(messages, VIEWS["S3 full prune"])

        assert raw["calls"] == pruned["calls"] >= 1, name
        assert pruned["cumulative"] < raw["cumulative"], (
            f"{name}: pruning increased cumulative prompt tokens "
            f"({pruned['cumulative']} vs raw {raw['cumulative']})"
        )


def test_pruned_peak_prompt_stays_near_budget():
    # Deterministic mixed workload: measured peak is 3,999 tokens against a
    # 4,000-token budget. Allow headroom for the protected tail, but a
    # regression that lets peak prompt size explode should fail here.
    messages = SCENARIOS["mixed_workload"]()
    raw = measure_cumulative(messages, VIEWS["S0 raw"])
    pruned = measure_cumulative(messages, VIEWS["S3 full prune"])

    assert pruned["peak"] < 5000
    assert pruned["peak"] <= raw["peak"]
