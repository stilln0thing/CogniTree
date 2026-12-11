"""
benchmark_context_pruning.py — Token-reduction benchmark for the context pruner.

WHAT IT MEASURES
----------------
In production (``engine/nodes/agent.py``), the raw message history accumulates in
LangGraph state, and ``prune_context`` is applied as a *view* before every model
call. So the honest cost metric for a whole conversation is:

    cumulative prompt tokens = sum over every model call of tokens(prompt_of_call)

Every ``AIMessage`` in the log corresponds to exactly one model call whose prompt
was the message list *before* it. This benchmark replays deterministic
conversation scenarios and, at every AIMessage boundary, compares:

    S0: raw history                     (pruning OFF)
    S1: tombstone_failed_retries        (stage 1 only)
    S2: S1 + truncate_bulky_output      (stage 2 only)
    S3: full prune_context              (pruning ON, production default)

DETERMINISM
-----------
Scenario content is generated from fixed templates with sizes drawn from a
seeded ``random.Random(42)`` per scenario, so the token counts are reproducible
across runs and machines. Only the wall-clock overhead numbers vary by hardware;
the run configuration is recorded in the report header.

USAGE
-----
    python -m benchmarks.benchmark_context_pruning
"""

from __future__ import annotations

import platform
import random
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from python_backend.engine.pruner import (
    _approx_tokens,
    _SUMMARY_CACHE,
    prune_context,
    summarize_block,
    tombstone_failed_retries,
    truncate_bulky_output,
)

BUDGET_TOKENS = 4000  # production default from engine/nodes/agent.py
TRUNCATE_CHARS = 2000  # production default of truncate_bulky_output

SYSTEM_PROMPT = (
    "You are CogniTree, an enterprise-grade autonomous AI assistant. "
    "You help users solve complex tasks using step-by-step reasoning, tool "
    "execution, and clear markdown output."
)

RESULTS_PATH = Path(__file__).resolve().parent / "results" / "context_pruning_benchmark.md"


# ---------------------------------------------------------------------------
# Deterministic conversation synthesis
# ---------------------------------------------------------------------------

_TRACEBACK = """Error: execution failed during tool call.
Traceback (most recent call last):
  File "workspace/task_{n}.py", line {line}, in <module>
    result = pipeline.fetch_and_transform(source_id={n})
  File "workspace/pipeline.py", line {line}, in fetch_and_transform
    raw = adapter.read(source_id={n}, retries=3)
  File "workspace/adapter.py", line {line}, in read
    raise ConnectionError("upstream {n} refused connection after 3 retries")
ConnectionError: upstream {n} refused connection after 3 retries
Context: attempt={n} elapsed_ms={ms} target=shard-{n} region=eu-west-{n}
Note: this failure is deterministic for benchmark replay purposes."""

_SEARCH_DUMP = """Search results for '{query}' (page {page}):
1. {query} — overview and architecture guide
   {url_line}
   Comprehensive walkthrough covering design goals, module boundaries,
   streaming internals, and the checkpoint model. Includes diagrams and
   references. Updated recently; relevance score 0.94.
2. Performance notes for {query}
   Benchmark discussion: latency breakdown per layer, queue backpressure
   behaviour under load, and tuning knobs. Community-maintained.
3. {query} — known pitfalls
   Common misconfigurations, failure modes observed in production, and the
   recommended mitigations. Short checklist format.
4. Related tooling ecosystem around {query}
   Auxiliary libraries, version compatibility matrix, migration guides, and
   deprecation timeline. Useful for long-term maintenance planning.
5. {query} in practice — case studies
   Two teams describe rollout outcomes, measured token savings, and lessons
   learned. Includes before/after metrics tables."""

_FILE_READ = """# {title}

## Purpose
This module implements the {title} stage described in the architecture guide.
It receives the incoming payload, validates it against the schema, and
normalises fields before dispatch.

## Implementation notes
- The hot path avoids allocations; reuse of buffers is preferred.
- Errors are surfaced as structured strings so downstream stages can classify.
- Configuration is read once at start; runtime overrides are unsupported.

## Sequence
1. Accept payload; 2. validate; 3. normalise; 4. dispatch; 5. ack.
Each step logs a single line. Step 3 is idempotent.

{body}
(end of file)"""


def _pad(rng: random.Random, lo: int, hi: int) -> str:
    """Deterministic filler text of a random length in [lo, hi) words."""
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta",
             "theta", "iota", "kappa", "lambda", "mu", "nu", "xi", "omicron"]
    return " ".join(rng.choice(words) for _ in range(rng.randrange(lo, hi)))


def _tool_error(rng: random.Random, n: int) -> str:
    return _TRACEBACK.format(
        n=n, line=10 + (n % 40), ms=100 + n * 7,
    ) + " " + _pad(rng, 20, 60)


def _tool_success(rng: random.Random, n: int) -> str:
    return (
        f"OK: step {n} completed. produced {n % 9 + 1} artifact(s), "
        f"checksum=sha256:{n:08x}. " + _pad(rng, 40, 120)
    )


def _tool_bulky(rng: random.Random, n: int, target_chars: int) -> str:
    query = f"context engineering topic {n % 7}"
    out = _SEARCH_DUMP.format(
        query=query, page=n % 5, url_line=f"https://example.invalid/docs/{n}",
    )
    while len(out) < target_chars:
        out += "\n" + _FILE_READ.format(title=f"module-{n}", body=_pad(rng, 200, 400))
    return out[:target_chars]


def _user(rng: random.Random, n: int) -> str:
    asks = [
        "Debug why the pipeline keeps failing and fix it.",
        "Research context engineering practices, then summarize.",
        "Read the configuration files and report drift.",
        "Analyze the shards and propose a rebalance plan.",
        "Run the verification script and explain the output.",
        "Compare the two approaches and recommend one.",
    ]
    return f"[turn {n}] " + asks[n % len(asks)] + " " + _pad(rng, 8, 20)


def _assistant_text(rng: random.Random, n: int) -> str:
    return (
        f"Working through step {n}: " + _pad(rng, 15, 35)
    )


class ScenarioBuilder:
    """Accumulates a deterministic conversation, message group by message group."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.messages: List = [SystemMessage(content=SYSTEM_PROMPT)]
        self._call = 0

    def human(self) -> None:
        self._call += 1
        self.messages.append(HumanMessage(content=_user(self.rng, self._call)))

    def ai_tools(self, calls: List[Tuple[str, Dict]]) -> None:
        self.messages.append(
            AIMessage(content=_assistant_text(self.rng, self._call), tool_calls=[
                {"id": f"call_{self._call}_{i}", "name": name, "args": args}
                for i, (name, args) in enumerate(calls)
            ])
        )

    def ai_text(self) -> None:
        self.messages.append(AIMessage(content=_assistant_text(self.rng, self._call) + " Done for this turn."))

    def tool(self, name: str, content: str) -> None:
        self.messages.append(ToolMessage(content=content, name=name, tool_call_id=f"call_{self._call}_x"))


def _scenario_agentic_debugging() -> List:
    """Fail-then-retry pattern: tombstoning has maximal effect here."""
    b = ScenarioBuilder(seed=42)
    for turn in range(8):
        b.human()
        # first attempt fails loudly (verbose traceback)
        b.ai_tools([("run_local_python_script", {"code": "verify()"})])
        b.tool("run_local_python_script", _tool_error(b.rng, turn))
        # second attempt of the SAME tool succeeds -> the earlier error can be tombstoned
        b.ai_tools([("run_local_python_script", {"code": "verify(retries=3)"})])
        b.tool("run_local_python_script", _tool_success(b.rng, turn))
        if turn % 2 == 0:
            # an unrelated failing tool that never recovers -> stays visible
            b.ai_tools([("web_search", {"query": "fallback docs"})])
            b.tool("web_search", _tool_error(b.rng, turn + 100))
        b.ai_text()
    return b.messages


def _scenario_bulky_outputs() -> List:
    """Oversized tool outputs: truncation has maximal effect here."""
    b = ScenarioBuilder(seed=43)
    for turn in range(6):
        b.human()
        b.ai_tools([
            ("web_search", {"query": "context engineering"}),
            ("read_file", {"path": f"notes/big-{turn}.md"}),
        ])
        b.tool("web_search", _tool_bulky(b.rng, turn, 3000 + (turn * 1800)))
        b.tool("read_file", _tool_bulky(b.rng, turn + 50, 6000 + (turn * 2200)))
        b.ai_tools([("search_knowledge_base", {"query": "pruning policy"})])
        b.tool("search_knowledge_base", _tool_bulky(b.rng, turn + 80, 2500 + turn * 900))
        b.ai_text()
    return b.messages


def _scenario_long_history() -> List:
    """Many modest turns: the token budget is exceeded and summarization kicks in."""
    b = ScenarioBuilder(seed=44)
    for turn in range(20):
        b.human()
        b.ai_tools([("read_file", {"path": f"config/shard-{turn % 5}.yaml"})])
        b.tool("read_file", _tool_success(b.rng, turn))
        if turn % 3 == 0:
            b.ai_tools([("web_search", {"query": f"drift check {turn}"})])
            b.tool("web_search", _tool_success(b.rng, turn + 200))
        b.ai_text()
    return b.messages


def _scenario_mixed_workload() -> List:
    """Headline scenario: failures, bulky dumps, and a long history combined."""
    b = ScenarioBuilder(seed=45)
    for turn in range(12):
        b.human()
        b.ai_tools([("run_local_python_script", {"code": "step()"})])
        if turn % 3 == 1:
            b.tool("run_local_python_script", _tool_error(b.rng, turn))       # fails...
            b.ai_tools([("run_local_python_script", {"code": "step(retry=True)"})])
            b.tool("run_local_python_script", _tool_success(b.rng, turn))     # ...then resolves
        else:
            b.tool("run_local_python_script", _tool_success(b.rng, turn))
        b.ai_tools([("web_search", {"query": "best practices"})])
        b.tool("web_search", _tool_bulky(b.rng, turn, 2600 + (turn % 4) * 2500))
        if turn >= 6:
            b.ai_tools([("read_file", {"path": f"logs/session-{turn}.log"})])
            b.tool("read_file", _tool_bulky(b.rng, turn + 60, 3200 + turn * 500))
        b.ai_text()
    return b.messages


SCENARIOS: Dict[str, Callable[[], List]] = {
    "agentic_debugging": _scenario_agentic_debugging,
    "bulky_outputs": _scenario_bulky_outputs,
    "long_history": _scenario_long_history,
    "mixed_workload": _scenario_mixed_workload,
}


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

View = Callable[[List], List]


def _view_s0(raw: List) -> List:
    return list(raw)


def _view_s1(raw: List) -> List:
    return tombstone_failed_retries(list(raw))


def _view_s2(raw: List) -> List:
    stage1 = tombstone_failed_retries(list(raw))
    return [
        ToolMessage(content=truncate_bulky_output(m.content), name=m.name, tool_call_id=m.tool_call_id)
        if isinstance(m, ToolMessage) else m
        for m in stage1
    ]


def _view_s3(raw: List) -> List:
    return prune_context(list(raw), max_tokens_approx=BUDGET_TOKENS)


VIEWS: Dict[str, View] = {
    "S0 raw": _view_s0,
    "S1 tombstone": _view_s1,
    "S2 +truncate": _view_s2,
    "S3 full prune": _view_s3,
}


def _token_count(messages: List) -> int:
    return sum(_approx_tokens(str(m.content)) for m in messages)


def measure_cumulative(messages: List, view: View) -> Dict[str, int]:
    """
    Replays the conversation: every AIMessage marks one model call whose prompt
    is the message list before it. Returns cumulative prompt tokens + peak.
    """
    cumulative = 0
    peak = 0
    calls = 0
    for i, msg in enumerate(messages):
        if isinstance(msg, AIMessage):
            prompt = view(messages[:i])
            tokens = _token_count(prompt)
            cumulative += tokens
            peak = max(peak, tokens)
            calls += 1
    return {"cumulative": cumulative, "peak": peak, "calls": calls}


def measure_overhead(messages: List) -> Dict[str, float]:
    """Times every production prune_context() call across the replay."""
    durations_ms: List[float] = []
    for i, msg in enumerate(messages):
        if isinstance(msg, AIMessage):
            prompt = list(messages[:i])
            t0 = time.perf_counter()
            prune_context(prompt, max_tokens_approx=BUDGET_TOKENS)
            durations_ms.append((time.perf_counter() - t0) * 1000.0)
    ordered = sorted(durations_ms)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * len(ordered))))] if ordered else 0.0
    return {
        "calls": len(durations_ms),
        "mean_ms": statistics.fmean(durations_ms) if durations_ms else 0.0,
        "median_ms": statistics.median(durations_ms) if durations_ms else 0.0,
        "p95_ms": p95,
        "max_ms": max(durations_ms) if durations_ms else 0.0,
    }


def measure_cache() -> Dict[str, float]:
    """
    Micro-benchmark for the SHA-256 summary cache in ``summarize_block``.

    Note: the cache key is content-addressed (SHA-256 of the block) and is
    recomputed on every call, so a warm hit skips the text slicing but not
    the hash. Whatever speedup is measured here is reported as-is.
    """
    blocks = [m.content for m in _scenario_mixed_workload()
              if isinstance(m, ToolMessage)][:60]
    _SUMMARY_CACHE.clear()
    t0 = time.perf_counter()
    for block in blocks:
        summarize_block(block)
    cold_us = (time.perf_counter() - t0) / len(blocks) * 1e6
    t0 = time.perf_counter()
    for block in blocks:
        summarize_block(block)  # every call is now a cache hit
    warm_us = (time.perf_counter() - t0) / len(blocks) * 1e6
    return {
        "blocks": len(blocks),
        "cold_us": cold_us,
        "warm_us": warm_us,
        "entries": len(_SUMMARY_CACHE),
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _git_commit() -> str:
    try:
        import subprocess
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def run_benchmark(write_report: bool = True) -> Dict[str, Dict]:
    _SUMMARY_CACHE.clear()
    results: Dict[str, Dict] = {}
    per_stage: Dict[str, Dict[str, int]] = {}

    for name, builder in SCENARIOS.items():
        messages = builder()
        stage_rows = {}
        for stage_name, view in VIEWS.items():
            stage_rows[stage_name] = measure_cumulative(messages, view)
        results[name] = {
            "history_messages": len(messages),
            "final_history_tokens": _token_count(messages),
            "final_pruned_tokens": _token_count(_view_s3(messages)),
            **stage_rows["S3 full prune"],
            "stages": stage_rows,
        }
        per_stage[name] = stage_rows

    overhead = measure_overhead(_scenario_mixed_workload())
    cache = measure_cache()

    if write_report:
        RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        RESULTS_PATH.write_text(_render_report(results, overhead, cache), encoding="utf-8")

    _print_console(results, overhead, cache)
    return results


def _pct(saved: int, raw: int) -> float:
    return round(100.0 * saved / raw, 1) if raw else 0.0


def _render_report(results: Dict, overhead: Dict, cache: Dict) -> str:
    lines: List[str] = []
    lines.append("# Context Pruning Benchmark — measured results")
    lines.append("")
    lines.append("> Generated by `python -m benchmarks.benchmark_context_pruning`. "
                 "Token counts are deterministic (seeded content, ~4 chars/token "
                 "estimator, same as production); only wall-clock numbers depend on "
                 "the machine.")
    lines.append("")
    lines.append(f"- Run date: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    lines.append(f"- Commit: `{_git_commit()}`")
    lines.append(f"- Python: {platform.python_version()} on {platform.system()}")
    lines.append(f"- Production budget: {BUDGET_TOKENS} tokens; truncation cap: {TRUNCATE_CHARS} chars")
    lines.append("")

    lines.append("## Headline — cumulative prompt tokens (all model calls)")
    lines.append("")
    lines.append("| Scenario | Model calls | Raw tokens | Pruned tokens | Reduction | Peak raw | Peak pruned |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for name, r in results.items():
        raw = r["stages"]["S0 raw"]["cumulative"]
        pruned = r["cumulative"]
        lines.append(
            f"| {name} | {r['calls']} | {raw:,} | {pruned:,} | "
            f"**{_pct(raw - pruned, raw)}%** | "
            f"{r['stages']['S0 raw']['peak']:,} | {r['peak']:,} |"
        )
    lines.append("")

    lines.append("## Stage attribution — where the reduction comes from")
    lines.append("")
    lines.append("Cumulative prompt tokens after each pipeline stage "
                 "(S1 tombstoning, S2 truncation, S3 budget summarization).")
    lines.append("")
    for name, r in results.items():
        st = r["stages"]
        raw = st["S0 raw"]["cumulative"]
        s1 = st["S1 tombstone"]["cumulative"]
        s2 = st["S2 +truncate"]["cumulative"]
        s3 = st["S3 full prune"]["cumulative"]
        lines.append(f"### `{name}`")
        lines.append("")
        lines.append("| Stage | Cumulative tokens | Δ vs raw |")
        lines.append("|---|---:|---:|")
        lines.append(f"| S0 raw | {raw:,} | — |")
        lines.append(f"| S1 tombstone only | {s1:,} | -{_pct(raw - s1, raw)}% |")
        lines.append(f"| S2 + truncation | {s2:,} | -{_pct(raw - s2, raw)}% |")
        lines.append(f"| S3 full prune | {s3:,} | **-{_pct(raw - s3, raw)}%** |")
        lines.append("")

    lines.append("## Pruning overhead (mixed_workload replay)")
    lines.append("")
    lines.append(f"- Model calls replayed: {overhead['calls']}")
    lines.append(f"- Mean: {overhead['mean_ms']:.3f} ms | median: {overhead['median_ms']:.3f} ms | "
                 f"p95: {overhead['p95_ms']:.3f} ms | max: {overhead['max_ms']:.3f} ms")
    lines.append("- Every call is CPU-bound pure-Python string work; no I/O, no locks.")
    lines.append("")

    lines.append("## Summary cache (`summarize_block`)")
    lines.append("")
    lines.append(f"- Distinct blocks: {cache['blocks']}")
    lines.append(f"- First summarization (cold, cache miss): {cache['cold_us']:.2f} µs/call")
    lines.append(f"- Re-summarization (warm, cache hit): {cache['warm_us']:.2f} µs/call")
    lines.append("- The cache key is content-addressed (SHA-256 of the block) and is "
                 "recomputed on every call, so a warm hit skips the text slicing "
                 "but not the hash. The measured speedup is reported as-is; the "
                 "cache's other job is returning byte-identical summaries across "
                 "repeated pruning of the same history within a turn.")
    lines.append("")

    lines.append("## Interpretation")
    lines.append("")
    lines.append("- **Tombstoning** dominates once a tool failure is resolved by a later "
                 "success of the same tool: the verbose traceback collapses to one line.")
    lines.append("- **Truncation** dominates when tools return oversized payloads "
                 "(web dumps, big file reads): each ToolMessage is capped at "
                 f"{TRUNCATE_CHARS} chars regardless of the token budget.")
    lines.append("- **Budget summarization** is the safety net for long histories: it only "
                 "fires once the ~4-char/token estimate exceeds the "
                 f"{BUDGET_TOKENS}-token budget, and it never touches the system prompt, "
                 "non-tool messages, or unresolved errors.")
    lines.append("- Peak prompt size shrinks with pruning, which is what keeps small local "
                 "models (qwen2.5:7b) inside their context window on long sessions.")
    return "\n".join(lines) + "\n"


def _print_console(results: Dict, overhead: Dict, cache: Dict) -> None:
    print("=" * 78)
    print("CogniTree context pruning benchmark")
    print("=" * 78)
    header = f"{'scenario':<20}{'calls':>7}{'raw tok':>12}{'pruned tok':>12}{'reduction':>11}"
    print(header)
    print("-" * len(header))
    for name, r in results.items():
        raw = r["stages"]["S0 raw"]["cumulative"]
        pruned = r["cumulative"]
        print(f"{name:<20}{r['calls']:>7}{raw:>12,}{pruned:>12,}"
              f"{_pct(raw - pruned, raw):>10}%")
    print("-" * len(header))
    mixed = results["mixed_workload"]
    print(f"overhead per prune_context call: mean {overhead['mean_ms']:.3f} ms, "
          f"p95 {overhead['p95_ms']:.3f} ms")
    print(f"summary cache: cold {cache['cold_us']:.2f} us/call vs warm {cache['warm_us']:.2f} us/call "
          f"({cache['blocks']} blocks, {cache['entries']} entries)")
    print(f"report written to: {RESULTS_PATH}")


if __name__ == "__main__":
    run_benchmark()
