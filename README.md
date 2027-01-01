# CogniTree — Stateful, Branching AI Agent Workspace

[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph%20StateGraph-blue?logo=python)](https://github.com/langchain-ai/langgraph)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%26%20Uvicorn-009688?logo=fastapi)](https://fastapi.tiangolo.com)
[![Ollama](https://img.shields.io/badge/LLM-Local%20Ollama%20(Free)-000000?logo=ollama)](https://ollama.com)
[![SQLite](https://img.shields.io/badge/Checkpoints-SQLite%20(WAL)-003B57?logo=sqlite)](https://www.sqlite.org)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python)](https://www.python.org)

> **CogniTree** is a local-first, stateful AI agent workspace built with an async
> **FastAPI** gateway, a multi-node **LangGraph** engine, durable **SQLite**
> checkpoints, copy-on-fork conversation branching, context pruning, local hybrid
> retrieval with Reciprocal Rank Fusion (RRF), defense-in-depth tool guardrails,
> and an interactive **vanilla JavaScript SVG decision-tree canvas**. It runs
> against local **Ollama** (`qwen2.5:7b`) out of the box, or an OpenAI model when
> `OPENAI_API_KEY` is set.

---

## 📌 Project Status & Scope

CogniTree is a single-node engineering prototype for local development. This
table is the source of truth for what is implemented today:

| Area | Implemented | Not implemented / out of scope |
|---|---|---|
| **Agent graph** | LangGraph `StateGraph`: `planner → agent → should_continue → tools \| recovery \| END`, with `tools/recovery → agent` edges. A two-strike recovery loop breaks repeated tool failures. | The registered `evaluator` node is a no-op placeholder and has no edges; answer-quality scoring is not implemented. The planner is a deterministic keyword/length heuristic, not an LLM planner. |
| **Streaming gateway** | WebSocket `/ws` with `token`, `tool_start`, `tool_done`, `done` (carrying a real `checkpoint_id`), `error`, and `ping`/`pong`. REST: `/health`, `/api/telemetry`, OpenAPI docs. | No SSE endpoint. WebSocket payloads are parsed with raw `json.loads` (no dedicated Pydantic event schema). No authentication, authorization, or tenant isolation. |
| **Persistence** | `AsyncSqliteSaver` at `CHECKPOINT_DB` (SQLite WAL) opened in the FastAPI lifespan, with a `MemorySaver` fallback if SQLite cannot be opened. | No PostgreSQL/pgvector checkpointer backend. |
| **Branching** | `branch_from: {thread_id, checkpoint_id}` forks the state of a completed turn into a new thread via `aget_state` + `aupdate_state`; the source thread is untouched. | Branching requires a completed turn with a stored `checkpoint_id`. |
| **Context pruning** | Failed tool outputs are tombstoned after a later success of the same tool, bulky outputs are truncated (2,000-char cap), and long histories are compacted to a ~4,000-token estimated budget. Summaries are cached by SHA-256 of the block. | Token counts are approximate (~4 chars/token), not tokenizer-exact. |
| **Retrieval (RAG)** | Lazy, mtime-checked index of `.md`/`.txt` files under `AGENT_KB_DIR`; 1,200-char chunks; in-memory `SimpleVectorStore` with deterministic 256-dimensional hashed bag-of-words embeddings, exact term-overlap keyword search, and RRF (`k=60`). | Not a vector database and not semantic embeddings from a trained model. No persistence of the index across restarts and no chunk overlap. No pgvector implementation ships in the codebase. |
| **Tools** | `read_file`, `write_file`, `web_search` (DuckDuckGo/ddgs), `run_local_python_script` (AST check + `python -I` subprocess + 10s timeout + stripped env), `search_knowledge_base`. Blocking tools are dispatched one at a time via `asyncio.to_thread` to keep the event loop responsive. | Tool calls run sequentially within a turn, not concurrently. |
| **Security** | Path jail using `realpath`/`commonpath` plus a forbidden-path list; AST gate for dangerous calls/imports; DLP regex redaction of common secret formats; subprocess environment stripping. | These are guardrails, **not a hardened sandbox**. The path jail does not constrain code executed by the Python tool. Do not run untrusted code or expose the server publicly without OS-level isolation. |
| **Frontend** | Vanilla HTML/CSS/JS UI at `/ui`: SVG tree canvas with Bezier connectors, WebSocket streaming, time-travel branching. | No framework/build step, automated UI tests, or hosted demo. |
| **Quality** | 80 offline tests (`python -m pytest`) with the LLM faked, plus a reproducible context-pruning benchmark. | No CI pipeline, Docker image, or deployment configuration. |

---

## 🌟 Why CogniTree?

Traditional AI assistants force users into linear, fragile chat threads where
context bloat burns tokens and dead-end tool failures pollute reasoning.
CogniTree explores a tree-native alternative:

- 🌿 **Interactive Decision Tree Canvas**: Explore parallel lines of reasoning on
  an SVG canvas and fork a new branch from any completed turn.
- 🦙 **Local-First Default**: Uses Ollama (`qwen2.5:7b`) with no API key required,
  or an OpenAI model when `OPENAI_API_KEY` is set.
- ✂️ **Dynamic Context Pruning**: Tombstones resolved failed tool outputs,
  truncates bulky outputs, and compacts historical turns to stay inside a token
  budget.
- 🔍 **Hybrid Local Retrieval & RRF**: Merges cosine similarity over hashed
  bag-of-words vectors with exact term-overlap keyword search.
- 💾 **Durable Checkpoints**: SQLite persistence (`AsyncSqliteSaver`) preserves
  conversation state across server restarts.
- 🔒 **Defense-in-Depth Guardrails**: Workspace path jailing, AST static checks,
  and DLP secret masking—with documented limitations.

---

## 🏛️ System Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Web UI (web_ui/, /ui)                    │
│  - Vanilla JavaScript (ES6+) + CSS, no build step           │
│  - SVG decision tree with Bezier connectors                 │
│  - WebSocket streaming + branch-from-checkpoint UI          │
└──────────────────────────────┬──────────────────────────────┘
                               │ ws://localhost:8765/ws
┌──────────────────────────────▼──────────────────────────────┐
│             FastAPI Gateway (python_backend/server)         │
│  main.py, routes/ws.py, routes/rest.py                      │
│  - WebSocket events: token, tool_start, tool_done,          │
│    done (with checkpoint_id), error                         │
│  - REST: /health, /api/telemetry, OpenAPI docs              │
│  - Rolling in-memory 5h/24h token telemetry                 │
└──────────────────────────────┬──────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────┐
│           LangGraph Engine (python_backend/engine)          │
│  planner → agent → should_continue                          │
│             ├──→ tools ──┐                                  │
│             ├──→ recovery┤                                  │
│             └──→ END     │                                  │
│             agent ←──────┘                                  │
│  - Context pruning before each model call                   │
│  - Token streaming via AsyncOpenAI-compatible client        │
│  - Blocking tools dispatched with asyncio.to_thread         │
└───────┬──────────────────────┬──────────────────────┬───────┘
        │                      │                      │
┌───────▼──────────┐ ┌─────────▼──────────┐ ┌─────────▼───────┐
│ Checkpoints      │ │ Retrieval (RAG)    │ │ Tool suite      │
│ AsyncSqliteSaver │ │ In-memory store    │ │ read/write file │
│ (MemorySaver     │ │ 256-d hashed BoW   │ │ web search      │
│  fallback)       │ │ + keyword + RRF    │ │ Python subproc  │
│                  │ │                    │ │ knowledge base  │
└──────────────────┘ └────────────────────┘ └─────────────────┘
```

> Component-by-component deep-dive — request lifecycle, pruning pipeline, RRF
> worked example, checkpoint/branching semantics, and trade-offs — lives in
> [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## ⚡ Key Engineering Highlights

### 1. Multi-Node LangGraph Loop & Model Flexibility
- **`planner`**: Deterministic heuristic that detects likely multi-step requests
  and injects a short plan into the agent's system prompt. It also resets
  per-turn iteration/recovery/failure counters. Simple prompts skip planning.
- **`agent`**: Streams tokens via an OpenAI-compatible API targeting local
  **Ollama** (`qwen2.5:7b`) or OpenAI cloud when a key is configured. Tool-call
  argument fragments are accumulated across stream chunks.
- **`should_continue`**: Conditional router in `evaluator.py`. Sends tool calls
  to `tools`, repeated failing tool rounds to `recovery`, and final answers to
  `END`. A hard iteration cap prevents infinite loops.
- **`tools`**: Sequentially dispatches requested tools on worker threads using
  `asyncio.to_thread` so blocking file/network/subprocess work does not freeze
  the FastAPI event loop. Emits `tool_start`/`tool_done` events.
- **`recovery`**: After two consecutive all-failed tool rounds, injects
  reflection guidance and resets the failure counter. After two recovery
  strikes the turn ends.
- **`evaluator`**: Registered no-op placeholder, currently unwired.

### 2. Algorithmic Context Pruning & Tombstoning
- **Dead-end Tombstoning**: Verbose failed tool outputs are replaced with
  single-line tombstones once a later call to the same tool succeeds, preventing
  repetitive failure context from dominating prompts.
- **Bulky Output Truncation**: Tool outputs are capped at 2,000 characters with
  head/tail snippets and reduction markers.
- **Budget Summarization**: When the estimated prompt exceeds the ~4,000-token
  budget, older blocks are progressively summarized. Summaries are cached using
  deterministic SHA-256 block keys.
- **Non-destructive view**: Pruning happens on the message view passed to the
  model; the stored checkpoint history remains intact for branching.

### 3. Hybrid Local Retrieval with Reciprocal Rank Fusion (RRF)
- **Zero-config local store**: Deterministic 256-dimensional hashed
  bag-of-words embeddings over `.md`/`.txt` files in `AGENT_KB_DIR`; no API or
  database required.
- **Lexical search**: Exact token-overlap scoring over the same chunks.
- **Reciprocal Rank Fusion (RRF)**: Merges the vector and keyword rankings:
  $$RRF(d) = \sum_{m \in M} \frac{1}{60 + \text{rank}_m(d)}$$
- **Upgrade path**: `_embed` is isolated in `rag/vectorstore.py`, so a real
  embedding model or vector database can replace the local store without
  changing tool callers. It is not implemented today.

### 4. Structured Logging & Telemetry
- Centralized `logging` format: `[TIMESTAMP] [LOG_LEVEL] [MODULE] Message`.
- Operational logs track graph initialization, node transitions, tool calls,
  security checks, and durations.
- In-memory rolling 5-hour and 24-hour token telemetry exposed at
  `/api/telemetry` (recorded when the model provider returns usage stats).

---

## 📊 Benchmarks — measured, reproducible

`python -m benchmarks.benchmark_context_pruning` replays deterministic
conversation scenarios and measures **cumulative prompt tokens** (the sum over
every model call) with the pruner on vs. off, using production defaults
(4,000-token budget, 2,000-char truncation cap):

| Scenario | Model calls | Raw tokens | Pruned tokens | Reduction | Peak prompt raw → pruned |
|---|---:|---:|---:|---:|---|
| agentic debugging (fail→retry) | 28 | 68,482 | 48,743 | **28.8%** | 4,789 → 3,380 |
| bulky tool outputs | 18 | 275,728 | 55,310 | **79.9%** | 36,523 → 3,948 |
| long history (20 turns) | 47 | 139,961 | 124,094 | 11.3% | 5,899 → 4,058 |
| **mixed workload (headline)** | 46 | 662,457 | 145,768 | **78.0%** | 34,878 → 3,999 |

Pruning overhead on the mixed-workload replay: mean **0.53 ms** (median 0.46 ms,
p95 1.33 ms, max 1.50 ms) per model call. Stage attribution (tombstoning vs.
truncation vs. summarization), cache measurements, and the raw run report:
[`benchmarks/results/context_pruning_benchmark.md`](benchmarks/results/context_pruning_benchmark.md).

---

## 🛠️ Built-in Tool Suite & Security Guardrails

| Tool | Capabilities |
|---|---|
| `web_search` | Live internet search via DuckDuckGo / `ddgs` |
| `run_local_python_script` | AST-checked Python execution in a `python -I` subprocess with a 10s timeout and stripped environment |
| `read_file` / `write_file` | Filesystem operations confined to `AGENT_WORK_DIR` by the path jail |
| `search_knowledge_base` | Local hybrid vector + keyword retrieval over `AGENT_KB_DIR` |

Tool calls within a turn execute sequentially. Output from web search, the
Python runner, and the knowledge base passes through DLP secret masking.

### 🔒 Defense-in-Depth Guardrails (`security.py`)
- **Workspace Path Jail (`is_path_safe`)**: Resolves paths with `realpath` and
  checks containment with `commonpath` so `..` and symlink escapes are rejected.
- **System Path Blocklist**: Rejects sensitive patterns such as `.ssh`, `.aws`,
  `.env`, `/etc/`, and `Windows\System32`.
- **AST Static Code Analysis (`check_python_ast`)**: Pre-execution AST inspection
  blocks dangerous modules (`ctypes`, `pty`, `winreg`, `subprocess`, `socket`,
  etc.) and dynamic execution primitives (`eval`, `exec`, `compile`,
  `__import__`).
- **DLP Secret Masking (`sanitize_output`)**: Regex redaction of OpenAI, GitHub,
  and AWS keys or private-key blocks in tool output.

Guardrails raise the cost of accidental or prompt-injected dangerous actions;
they are **not** a sandbox. The AST gate is syntactic and the path jail does not
confine code run by the Python tool. See
[Security Trust Model](#-security-trust-model) and
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## 🚀 Quickstart

### Prerequisites
- Python 3.11+
- [Ollama](https://ollama.com) for free local model execution (or an
  `OPENAI_API_KEY` for cloud models)

### 1. Model Setup (Ollama)
```bash
# Pull local model (free execution)
ollama pull qwen2.5:7b
```

### 2. Local Environment Setup & Execution
```bash
# Navigate to project folder
cd ~/Desktop/cognitree

# Create & activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Start FastAPI server & Web UI
python python_backend/server/main.py
```

### 3. Access Web UI Canvas
Open **`http://localhost:8765/ui`** in your browser. REST health check:
`http://localhost:8765/health`; token telemetry:
`http://localhost:8765/api/telemetry`.

---

## ⚙️ Configuration

Configuration is loaded automatically at startup (highest priority first):

1. Environment variables already set in your shell
2. `.env` in the project root (copy from [`.env.example`](.env.example))
3. `config.json` in the project root (copy from [`config.template.json`](config.template.json))

Key settings:

| Variable | Default | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | empty | When set, uses OpenAI cloud instead of local Ollama |
| `MODEL` | `gpt-4o-mini` (code default; `.env.example` uses `gpt-4o`) | Cloud model name |
| `OLLAMA_HOST` / `OLLAMA_MODEL` | `http://localhost:11434/v1` / `qwen2.5:7b` | Local model endpoint |
| `AGENT_WORK_DIR` | `./workspace` | Filesystem jail for file tools |
| `AGENT_KB_DIR` | `./workspace/knowledge` | Local RAG knowledge folder (`.md` / `.txt`) |
| `CHECKPOINT_DB` | `python_backend/storage/checkpoints.sqlite` | Durable LangGraph checkpoints |
| `PORT` | `8765` | HTTP/WebSocket port |
| `CORS_ORIGINS` | `*` | Comma-separated allowed browser origins |

### Local Knowledge Base (RAG)

Drop `.md` or `.txt` files into `workspace/knowledge/` (or `AGENT_KB_DIR`). The
agent can then call `search_knowledge_base`; files are chunked at 1,200 chars and
lazily re-indexed when paths or modification times change. Retrieval fuses
hashed-embedding vector similarity and keyword overlap with RRF. No external
embedding API or database is required. The index is in memory and rebuilt when
the server restarts.

---

## 🧪 Testing

```bash
source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
```

The suite (80 tests) covers security guardrails (path jail, AST gate, DLP masking
including a private-key regression test), context pruning boundaries and
protection windows, the RRF formula, hybrid RAG, config precedence, token
telemetry, the tool-call loop, planner injection, checkpoint-based branching, and
benchmark invariants (pruning must never *increase* prompt tokens). LLM calls are
faked in tests, so no network or Ollama is required.

---

## 🔒 Security Trust Model

The guardrails are **defense-in-depth, not a hardened sandbox**. They block
common accidents and prompt-injected actions (path traversal/symlink escape,
dangerous AST nodes, obvious process/socket primitives, hard-coded secret
leaks). The AST check is syntactic, and filesystem confinement applies to the
`read_file`/`write_file` tools — not to arbitrary code executed by the Python
tool. Do not run untrusted code or expose the server to the public internet:
there is no authentication or OS-level sandbox (container, VM, seccomp, or
similar).

---

## 📋 Tech Stack

| Layer | Technologies |
|---|---|
| **Frontend UI** | HTML5, Vanilla JavaScript (ES6+), SVG Bezier Canvas, custom CSS |
| **Backend Gateway** | FastAPI, Uvicorn, WebSockets, JSON messages |
| **Agent Core** | LangGraph, LangChain Core, OpenAI Python SDK (AsyncOpenAI) |
| **Local LLM Engine** | Ollama (`qwen2.5:7b`), AsyncOpenAI client compatibility |
| **Data & Retrieval** | LangGraph `AsyncSqliteSaver` (SQLite WAL), in-memory hashed-embedding + keyword hybrid retrieval, RRF fusion |
| **Security & Utilities** | AST Static Analysis, Python `-I` subprocess isolation, DLP Regex Masking, DuckDuckGo Search |

---

## 📄 License

No license file is currently included in this repository.
