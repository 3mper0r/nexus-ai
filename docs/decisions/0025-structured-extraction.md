# ADR 0025: Structured extraction with validated page provenance

* Status: Accepted (M3, 2026-11-28)

## Decision
* `POST /api/v1/documents/{id}/extract` (`focus` optional, ≤ 300 chars) returns
  `{facts: [{fact, page}], pages_covered, truncated, dropped_facts, model, usage, cost_usd}`.
* **Structured output:** `output_config.format`, via LangChain
  `with_structured_output(ExtractionOutput, method="json_schema", include_raw=True)`, with
  Pydantic validation.
  * LangChain's default method forces a tool call, which Sonnet 5.5 rejects.
  * The output schema has no constraints (unsupported); bounds are enforced afterwards
    (≤ 30 facts, ≤ 500 chars, deduplicated).
* **Provenance:**
  * JSON outputs cannot be combined with citations (400), so each fact carries a `page`.
  * Facts on a page that was not sent are **dropped and counted**.
  * Page tags in document text are defused, so the document cannot forge pages.
* **Input:**
  * Whole pages in order, up to 24,000 characters; an oversized first page is cut, never
    dropped (audit A7). `truncated`, `char_budget` and `chars_sent` report it.
  * The limit is shown in the UI before sending (A8).
  * Document text is untrusted data.
* **Budget:** a ledger reservation (`kind = extract`) under the lock, settled with the
  actual cost; a shared generation slot; no transaction during the call.
* **Errors:** 404, 409 (not ready), 429 (`llm_busy` or `llm_budget_exceeded`), 503 (no key),
  422 `extraction_refused`, 502 `extraction_failed` (schema-invalid or cut off).
* **UI:** "Key facts" on ready documents (Server Action, so the origin check is built in).
  Shows facts with page chips, dropped count and cost.

## Consequences
* \+ Every fact has a page we sent; invented pages cannot reach the UI.
* − The page is checked, the wording is not: a fact can misquote its page. Native
  citations would require a non-JSON answer.
