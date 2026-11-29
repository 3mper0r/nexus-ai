# ADR 0030: Answer evaluation with RAGAS: one hard cap, a guarded judge, outside CI

* Status: Accepted (M4, 2026-11-29)

## Context
Approved decisions 4, 5 and 9: Sonnet 5.5 as the RAGAS judge, at most $0.50 per run,
evaluation dependencies isolated from the API and CI. RAGAS issues several judge
requests per metric (instructor retries up to 4×, spike S6), hard-depends on OpenAI and
LangChain community packages, and sends usage analytics by default (spike S8).

## Decision
* **One `EvalBudget` per run** covers answers, agent runs, judge requests and retries. A
  call starts only if its **worst case** still fits: a RAG answer's full-context
  reservation, an agent run's own cap (`AGENT_RUN_BUDGET_USD`), a judge request's input
  size plus maximum output. Calls that do not fit are listed as skipped; the judge stops
  cleanly and lists incomplete samples. `EVAL_REUSE=<report>` judges earlier answers again
  and **carries that run's spend over**, so answers and judge stay under one cap.
* **Guarded judge HTTP** (httpx event hooks on the Anthropic client RAGAS uses):
  * host must be `api.anthropic.com`;
  * worst case must fit the cap, then a ledger reservation (`llm_usage.kind = 'eval'`,
    migration 0006) is taken under the daily-budget lock;
  * the response's usage settles it; an HTTP error (not billed) is released; a request
    without a response keeps its worst case;
  * a refusal is **sticky** and recorded on the guard, because the SDK wraps hook
    exceptions into a retried `APIConnectionError` (audit finding).
* **Reconciliation:** the report includes the database ledger per kind; the test asserts
  that the run's own accounting is never below the ledger.
* **Cache** of judge scores, keyed by SHA-256 of (metric version, installed ragas
  version, judge model, metric, inputs); written atomically; only real numbers are
  cached.
* **Embeddings** for answer relevancy come from the local e5 model (no OpenAI calls).
  `RAGAS_DO_NOT_TRACK=true` is set before ragas is imported (tested).
* **Outside CI:** ragas lives in the `eval` dependency group, never installed by `uv sync
  --locked`; nothing in `nexus_api` imports it outside `judge()` (tested). The paid run
  is only `make eval-answers` (`EVAL_ANSWERS_CONFIRM=1`, marker `eval`, excluded from
  `make test-llm` and `test-model`). Reports always go to `eval/results/` (git-ignored),
  also when a run fails.

## Consequences
* \+ The cap holds even if every call costs its maximum; spend is in the same ledger as
  the product's.
* − Worst-case gating is conservative: in the baseline, the judge covered 4 of 10 eligible
  answers before the next worst case no longer fit (about $0.08 per fully judged answer
  with 8 contexts). Full coverage needs a separately approved judge-only budget.
* − Same-model bias: judge scores are for comparing our own variants, next to the
  deterministic checks, not absolute quality.
