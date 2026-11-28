# ADR 0024: Agent run persistence and per-call accounting

* Status: Accepted (M3, 2026-11-28)

## Decision
* **Tables (migration `0005`):**
  * `agent_runs`: one per agent answer; status, `stop_reason`, counters, cost and limits.
    Linked to its assistant message.
  * `agent_steps`: one per model call or tool call; validated input, a result summary
    (counts, documents and pages), tokens, cost and duration.
  * `messages.mode` is `rag` or `agent`.
* **Not stored:** model reasoning or passage text in steps. A model step keeps only the
  short visible note written before tool calls (≤ 2,000 characters).
* **Ledger:**
  * Every model call has its own `llm_usage` row (`kind = agent`, `run_id`).
  * The first call is reserved at admission, so an exhausted budget is a 429 before the
    stream starts. Later calls are reserved before they start; all are settled with the
    actual cost.
  * Cancelled or failed calls keep their reservation; usage is unknown.
  * **Exception (audit A2):** a request rejected with an HTTP error before any stream
    event is not billed by Anthropic, so its reservation is released (cost 0). This also
    applies in RAG mode and extraction.
* **Transactions:**
  * Admission is one transaction under the budget lock: busy check, budget, user and
    assistant rows, the first reservation, and the run row.
  * Steps are written in short transactions between model calls, and tool steps as each
    tool finishes. **No transaction is open during a model call** (tested with
    `pg_stat_activity`).
* **Trace consistency (audit A3, A4):**
  * A model call cancelled in flight is recorded as a `cancelled` step.
  * Run counters and cost only move up (`GREATEST`), because parallel steps commit in any
    order.
* **Outcomes:**
  * `complete`, `limit_reached` (a limit ended tool use; the answer may still be
    complete), `failed`, `cancelled`, and `interrupted` (startup recovery, like messages).
  * A run that is never started (client gone before the first byte) is `cancelled` and its
    reservation is set to 0.

## Consequences
* \+ The trace survives reloads and crashes, and spend survives conversation deletion.
* − No resume after a crash: the run is marked `interrupted` and the user asks again. A
  checkpointer is the M4+ option if resumable runs are needed.
