# ADR 0032: Per-user ownership enforced in services and SQL; per-user daily budget

* Status: Accepted (M5, 2026-11-29; D6, D8, requirements A2 and A4)

## Decision
* `documents.owner_id` and `conversations.owner_id` (NOT NULL, foreign keys). Chunks,
  messages, agent runs and steps inherit ownership through their parent.
  `llm_usage.user_id` records whose spend a row is.
* **Every request-scoped repository function takes `owner_id` as a required keyword and
  filters on it in SQL.** Covered:
  * get, list and delete of documents;
  * dedup lookup and insert, which becomes unique per `(owner_id, sha256)`;
  * the vector query (`Document.owner_id` in the HNSW search, with `document_ids` only
    narrowing it);
  * conversations, history and admission;
  * extraction;
  * the three agent tools;
  * MCP tools and resources (ADR 0033).

  Another user's id behaves exactly like a missing one (404, "no ready document").
* **Identity comes from the validated session** (`Principal`) and flows as a parameter:
  route → service → repository, and run → tool executor (`execute(..., owner_id=)`). It
  is never read from a request body, a query parameter or a model's tool arguments; the
  tool schemas have no such field and reject unknown fields.
* **Admission re-checks ownership under the budget lock**, in the same transaction
  that inserts the turn and the reservation.
* **Budgets:** each reservation must fit **both** the global day
  (`LLM_DAILY_BUDGET_USD`) and the user's day (`USER_DAILY_BUDGET_USD`, $0.50). Both
  are checked in **one** transaction under the existing advisory lock, for RAG answers,
  every agent call and extraction. Settlement and cancellation update the same ledger
  row, so both sums stay exact. Evaluation rows (`kind = eval`) have no user: they count
  toward the global day only, and their own $0.50 cap and guard are unchanged.
* `/llm/status` reports the user's own spend and cap next to the global budget.
* Ingestion and recovery act on document ids that came from owned rows or from startup
  recovery; they never take ids from a request.

## Verification
* An isolation matrix with two real users and real sessions (`test_isolation.py`):
  documents, extraction, dedup, search and the `document_ids` filter, conversations,
  RAG and agent answers, all three tools including `read_pages` with the other user's
  id, a smuggled `owner_id`, and per-user spend.
* Mutation check: removing the owner filter from the vector query or from `read_pages`
  makes three of these tests fail.
* Concurrent admissions for two users against both limits (`test_budgets.py`).

## Consequences
* \+ A forgotten filter is a type error (required keyword), and the remaining risk is
  covered by the matrix.
* − The global budget is shared: one user can still use up the instance's day within
  their own cap if many users are active. The UI shows both meters.
