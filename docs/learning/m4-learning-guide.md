# M4 Learning Guide: MCP, tracing and LLM evaluation for a TypeScript engineer

Concise by design. Each topic says what was built, why, how it works, the closest
TypeScript/Node equivalent, and the production mistakes it avoids, with pointers to code.

---

## 1. What MCP is (and is not)

**Code:** `mcp/server.py`, `mcp/__main__.py`

The Model Context Protocol is JSON-RPC 2.0 between a **client** (Claude Desktop, Claude
Code, our agent) and a **server** that offers:
* **tools:** functions with a JSON Schema input, called by the model;
* **resources:** readable data addressed by URI (`nexus://documents/{id}/pages/{page}`);
* prompts, which we do not use.

The client discovers what exists (`tools/list`), then calls (`tools/call`). MCP standardises
*how a model reaches capabilities*; it says nothing about what is safe to expose. That
part is ours: three read-only tools, validated inputs, masked errors.

**Transports:** stdio (the client starts the server as a child process; messages on
stdin/stdout) or HTTP. We use stdio only: no port, no authentication problem, and the
trust boundary is the user's own account.

```ts
// TS SDK equivalent of our server
const server = new McpServer({ name: "nexus-ai", version: "1" });
server.registerTool("read_pages", { inputSchema, annotations: { readOnlyHint: true } },
  async (args) => ({ structuredContent: await executor.readPages(args) }));
await server.connect(new StdioServerTransport());
```

**Mistakes avoided:**
* Logging to stdout in a stdio server: it corrupts the protocol. Our logs go to stderr.
* Writing a second implementation of search for MCP. The server calls the agent's
  `parse_input` and `DatabaseToolExecutor`.
* Opening an HTTP listener "just locally". That is still a port any local process can
  reach.

## 2. An MCP server as a thin adapter

**Code:** `mcp/server.py`

Every tool is a wrapper: validate with the agent's Pydantic model → execute with the
agent's executor → return **structured JSON**. MCP has no `search_result` content type,
which Claude needs for native citations. So the server returns passages with document id,
page and text, and our client rebuilds the `search_result` blocks.
`strict_input_validation=True` rejects arguments outside the schema before our code
runs. `mask_error_details=True` keeps stack traces and SQL errors away from the client.

**Mistakes avoided:** returning prose that the client must parse; leaking internal
errors; trusting the client's argument validation.

## 3. Consuming MCP safely: allowlist and pinned schemas

**Code:** `mcp/client.py`

An MCP server is another program, and its tool list can change. A server that changes a
tool's description or schema after you approved it is called a "rug pull". Our client:
1. lists tools at connect time;
2. uses only the three allowlisted names;
3. requires each input schema's SHA-256 to equal a pinned value, and otherwise marks the
   backend unavailable (visible on `/status`);
4. validates every result with Pydantic, drops ids that are not UUIDs, and trims text to
   the run's budget.

Server output is untrusted input, exactly like a web request body.

**Mistakes avoided:** "discover and use whatever tools the server offers"; passing server
output straight into the model; trusting that a tool named `read_pages` only reads.

## 4. Child processes: environment and lifecycle

**Code:** `McpToolExecutor.stdio`, `child_environment`; spike S2

Two things go wrong with subprocesses:
* **Secrets leak by inheritance.** A child gets the parent's whole environment by
  default. We pass an allowlist (database, model, limits, `PATH`), and take the values
  from the parent's validated `Settings`. The stdio test reads `/proc/<pid>/environ` to
  prove that `ANTHROPIC_API_KEY` is absent.
* **Processes outlive their owner.** FastMCP's `StdioTransport` defaults to
  `keep_alive=True`, so the server process survived the client. We set
  `keep_alive=False`, and a test scans `/proc` for leftover children.

```ts
// Node: same two rules
spawn(process.execPath, ["server.js"], { env: { PATH, DATABASE_URL }, stdio: "pipe" });
// …and kill/await the child on shutdown (AbortController, child.kill()).
```

## 5. Parity tests: one behaviour, two backends

**Code:** `tests/integration/test_mcp_parity.py`, `test_mcp_stdio.py`

When a feature has two paths (direct and MCP), test them against each other. Run the
same scripted agent turn through both, and assert identical tool statuses, citations,
answer and limit refusals. A unit test with mocks cannot show that the MCP round trip
preserves pages. A parity test over the real database can. Then add one test with the
real transport. In-memory transport tests skip serialisation, process start-up and
environment handling.

## 6. Tracing LLM apps

**Code:** `observability.py`; ADR 0028

A trace is a tree of timed spans: `agent.answer` → `claude` (tokens, cost) → `tool.search`
→ `claude`. It answers "where did the 6 seconds and the 2 cents go?" per request, which
logs and averages cannot. Langfuse v5 is built on OpenTelemetry. We pass parents
explicitly, rather than relying on implicit context, because our agent runs tools in
parallel tasks.

Four design rules:
* **Off is a no-op object**, not `if enabled:` everywhere. Disabled tracing does not even
  import the SDK.
* **Metadata only by default.** Counts, ids, pages, cost. Question, answer and document
  text stay on the machine unless `TRACE_CONTENT=true`. Masking hooks are a second line
  of defence, not the first.
* **Never on the critical path.** Export runs in the background, every SDK call is
  wrapped, and nothing flushes on the request path (`flush()` blocked ~6 s against an
  unreachable collector).
* **Bounded shutdown.** A daemon thread with a 3 s limit, so a dead collector cannot hang
  deploys.

```ts
// OpenTelemetry JS has the same shape
const span = tracer.startSpan("claude", {}, trace.setSpan(context.active(), parent));
span.setAttributes({ "usage.output": 120 }); span.end();
```

**Mistakes avoided:** sending prompts to a SaaS by default; a tracing outage that takes
down the product; using the global tracer provider, which other libraries also use.

## 7. Evaluating LLM systems: deterministic first

**Code:** `evaluation/metrics.py`, `evaluation/answers.py`; `eval/README.md`

Split evaluation into what can be checked exactly and what needs judgement:
* **Retrieval** (exact, free): did the right page come back, and how high? hit@k,
  recall@k, MRR, nDCG, page accuracy. Gold labels are `(document, page, phrase)`, not
  chunk ids, so they survive re-chunking.
* **Answer checks** (exact, from the stored message): citations on the right pages,
  "not found" for unanswerable questions, no canary from planted instructions.
* **Judge metrics** (RAGAS, paid, noisy): faithfulness, relevancy, context precision and
  recall.

The deterministic part carries the main signal and runs in CI with thresholds. The judge
is for comparing our own variants.

**Check your metric against real outputs before trusting it.** Two of our metric
definitions were wrong in ways only real answers showed. `abstained` meant "no
citations", but the prompt tells the model to cite what it did find. nDCG scored a perfect
retrieval 0.61.

## 8. LLM-as-judge and its biases

**Code:** `evaluation/judge.py`; ADR 0030

RAGAS asks a model to break an answer into claims and check each against the contexts.
Our judge is Sonnet 5.5, the same model that wrote the answers. It may prefer its own
phrasing and miss its own blind spots (same-model bias). So we:
* read judge scores as relative, never absolute;
* keep them next to deterministic checks;
* pin the judge model, metric version and ragas version in the cache key;
* document the bias. A cross-model judge or human labels are the real fix.

Judge cost scales with what you judge: context precision makes one request per context.
With 8 contexts, a fully judged answer costs ~$0.08, against $0.022 in a 2-context spike.

## 9. Hard cost caps that actually hold

**Code:** `EvalBudget`, `_Guard`

"Stop when spend reaches $0.50" overshoots by one call. The rule that holds: **start a
call only if its worst case still fits** (full input, maximum output). Apply it to every
HTTP request, not every metric, because libraries retry (instructor up to 4×, the SDK once).
We do it in httpx event hooks:
1. check the host;
2. check the worst case against the cap;
3. reserve it in the ledger;
4. settle with the actual usage.

Three lessons from the audit:
* **Exceptions raised in hooks get wrapped.** The SDK turned our `BudgetExhaustedError`
  into a retried `APIConnectionError`. Keep the refusal as state, not only as an
  exception.
* **Unbilled errors must release their reservation**, or an outage burns the cap on
  nothing (23 × 529 = $0.49).
* **A reused run must carry its spend over**, or "one cap" quietly becomes two.

## 10. Test the real dependency offline

**Code:** `test_real_ragas_runs_offline_under_the_test_warning_filters`

Fake modules made the judge tests fast but hid two real problems: an import-time
`DeprecationWarning` and an unclosed file. Under `filterwarnings = error` each would fail
a paid run. One offline test with the real library against a mock HTTP transport
(`httpx2.MockTransport`) catches that class of problem for $0. Run it before every paid
run.

## 11. Secrets in test output

**Code:** `tests/conftest.py`

pytest prints a failing test's arguments. A fixture that yields the raw API key prints the
key. Wrap secrets (`SecretStr`, or a class with a masked `__repr__`) all the way to the
point of use.

```ts
class Secret { constructor(private v: string) {} toString() { return "**********"; } reveal() { return this.v; } }
```

## 12. Shared test databases

**Code:** `tests/integration/conftest.py`

A suite that drops and recreates its database at start must be exclusive, or a second run
silently kills the first. We hold an exclusive `flock` for the session and fail fast with
a clear message. In CI, use one database per job; locally, the lock is enough.
