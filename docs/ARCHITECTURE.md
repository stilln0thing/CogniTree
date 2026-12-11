# CogniTree Architecture Deep-Dive

This document goes one level below the [README](../README.md): it explains how the
system actually works — request lifecycle, engine topology, the context-pruning
pipeline, hybrid retrieval, checkpoint/branch mechanics, the security model, and
the trade-offs behind each decision. It is written for engineers reviewing or
extending the codebase, and for interview panels probing "what did you actually
build".

All file references are to `python_backend/` unless noted.

---

## 1. Bird's-eye view

```
Browser (web_ui/ : vanilla JS + SVG tree canvas)
   │  WebSocket /ws  (JSON events, both directions)
   ▼
FastAPI gateway (server/main.py, server/routes/ws.py, rest.py)
   │  one asyncio task per user turn
   ▼
LangGraph engine (engine/graph.py)
   │  planner → agent ⇄ tools → (recovery) → END
   │  state persisted per (thread_id, checkpoint_id)
   ▼
Tool suite (tools/) under guardrails (tools/security.py)
   │  filesystem jail · AST gate · DLP masking
   ▼
Local model (Ollama, OpenAI-compatible) or OpenAI cloud
```

Data flows through two channels:

1. **Control plane** — the `AgentState` dict, mutated by node return values,
   reduced by LangGraph's `add_messages` annotation, snapshotted by the checkpointer.
2. **Streaming plane** — an `asyncio.Queue` injected into the graph config;
   nodes push `(event_type, payload)` tuples which the WS route forwards to the
   browser as JSON. The queue decouples node execution from socket I/O, so a slow
   client never stalls the engine.

---

## 2. Request lifecycle (one user turn)

1. **Client → server.** The browser sends `{"type":"chat","prompt":…,"thread_id":…,
   "branch_from":{"thread_id":…,"checkpoint_id":…}}` over `/ws`
   (`server/routes/ws.py`).
2. **Branch seeding (optional).** If `branch_from` is present,
   `stream_graph_execution` first calls `seed_thread_from_checkpoint`
   (`engine/graph.py`), which copies the state snapshot at
   `checkpoint_id` of the source thread into the *new* `thread_id` — this is the
   time-travel fork. If the target thread already has messages, the seed is
   skipped (idempotent branch).
3. **Planner** (`engine/nodes/planner.py`). A deterministic heuristic, *not* an
   LLM call: prompts under 8 words without action keywords get an empty plan;
   action prompts get a fixed 3-step scaffold. Rationale in `decisions.md`: the
   main agent already reasons; a second model call would add latency and cost
   for little gain. The plan is injected into the system prompt, and per-turn
   counters (`iteration`, `tool_failures`, `recovery_count`) are reset here.
4. **Agent** (`engine/nodes/agent.py`). Builds the prompt: system prompt (with
   plan) + pruned history (Section 4), converts to OpenAI wire format, and
   streams the response token-by-token. Tool-call argument fragments arrive
   across chunks and are reassembled by index before being returned as structured
   `tool_calls`. Token usage from the final sentinel chunk is recorded into the
   rolling telemetry (`server/dependencies.py`).
5. **Router** (`engine/nodes/evaluator.py::should_continue`). Pure function over
   the state; see the routing table below.
6. **Tools** (`engine/nodes/tools.py`). Each requested call is dispatched via
   `asyncio.to_thread` so blocking subprocess/network/file I/O cannot stall the
   event loop. Results are appended as `ToolMessage`s; consecutive all-failure
   rounds increment `tool_failures`.
7. **Recovery** (`engine/nodes/evaluator.py::recovery_node`). Injects a
   reflection `SystemMessage` telling the model to change strategy, resets
   `tool_failures`, and counts a strike.
8. **Completion.** The graph emits `("done", {messages, checkpoint_id, thread_id})`
   on the queue. The `checkpoint_id` is what the UI stores on the tree node —
   that is what makes any node forkable later.

### Routing table (`should_continue`)

| Condition | Route | Why |
|---|---|---|
| `iteration > 10` | END | hard loop cap, independent of everything else |
| last message has `tool_calls`, `tool_failures < 2` | tools | normal tool round |
| last message has `tool_calls`, `tool_failures ≥ 2`, `recovery_count < 2` | recovery | two-strike self-healing |
| `tool_calls`, `tool_failures ≥ 2`, `recovery_count ≥ 2` | END | bounded: stop instead of looping forever |
| no `tool_calls` | END | model produced a final answer |

---

## 3. State model (`engine/state.py`)

`AgentState` is a `TypedDict`; the LangGraph checkpointer serializes it after
every super-step, which is what gives us crash-safe replay.

| Field | Role |
|---|---|
| `messages` | `add_messages` reducer appends node output; the raw history is never pruned in place |
| `plan` | planner output, rendered into the system prompt |
| `attached_files` | files attached to the current turn |
| `iteration` | super-steps this user turn; feeds the loop cap |
| `recovery_count` / `tool_failures` | the two-strike counters |
| `warned_signatures` | broken tool signatures already reflected on |

---

## 4. Context pruning pipeline (`engine/pruner.py`)

Applied as a **view** inside `agent_node` before every model call — the durable
state keeps the full history, the model sees the pruned copy. Three stages, in
order:

1. **Tombstoning** (`tombstone_failed_retries`). A verbose error/traceback
   `ToolMessage` is replaced by a one-line `[TOMBSTONE: …]` marker **only once a
   later call of the same tool succeeded**. Unresolved failures are never hidden
   from the model — it needs them to reason about what went wrong.
2. **Truncation** (`truncate_bulky_output`). Any tool output above 2,000 chars is
   cut to head + tail with an explicit `… [TRUNCATED N characters] …` marker.
   Unconditional: it applies regardless of the token budget.
3. **Budget summarization** (`prune_context`). If the ~4-chars/token estimate of
   the whole prompt still exceeds 4,000 tokens, the oldest non-error `ToolMessage`s
   are replaced by deterministic first-line summaries (SHA-256-cached in
   `_SUMMARY_CACHE` so repeated pruning of the same block is cheap and
   byte-identical). Two passes: the first protects the last 6 messages, the
   second (which only runs if still over budget) protects only the last 2 —
   the current turn always survives verbatim.

**What is never pruned:** the system prompt, any non-tool message (human/assistant),
unresolved errors, and the final two messages.

**Measured effect** (`benchmarks/`, deterministic scenarios): cumulative prompt
tokens across a 46-call mixed workload fall **662,457 → 145,768 (−78.0%)**, and
peak single-call prompt size from 34,878 → 3,999 tokens — the difference between
blowing past a 7B model's window and fitting comfortably. Per-call pruning
overhead is sub-millisecond (mean 0.47 ms). Full numbers:
[`benchmarks/results/context_pruning_benchmark.md`](../benchmarks/results/context_pruning_benchmark.md).

---

## 5. Hybrid retrieval (`rag/`)

Zero-dependency local RAG — no embedding API, no database.

- **Embeddings** (`rag/vectorstore.py::_embed`). Deterministic feature hashing:
  each token is SHA-256-hashed into one of 256 dimensions with a hash-derived
  sign; the vector is L2-normalized. Cosine similarity is then a dot product.
  Swap `_embed` for a real model later without touching callers.
- **Keyword search.** Exact term-overlap count between query and document.
- **Fusion** (`rag/reranker.py`). Reciprocal Rank Fusion:

  $$RRF(d) = \sum_{m \in \{\text{vector},\ \text{keyword}\}} \frac{1}{60 + rank_m(d)}$$

  Worked example (k=60, vector ranks `a,b,c`; keyword ranks `b,d`):

  | doc | vector | keyword | RRF score |
  |---|---|---|---|
  | b | 1/62 | 1/61 | **0.03252** |
  | a | 1/61 | — | 0.01639 |
  | d | — | 1/62 | 0.01613 |
  | c | 1/63 | — | 0.01587 |

  `b` is ranked 2nd by vectors and 1st by keywords; RRF promotes it to the top
  because it is *corroborated by both retrievers* — the core intuition that makes
  RRF robust to each individual retriever's blind spots.

- **Knowledge base** (`tools/knowledge_base.py`). `workspace/knowledge/*.md|txt`
  are chunked at 1,200 chars and indexed on demand; a `(path, mtime)` signature
  skips re-indexing when nothing changed. Results pass through DLP masking before
  returning to the model.

---

## 6. Checkpointing, threads, and branching

LangGraph checkpoints are keyed by `thread_id` (a conversation line in the tree)
plus a monotonically growing `checkpoint_id` per super-step.

- **Store** (`python_backend/server/dependencies.py` + `main.py`): durable
  `AsyncSqliteSaver` at `CHECKPOINT_DB` by default; zero-configuration. A
  `MemorySaver` fallback keeps imports (tests, examples) working without a
  server. PostgreSQL is the optional production path.
- **Branching** (`engine/graph.py::seed_thread_from_checkpoint`): reads the
  source snapshot via `aget_state`, copies the state keys `messages, plan,
  attached_files, iteration, recovery_count, tool_failures, warned_signatures`
  into the target thread with `aupdate_state`, and refuses to overwrite a target
  that already has messages. Time-travel in the UI is therefore *fork*, not
  *rewind*: the source thread is untouched; every branch is a new thread that
  starts from a copied snapshot.
- **Failure semantics:** a missing/empty source checkpoint yields `False`, the
  client gets an `error` event, and nothing is partially written.

---

## 7. Streaming protocol (queue events)

| Event | Producer | Payload |
|---|---|---|
| `token` | agent node | incremental text delta |
| `tool_start` | tools node | `{name, args, call_id}` |
| `tool_done` | tools node | `{name, result, call_id, error}` |
| `done` | graph runner | `{messages, checkpoint_id, thread_id}` |
| `error` | any node / runner | human-readable message |
| `__end__` (internal) | runner | sentinel that stops the WS forward loop |

The `done.checkpoint_id` is the anchor that makes any past node forkable — the
UI keeps it on every tree node it renders.

---

## 8. Security model (`tools/security.py`)

Four layers, applied at different points:

| Layer | Function | Blocks |
|---|---|---|
| Path jail | `is_path_safe` | traversal/symlink escapes from `AGENT_WORK_DIR` (`realpath` + `commonpath`); blocklisted system locations (`.ssh`, `.aws`, `.env`, `/etc`, `Windows\System32`) |
| AST gate | `check_python_ast` | `eval/exec/compile/__import__/breakpoint/input` calls, dangerous attribute calls (`.system`, `.Popen`, …), forbidden modules (`ctypes`, `subprocess`, `socket`, …), dunder names. Aliasing does not help: the AST records real names |
| Execution isolation | `run_local_python_script` | approved snippets run in a subprocess, not in-process |
| DLP masking | `sanitize_output` | OpenAI/GitHub/AWS keys and `BEGIN/END PRIVATE KEY` blocks are redacted from tool output *before* the model or UI sees them |

**Trust model (explicit):** these are *guardrails, not a sandbox*. They raise the
cost of accidents and prompt-injected actions; they do not make arbitrary
untrusted code safe. For untrusted input, run the server inside an OS-level
sandbox (container/VM/seccomp). The README states this; `security.py`'s
docstring states this; this document states it again because every reviewer
should ask.

---

## 9. Configuration (`config.py`)

Precedence, highest first: **real environment variables → `.env` → `config.json`**.
Implemented with `os.environ.setdefault`, so a value already in the process
environment is never overridden by files. Loading is idempotent; file-based
values are applied once at first access (`load_environment()`).

Key variables: `AGENT_WORK_DIR` (jail root), `AGENT_KB_DIR` (RAG folder),
`CHECKPOINT_DB`, `OPENAI_API_KEY` (cloud) vs `OLLAMA_HOST`/`OLLAMA_MODEL` (free
local), `PORT`, `CORS_ORIGINS`.

---

## 10. Observability

- **Logging** (`logger.py`): one structured logger per module
  (`[time] [level] [cognitree.module] message`), covering graph transitions,
  tool dispatch results, security decisions, and token usage.
- **Token telemetry** (`server/dependencies.py`): thread-safe rolling log;
  `/health` reports `tokens_5h` / `tokens_24h`. Entries older than 24h are
  pruned in place, so memory stays bounded regardless of uptime.

---

## 11. Design decisions and trade-offs

| Decision | Alternative | Why this way |
|---|---|---|
| ~4-chars/token estimator (`_approx_tokens`) | tiktoken per model | provider-agnostic, zero-dependency, good enough to gate a *budget*; exact counts still come from the provider's usage chunk for telemetry |
| Prune per call as a view | compact state in place | the durable history stays complete for checkpoint/branch replay; pruning is cheap (sub-ms) and cache-friendly |
| Deterministic heuristic planner | LLM planner | no extra call on the hot path; the agent already reasons (see `decisions.md`) |
| Hashed bag-of-words embeddings | real embedding model | zero-config local RAG; `_embed` is one function to swap |
| SQLite checkpointer default | Postgres everywhere | zero-configuration durability for local use; Postgres is a config change, not a code change |
| `asyncio.to_thread` for tools | sync-in-async or worker pool | tools are blocking by nature (subprocess, network, files); one line per call keeps the event loop responsive without new infrastructure |
| Tombstone only after same-tool success | tombstone on timeout | a failure the model might still need to reason about must stay visible; resolution is the signal that it is now safe to forget |
| Content-addressed summary cache (SHA-256) | LRU by recency | identical blocks always produce byte-identical summaries; determinism matters more than eviction here |

---

## 12. Known limitations

Honest list — each is a deliberate scope boundary, not an oversight:

1. **Guardrails ≠ sandbox** (Section 8). No OS-level isolation ships with the
   project.
2. **Approximate tokens.** The 4-chars/token estimate can mis-gate the budget by
   a few percent on non-English or code-heavy content; provider telemetry still
   reports exact usage.
3. **AST gate is syntactic.** It blocks known-dangerous *shapes*; relative
   imports (`from .ctypes import …`) resolve to an empty module root and pass,
   and novel dangerous patterns are only caught if they match the tables.
4. **Single-node deployment.** One process, one checkpointer; no horizontal
   scaling story yet.
5. **RRF k is fixed at 60** and top-k defaults are static per tool; no
   query-adaptive retrieval tuning.
6. **Tombstone markers are themselves summarizable** once over budget — the
   marker shrinks further but never disappears before the turn's end.
7. **No CI pipeline** yet; the suite (`python -m pytest`, 80 tests) and the
   benchmark (`python -m benchmarks.benchmark_context_pruning`) are local
   commands.

---

## 13. Module map

| Path | Responsibility |
|---|---|
| `server/main.py`, `server/routes/` | FastAPI app, WS + REST + SSE, static UI |
| `server/dependencies.py` | checkpointer wiring, rolling token telemetry |
| `engine/graph.py` | graph build, stream runner, branch seeding |
| `engine/state.py` | `AgentState` schema |
| `engine/nodes/` | planner, agent (streaming), tools (dispatch), evaluator/recovery |
| `engine/pruner.py` | tombstoning, truncation, budget summarization |
| `rag/vectorstore.py`, `rag/reranker.py` | hashed embeddings, keyword search, RRF |
| `tools/` | web_search, python runner, file I/O, knowledge base, registry |
| `tools/security.py` | path jail, AST gate, DLP masking |
| `benchmarks/` | context-pruning token benchmark |
| `tests/` | 80 tests: engine, pruner, RAG, security, config, benchmark invariants |
| `web_ui/` | SVG tree canvas, WS client, Shadcn-style theme |
