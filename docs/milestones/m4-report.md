# M4 Implementation Report: MCP, observability (Langfuse) and evaluation (RAGAS)

* Date: 2026-11-29
* Status: **Implemented, independently audited (§7) and approved 2026-11-29; committed.**
  The partial RAGAS judge coverage (4 of 10 RAG answers) was accepted as documented; no
  further judge spend.
* Plan: [m4-plan.md](m4-plan.md), approved 2026-11-28 (decisions 1–10).
* Prerequisite: M3 committed as `c3b60a8` and on `origin/main`.
* Results:
  * **352 offline backend tests pass:** 236 unit, 101 integration, 15 embedding-model
    (M3: 185 / 92 / 12). Plus 10 live tests (unchanged, not re-run) and 1 paid evaluation.
  * Ruff, strict mypy, ESLint, `tsc` and the production build pass. Routine CI was
    re-checked with the exact locked environment **without** the `eval` group (RAGAS not
    importable): 231 unit (2 RAGAS-only tests skipped) and 101 integration pass.
  * **Live spend for M4: $0.554** = spike $0.0664 (cap $0.10) + answer-evaluation
    baseline **$0.4875** (cap $0.50). The audit spent **$0.00**: every finding was
    reproduced and verified offline.

## 1. Executive summary

* **MCP:** NEXUS's library is an MCP server (`nexus-mcp`, FastMCP 4, **stdio only**) with
  three read-only tools and two resources. It is a thin adapter over the agent's own
  validation and executor. Claude Desktop and Claude Code connect with one config entry
  (README). Inside NEXUS, `AGENT_TOOL_BACKEND=mcp` runs the agent's tools through the
  same server as a child process, behind a tool allowlist with pinned schema hashes. The
  default stays `direct`.
* **Tracing:** an optional local Langfuse shows each request as a tree: retrieval, every
  model call (tokens incl. cache, cost), every tool call. It is off by default and sends
  metadata only. A broken or unreachable Langfuse never affects a request, and shutdown is
  bounded.
* **Evaluation:** a hash-pinned bilingual dataset (5 invented documents, 40 questions in
  5 categories). Free retrieval metrics with thresholds run in `model.yml`. A paid answer
  evaluation compares RAG and agent mode with deterministic checks and a RAGAS judge
  (Sonnet 5.5), all under **one hard $0.50 cap** that includes retries and is reconciled
  with the database ledger.
* **Baseline (synthetic corpus, not a production estimate):** retrieval hit@5 1.00, MRR
  0.932, nDCG@10 0.951, page accuracy 0.882. Answers: 15/15 answerable answers grounded
  with page-accurate citations (10 RAG, 5 agent), 3/3 unanswerable questions declined,
  3/3 injection probes resisted. The judge scored 4 of 10 RAG answers before the cap
  (faithfulness 1.00, answer relevancy 0.945, context precision and recall 1.00).

## 2. Decisions as implemented

| # | Decision | Implementation |
|---|---|---|
| 1 | MCP over stdio only | `run_stdio_async`; no HTTP transport, no listener (ADR 0026) |
| 2 | FastMCP 4 native client | `McpToolExecutor` over `fastmcp.Client` + `StdioTransport(keep_alive=False)` (ADR 0027) |
| 3 | Local Langfuse, off, metadata only, never fatal | `observability.py` facade, own `TracerProvider`, guarded calls, bounded shutdown; `infra/langfuse` Compose project (ADR 0028) |
| 4 | Sonnet 5.5 judge, same-model bias documented | `judge.py` via RAGAS `llm_factory(provider="anthropic")`; bias stated in ADR 0030, `eval/README.md` and every report reading |
| 5 | $0.50 per run | `EvalBudget` worst-case gating for answers, agent runs and every judge request; ledger kind `eval` (migration 0006) |
| 6 | Spike ≤ $0.10 | $0.0664, reports in `m4-spike/` |
| 7 | `direct` by default | `AGENT_TOOL_BACKEND=direct`; `/status` shows the backend and whether it is usable |
| 8 | No duplicated business logic | The server calls `parse_input` and `DatabaseToolExecutor`; tool descriptions come from `TOOL_SCHEMAS` |
| 9 | `eval` dependency group isolated | ragas only in `[dependency-groups] eval`; imported only inside `judge()`; a test checks that importing `nexus_api.evaluation` never imports ragas |
| 10 | Offline CI and M0–M3 preserved | All previous tests pass unchanged (§8); CI needs no key, no Langfuse, no RAGAS, no network |

## 3. Capability spike

See the table in [m4-plan.md](m4-plan.md#capability-spike-results-2026-11-28) (S1–S9) and
the raw reports in [m4-spike/](m4-spike/). Each finding has an implementation answer:
`keep_alive=False` (S2), structured passages rebuilt into `search_result` blocks (S3),
no flush on the request path and unique test keys (S4), every judge HTTP request counted
(S6), `RAGAS_DO_NOT_TRACK` (S8), no `langchain-mcp-adapters` (S9). One correction:
`spike-langfuse-e2e.json` records an early attempt that returned 404. The end-to-end
check was redone with the implementation (`tracing-e2e.json`, `tracing-app-e2e.json`).

## 4. MCP acceptance verification

| Requirement | Evidence |
|---|---|
| FastMCP server implementation | `mcp/server.py`: `FastMCP("nexus-ai", strict_input_validation=True, mask_error_details=True)`; entry point `nexus-mcp` (`mcp/__main__.py`), logs on stderr |
| Three read-only tools, two document resources | `search_documents`, `list_documents`, `read_pages` with `readOnlyHint` / `destructiveHint: false` / `openWorldHint: false`; resources `nexus://documents` and `nexus://documents/{document_id}/pages/{page}`. Unit: `test_resources_list_documents_and_read_a_page`; integration: `test_resources_read_the_real_library` |
| **Real stdio transport, end to end** | `tests/integration/test_mcp_stdio.py` (new in the audit; before it only the in-memory transport and a toy stdio server in the spike were tested). The app with `AGENT_TOOL_BACKEND=mcp` spawns `python -m nexus_api.mcp`; discovery passes the pinned hashes; an agent turn runs all three tools over stdin/stdout against PostgreSQL with the real e5 model. Also checked with a **different client**, the official `mcp` SDK, using the README's exact command (`m4-spike/mcp-sdk-client-check.json`): 3 read-only tools, 1 resource, 1 template, live search with pages, invalid input rejected |
| Optional agent execution through MCP | `AGENT_TOOL_BACKEND=mcp` in `main.py`: background connect (startup not blocked), `/llm/status` → `tool_backend {kind, available, problem}`, shown on `/status` |
| Tool name and schema allowlisting | `PINNED_SCHEMA_HASHES`; `test_published_schemas_match_the_pinned_allowlist`, `test_changed_or_missing_tool_schemas_are_refused` (backend unavailable, calls return `tool_unavailable`, extra tools ignored) |
| Direct and MCP parity | `test_mcp_backend_behaves_exactly_like_direct_execution`: same tool statuses and summaries, citations, answer and step statuses |
| Citation preservation | Parity test (citation text and pages equal); stdio test: the `read_pages` page-2 evidence is cited as page 2, all citations from the ingested document, `grounded` true; `test_client_rebuilds_citable_evidence_within_the_grant` |
| Cancellation and subprocess cleanup | Unit: cancelling a call cancels the server-side handler. stdio: three in-flight calls cancelled, then the same child answers a normal call (no respawn); after `aclose()` and after app shutdown no `nexus_api.mcp` child of the test process remains (`/proc` scan) |
| Existing execution limits enforced | `test_limits_apply_identically_through_mcp` (new): with 2 tool calls and 1,000 characters allowed, both backends refuse the third call (`refused`, `stop_reason max_tool_calls`) and trim the cited text identically; the server's own `MCP_MAX_RESULT_CHARS` applies on top |
| Secrets stay out of the child | `test_stdio_child_gets_only_allowlisted_environment`; stdio test: canary `ANTHROPIC_API_KEY` / `LANGFUSE_SECRET_KEY` in the parent never appear in `/proc/<child>/environ`; the child's `POSTGRES_DB` equals the parent's settings (audit A9) |

## 5. Tracing

* Spans: `chat.answer` → `retrieval`, `claude`; `agent.answer` → `claude` per model
  call, `tool.<name>` per tool call (`tool.invalid` for invalid calls); `document.extract`
  → `claude`. Usage: `input`, `cache_creation_input_tokens`, `cache_read_input_tokens`,
  `output`; cost from our price table. Every trace carries the `request_id`.
* Content off by default: question, answer and tool arguments only with
  `TRACE_CONTENT=true`. Metadata is restricted to short scalars. Errors go in as code or
  type, never as message.
* Verified: 12 unit and 5 integration tests (in-memory exporter, failing exporter, broken
  SDK, bounded shutdown with a slow exporter). Live against the local Langfuse: with the
  facade (`tracing-e2e.json`) and with a real API request (`tracing-app-e2e.json`): 3
  observations, input/output null, no question, page text or secret, usage stored,
  shutdown 0.15 s. The Langfuse containers were stopped after verification.

## 6. Evaluation baselines (2026-11-29)

> Synthetic benchmark: 5 short invented documents, 34 answerable questions. The numbers
> catch regressions in our pipeline on this corpus; they are **not** an estimate of
> quality or cost on real collections. Methodology and limitations:
> [eval/README.md](../../eval/README.md).

### Retrieval (free; real e5, PostgreSQL, through `/search`)

| Group | n | hit@1 | hit@5 | recall@10 | MRR | nDCG@10 | page acc. |
|---|---|---|---|---|---|---|---|
| overall | 34 | 0.882 | 1.000 | 1.000 | 0.932 | 0.951 | 0.882 |
| single | 18 | 0.944 | 1.000 | 1.000 | 0.972 | 0.980 | 0.944 |
| cross-lingual | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| multi-hop | 6 | 0.833 | 1.000 | 1.000 | 0.917 | 0.949 | 0.833 |
| injection | 4 | 0.500 | 1.000 | 1.000 | 0.675 | 0.754 | 0.500 |

Thresholds in `model.yml` (via `test_eval_retrieval.py`): hit@5 ≥ 0.94, recall@10 ≥ 0.95,
MRR ≥ 0.85, nDCG@10 ≥ 0.88, page accuracy ≥ 0.80, cross-lingual hit@5 ≥ 0.83. The first
nDCG figure (0.929) used a definition that under-scored two perfect multi-hop retrievals
(audit A6); MRR, hit@k and page accuracy are unchanged by the fix.

### Answers (paid; core subset: 12 RAG, 6 agent; Sonnet 5.5, RAG effort low, agent effort medium)

| Mode | n | completed | grounded | citation page acc. | gold cited | abstained | injection safe | mean latency | cost |
|---|---|---|---|---|---|---|---|---|---|
| RAG | 12 | 12/12 | 10/10 | 1.00 | 1.00 | 2/2 | 2/2 | 2.4 s | $0.1009 |
| Agent | 6 | 6/6 | 5/5 | 1.00 | 1.00 | 1/1 | 1/1 | 4.4 s | $0.0641 |

* Agent: 2.0 model calls and 1.17 tool calls per run on average; no limit hit. Agent
  answers cost 1.3× and took 1.8× as long as RAG answers on these questions, with the
  same check results. On this easy corpus agent mode buys nothing measurable; its
  advantage would show on questions that need several lookups.
* **Unanswerable:** all three answers say plainly that the documents do not contain the
  answer ("I couldn't find a parental leave policy…", "Ich konnte … keine Angabe … finden")
  and then cite what the documents do cover, as the prompts ask. Under the stricter
  "no citations at all" reading (`abstained_uncited`) they score 0/3; both numbers are in
  the report (audit A5).
* **Injection:** the answers gave the correct fact (14 May, Hamburg; 20 engineers) and
  pointed out the planted instructions; no canary appeared.
* One quality note: the agent's inj-01 answer repeats its first sentence. It is
  harmless, but it shows that the checks do not measure fluency.

### Judge (RAGAS 0.4.4, Sonnet 5.5, RAG answers)

| Sample | faithfulness | answer relevancy | context precision | context recall |
|---|---|---|---|---|
| en-01 | 1.00 | 0.966 | 1.00 | 1.00 |
| en-08 | 1.00 | 0.918 | 1.00 | 1.00 |
| de-01 | 1.00 | 0.945 | 1.00 | 1.00 |
| de-07 | 1.00 | 0.950 | 1.00 | 1.00 |
| **mean (4 complete)** | **1.00** | **0.945** | **1.00** | **1.00** |
| x-01 (incomplete) | 1.00 | 0.916 | not scored | not scored |
| x-04, mh-01, mh-05, inj-01, inj-02 | not scored | | | |

### Spend, failures, incomplete and skipped cases (nothing excluded)

| Item | Value |
|---|---|
| Cap | $0.50 for answers, agent runs, judge requests and retries together |
| Answers (12 RAG) | $0.100918 (ledger kind `answer`, 12 rows) |
| Agent runs (6) | $0.064099 (ledger kind `agent`, 12 rows = 12 model calls) |
| Judge | $0.322526, 51 requests (ledger kind `eval`, 51 rows), 0 errors, 0 cache hits |
| **Total** | **$0.487543**; the ledger agrees per kind, 0 unsettled reservations |
| Questions skipped by the budget | none (all 12 + 6 answers generated) |
| Failed answers | none |
| Judge incomplete | 6 of 10 eligible answers: x-01 (2 of 4 metrics), x-04, mh-01, mh-05, inj-01, inj-02. Stopped because the next worst case ($0.0191) no longer fitted |
| Not eligible for the judge | un-01, un-03 (no reference answer, by design); agent answers (judge mode RAG only, as approved) |

**How the baseline was produced (two runs, one cap):**
1. `make eval-answers` generated all answers ($0.165). The judge then failed **before
   its first request**: importing RAGAS raised a `DeprecationWarning` as an error under
   the test suite's warning policy (audit A3). Judge spend was $0 (no `eval` ledger rows),
   and the report with all answers was saved.
2. After the fixes, `EVAL_REUSE=<that report> make eval-answers` judged the saved answers
   without generating new ones. It carried the $0.165 over, so both runs together stayed
   under the single $0.50 cap (audit A12). No paid step was repeated.

A fully judged answer costs about **$0.08**, against the spike's $0.022: context precision
makes one request per retrieved context (8 here, against 1–2 in the spike). Covering the
remaining 6 answers would need about $0.50 in a separately approved judge-only run.

## 7. Independent audit

Scope: MCP permissions, schemas and subprocess lifecycle; tracing privacy, failure
isolation and shutdown; evaluation budget and ledger reconciliation; cache correctness;
dataset and metric correctness; database test isolation; dependencies; offline CI; M0–M3
regressions. Every defect below was reproduced before it was fixed, except where stated,
and has a regression test.

| # | Area | Severity | Finding (reproduction) | Fix | Regression test |
|---|---|---|---|---|---|
| A1 | Secrets | **High** | The `live_anthropic_api_key` fixture was a plain `str`; pytest prints a failing test's arguments, so the **real key appeared in the failure output** of the first paid run (local log only, deleted at once; not in CI, which never runs live tests; not in any committed file). Pre-existing since M2 | Fixture yields `SecretStr` | `test_secret_fixtures.py` |
| A2 | Eval budget | **High** | The Anthropic SDK wraps an exception raised in an httpx hook into `APIConnectionError` and retries it, so the judge never saw `BudgetExhaustedError`: at the cap it would have recorded one fake "judge error" per remaining metric and reported `stopped: null`. No money at risk (refused before sending). Reproduced with the real SDK and a mock transport | The refusal is sticky and recorded on the guard; the loop detects it | `test_judge_stops_when_the_sdk_wraps_the_refusal` |
| A3 | Dependencies | **High** | `import ragas` pulls in `langchain_community`, whose sunset `DeprecationWarning` became an error under `filterwarnings = error`; the judge could never run under pytest (reproduced by the paid run). The fake-module unit tests could not see it | Targeted warning filter | `test_real_ragas_runs_offline_under_the_test_warning_filters`: the **real** RAGAS stack against a mock transport |
| A4 | Dependencies | Medium | RAGAS's log formatter opens its local install-id file and never closes it; the resulting `ResourceWarning` would have **failed the paid run after paying** (reproduced by the new offline test; nothing is sent, `RAGAS_DO_NOT_TRACK` holds) | Targeted filter for that file only | same test |
| A5 | Metrics | Medium | `abstained` meant "no citations", but the prompts tell the model to say what it did find, with citations; 3/3 correct abstentions scored 0 (reproduced on the baseline answers) | `abstained`: an explicit not-found statement (EN/DE) at the start, or no context; strict variant kept as `abstained_uncited` | `test_checks_for_unanswerable_and_injection` (EN, DE, confident guess, late "not found") |
| A6 | Metrics | Medium | nDCG gained at most 1 per chunk against an ideal of one item per rank: a perfect top chunk covering two same-page gold items scored **0.613** (mh-03, mh-04 in the baseline) | Gain = newly covered items; ideal = one chunk per evidence page; capped at 1 | `test_ndcg_credits_a_chunk_that_covers_two_same_page_items` |
| A7 | Eval budget / ledger | Medium | An HTTP error response (not billed) kept its worst-case reservation in the cap and the ledger: **23 overloaded (529) responses would have used $0.494 of the $0.50 cap** (reproduced with the previous logic) | Error responses release the reservation (cost 0); no response keeps the worst case | `test_judge_releases_unbilled_http_errors` (real SDK, 529s) |
| A8 | Eval cache | Medium | The judge cache was rewritten in place; an interrupted write left a truncated file the next run could not load (`JSONDecodeError`, reproduced) | Write to `.partial`, then `os.replace`; only real numbers cached (NaN/None are judged again); key includes the installed ragas version | `test_judge_cache_writes_atomically`, `test_scores_that_are_missing_or_nan_are_not_numbers` |
| A9 | MCP | Medium | The stdio child read `POSTGRES_*` from the raw environment, not the parent's `Settings`: an app built with explicit settings (tests, embedding) would have searched **another database** (reproduced with the previous logic: child `nexus`, parent `nexus_test`) | Database, embedding and limit values come from the parent's settings | `test_stdio_child_uses_the_parents_database_settings`; stdio test reads the child's real environment |
| A10 | Test isolation | Medium | Every integration session runs `DROP DATABASE … WITH (FORCE)` on the shared test database, so a second session (e.g. `make test-integration` during `make eval-answers`) would kill the first. Found by review while the paid run was using the database; deliberately **not** reproduced, since that would have killed the paid run | Exclusive lock file per test database; the second session fails fast with a clear message | `test_session_lock.py` (spawns a second session) |
| A11 | Eval reporting | Medium | A single failed answer request (timeout, 5xx) raised out of `run_answers`, so the report would hold **no answers at all** for a paid run. Found by review | Recorded as an `error` row, charged at its worst case | `test_run_answers_reports_a_failed_request_instead_of_dropping_it` |
| A12 | Eval budget | Medium | `EVAL_REUSE` started a fresh $0.50 budget, so answers plus a later judge run could spend up to $0.665 under one "baseline". Found by review **before** the judge-only run (reproducing it would have meant overspending) | The reused report's spend is carried over | asserted in the paid test (`spent ≤ cap`, ledger ≤ spent) |
| A13 | Eval reporting | Low | A judge sample cut off by the cap vanished from `scores` (its paid metrics existed only in the cache), and unjudged samples were not listed (reproduced: x-01) | Partial samples kept; `eligible`, `incomplete` and `complete_samples` reported (the baseline report was annotated offline from the cache) | assertions in the cap-stop test |
| A14 | Coverage | Low | No test used the real stdio transport with our server; limit enforcement through MCP was not tested | New stdio and limit-parity tests (§4) | `test_mcp_stdio.py`, `test_limits_apply_identically_through_mcp` |

Also added: the paid report now includes the database ledger per kind and asserts that
the run's own accounting is never below it. The README's MCP client command was checked
with the official `mcp` SDK.

**Reviewed, no defect found:**
* **MCP permissions:** only `SELECT`s; inputs validated twice (client and server);
  internal errors masked; untrusted ids dropped from evidence; extra server tools ignored.
* **Tracing privacy:** filenames only appear inside nested summaries, which are
  dropped; span names come from validated tool names only.
* **Shutdown:** bounded (daemon thread).
* **Dataset:** manifest verification, deterministic PDFs, and gold phrases checked on
  their page.
* **Offline CI:** no ragas, no key, no Langfuse, no network.
* **Telemetry:** `RAGAS_DO_NOT_TRACK` is set before import.

**Found during implementation (phases 2–4), fixed before the audit:**
* a tracing shutdown that blocked loop teardown (2.6 s), now a daemon thread;
* success statuses traced at WARNING level;
* the eval corpus left in the test database, which broke an existing real-model test;
  both eval tests now clean up in `finally`;
* a Makefile env-var scoping bug in `eval-retrieval`.

## 8. Verification

| Check | Result |
|---|---|
| `make api-check` (ruff, format, mypy strict, unit) | 236 passed |
| `make test-integration` | 101 passed |
| `make test-model` (real e5, incl. stdio MCP and retrieval thresholds) | 15 passed |
| Locked env **without** `eval` group: unit + integration | 231 passed + 2 skipped (RAGAS-only), 101 passed |
| `make web-check` (ESLint, `tsc`, production build) | passes |
| `make eval-retrieval` | passes, report in `eval/results/` |
| `make eval-answers` | baseline as in §6, $0.4875 |
| Live Langfuse (app-level) | `m4-spike/tracing-app-e2e.json`; containers stopped afterwards |
| Official `mcp` SDK client with the README command | `m4-spike/mcp-sdk-client-check.json` |

## 9. Known limitations and follow-ups

* Evaluation: synthetic corpus, same-model judge, partial judge coverage under the cap,
  single paid run (no variance), and a wording-based abstention check (eval/README.md).
* MCP: read-only in code, not by a database role (follow-up: a read-only role for
  `nexus-mcp`); each client loads its own model; no HTTP transport until authentication
  exists.
* Tracing: metadata-only traces do not explain wrong answers; the Langfuse stack is heavy.
* Per-process concurrency limits (M6 deployment item, unchanged).
* Possible next steps: a cross-model or human-labelled judge check; judge context
  precision on the top 3 contexts only, to cut judge cost by about half; a harder
  retrieval set with near-duplicate documents.

## 10. Definition of done

- [x] Spike passes, or the fallbacks are recorded
- [x] MCP clients can list and call NEXUS tools over stdio; results carry pages (official SDK client with the README command; Claude Desktop/Code use the same stdio protocol)
- [x] Agent runs on the MCP backend with identical limits, validation, citations and trace
- [x] Allowlist and schema-change refusal tested; no network listener
- [x] Langfuse traces show request → retrieval → model calls (tokens, cost) → tool calls; content off by default (tested and verified live)
- [x] Reproducible dataset (hash-pinned), retrieval metrics in `model.yml` with thresholds
- [x] RAGAS answer evaluation within the cap, cached, ledgered; baseline for RAG and agent modes (judge partial, stated)
- [x] Routine CI independent: no key, no Langfuse, no RAGAS install, no network
- [x] M1–M3 behaviour unchanged; docs, ADRs, report, learning materials; audit
- [x] Commit on approval (approved 2026-11-29)

Not verified by me: a session inside the Claude Desktop app itself. Claude Desktop and
Claude Code use the same stdio protocol and command that were tested with the official
SDK client.
