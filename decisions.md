# Design Decisions

This document records important architectural and implementation decisions for CogniTree.

## Decision format

Each entry should capture:

- Date
- Status
- Decision
- Context
- Consequences

## 2026-09-23: Keep planning deterministic for now

**Status:** Provisional

**Decision:** Keep the planner as a lightweight, deterministic heuristic instead of making an LLM call for every request.

**Context:** The main agent already performs reasoning and tool selection. An additional planner LLM call would add latency, cost, and another failure point, especially for simple conversations. The current planner identifies likely multi-step requests using message length and action keywords, then initializes a generic execution plan.

**Consequences:**

- Simple requests avoid an unnecessary model call.
- Planning remains predictable and inexpensive.
- The current planner is only a heuristic prototype, not an LLM-backed planner.
- The generated plan must eventually be passed into the agent context if it is expected to influence execution.
- The heuristic and its limitations should be covered by tests.

**Revisit when:** Complex tasks require more reliable decomposition, the heuristic produces poor routing decisions, or evaluation shows that planning improves task success enough to justify its extra latency and cost.

## 2026-12-09: Durable SQLite checkpoints as the default

**Status:** Accepted

**Decision:** Compile the graph with `AsyncSqliteSaver` at server startup, storing checkpoints at `CHECKPOINT_DB` (default `python_backend/storage/checkpoints.sqlite`). Fall back to `MemorySaver` only if the SQLite saver cannot be opened.

**Context:** The README promised durable, zero-crash state but the runtime used an in-process `MemorySaver`, so all history was lost on restart.

**Consequences:**
- Conversations survive server restarts.
- The server must be started through the FastAPI app (lifespan) to get persistence; importing the graph directly still yields an in-memory fallback for tests/examples.
- `langgraph-checkpoint-sqlite` is now a required dependency.

## 2026-12-09: Branches are seeded from real checkpoints

**Status:** Accepted

**Decision:** The `done` WebSocket event returns the real LangGraph `checkpoint_id`. Branching copies the source checkpoint's state into a new thread with `graph.aupdate_state` before running the first branch turn.

**Context:** The UI previously sent a `Date.now()` node id as `checkpoint_id`. LangGraph ignored the unknown id, so "time travel" silently started a blank conversation with no memory.

**Consequences:**
- Time-travel branching preserves the full conversation/plan state.
- The UI must keep a node → `{thread_id, checkpoint_id}` map; a node cannot be branched until its turn completes.
- Each branch uses a fresh thread id so branches never pollute one another.

## 2026-12-09: Recovery is driven by consecutive tool failures

**Status:** Accepted

**Decision:** The tools node counts consecutive all-failed tool rounds in `tool_failures`. The router sends the agent to `recovery` after two failing rounds, and recovery resets the counter, increments `recovery_count`, and injects reflection guidance. After two recovery strikes the turn ends.

**Context:** The old router only entered recovery when `recovery_count >= 2`, but nothing ever incremented `recovery_count`, so repeated tool failures looped until the iteration cap.

**Consequences:**
- Failing tool loops are broken deliberately and observably.
- Per-turn counters are reset by the planner at the start of every user turn.

## 2026-12-09: Planner output is injected into the agent prompt

**Status:** Accepted

**Decision:** When the deterministic planner produces steps, they are appended to the agent's system prompt.

**Context:** `decisions.md` already noted that the generated plan was never passed into the agent context, making it dead output.

**Consequences:**
- Simple chats still skip planning.
- The plan now actually influences execution without adding an extra LLM call.
