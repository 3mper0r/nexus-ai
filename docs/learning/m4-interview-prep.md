# M4 Technical interview preparation

Twelve questions grounded in the NEXUS AI M4 implementation (MCP, tracing, evaluation).
Senior-level model answers plus common incorrect answers. ★ marks questions aimed at
engineers moving into AI engineering.

---

### 1. ★ What problem does MCP solve, and what does it not solve?

**Model answer:** It standardises how an AI client discovers and calls external
capabilities: tools with JSON Schema inputs, resources by URI, over stdio or HTTP. So one
server works in Claude Desktop, Claude Code and our own agent. It does **not** decide what
is safe to expose, authenticate callers over stdio, or make tool output trustworthy. In
NEXUS those are our design: three read-only tools, the agent's own validation reused,
masked errors, no network listener.

**Common wrong answers:** "MCP is a security layer." "MCP replaces tool calling" (it
transports it).

---

### 2. Why stdio only, and when would you add HTTP?

**Model answer:** With stdio, the client starts the server as a child process. There is
no port, so nothing else on the machine can call it, and the trust boundary is the
user's account. HTTP, even on `127.0.0.1`, is reachable by any local process and needs
authentication (OAuth in the MCP spec) and a deployment story. We add it when there is
authentication (M5) and a remote use case.

**Common wrong answers:** "Localhost is safe." "HTTP is just faster."

---

### 3. ★ Your agent can use tools from an MCP server. How do you stop the server from widening what the agent can do?

**Model answer:** Allowlist by name, and pin each tool's input-schema hash at connect
time. A missing or changed tool is refused, and the backend reports itself unavailable.
Extra tools are ignored. Results are validated with Pydantic, ids are checked, and text
is trimmed to the run's budget. Server output is untrusted input. This defends against a
"rug pull", where a server changes a tool after approval.

**Common wrong answers:** "Use whatever `tools/list` returns." "The model will only call
sensible tools."

---

### 4. How did you keep MCP and direct execution from drifting apart?

**Model answer:** There is no business logic in the adapter: the server calls the
agent's `parse_input` and `DatabaseToolExecutor`, and the client implements the same
`ToolExecutor` protocol. Then parity tests run the same scripted agent turn through both
backends over real PostgreSQL. They assert identical tool statuses, citations, answer and
limit refusals. One more test uses the real stdio subprocess, because in-memory transport
skips serialisation, process start-up and environment handling.

**Common wrong answers:** "Unit tests with a mocked MCP client." "Code review."

---

### 5. What can go wrong with a stdio child process, and how did you test it?

**Model answer:**
* Secrets inherited through the environment: we pass an allowlist, with values from the
  parent's validated settings. The test reads `/proc/<pid>/environ` and checks that
  canary keys are absent.
* The process outliving the client: FastMCP's default `keep_alive=True` leaked it. We set
  `keep_alive=False`, and a test scans `/proc` for leftover children after shutdown.
* Cancellation corrupting the session: we cancel in-flight calls and then check that the
  same child still answers.
* stdout pollution: logs go to stderr.

**Common wrong answers:** "The OS cleans it up." "Environment inheritance is fine
locally."

---

### 6. ★ How do you add tracing to an LLM app without creating a privacy or reliability problem?

**Model answer:**
* Off by default, as a no-op object, so the SDK is not even imported.
* When on, metadata only: counts, ids, pages, token usage, cost, timings. Prompt, answer
  and document text only with an explicit `TRACE_CONTENT=true`.
* Never on the critical path: background export, every SDK call guarded, no flush per
  request.
* Bounded shutdown.
* Tested with a failing exporter and a broken SDK; verified live that input and output
  are null.

**Common wrong answers:** "Trace everything and mask later." "If tracing fails, retry
inline."

---

### 7. What is in a useful LLM trace?

**Model answer:** One tree per request: retrieval (hits, pages, top score), each model
call as a generation (model, input/cached/output tokens, cost, stop reason, time to first
token), and each tool call (status, result size). Errors appear as codes, not messages.
Everything carries the request id that also appears in logs and responses. That tells you
where latency and money go per step. Explaining why an answer was wrong needs the content,
which is why it is opt-in.

**Common wrong answers:** "Logs are enough." "Only the final answer matters."

---

### 8. ★ How would you evaluate a RAG system?

**Model answer:** Separate the parts.
* **Retrieval**, deterministic and free: hit@k, recall@k, MRR, nDCG and page accuracy
  against phrase-level gold evidence, which survives re-chunking.
* **Answer checks**, deterministic: citations on gold pages, "not found" for unanswerable
  questions, no canary from planted instructions.
* **Judge metrics**, paid and noisy: faithfulness, relevancy, context precision and
  recall.

Thresholds on the deterministic part go into CI; the judge compares variants. Our
baseline: hit@5 1.0, MRR 0.93, all 15 answerable answers with page-accurate citations.
That is on a synthetic corpus, and we say so.

**Common wrong answers:** "Ask GPT to grade the answers." "Use one end-to-end score."

---

### 9. What are the risks of LLM-as-judge?

**Model answer:**
* **Same-model bias:** our judge is the generating model, so it may prefer its own style
  and share its blind spots.
* **Noise** between runs.
* **Cost** that scales with contexts: context precision is one call per context, about
  $0.08 per answer with 8 contexts.
* **Silent changes** when the library's prompts change.

Mitigations: deterministic checks carry the primary signal; scores are read as relative;
the judge model, metric and ragas version go into the cache key; a cross-model judge or
human labels for agreement.

**Common wrong answers:** "A strong model is an objective judge." "Faithfulness 1.0 means
no hallucinations."

---

### 10. ★ How do you enforce a hard spending cap on a library that makes its own API calls?

**Model answer:** At the HTTP layer, per request: an event hook checks the host, checks
that the request's worst case (input size plus `max_tokens`) still fits, reserves it in
the ledger, and settles with the actual usage. That counts retries too (instructor up to
4×, the SDK's own). Audit lessons:
* the SDK wraps exceptions from hooks, so keep the refusal as state;
* release unbilled error responses, or 23 overloaded responses burn $0.49 of a $0.50 cap;
* carry spend over when re-judging a saved run.

**Common wrong answers:** "Check the total after each metric" (it overshoots).
"`max_retries=0` is enough."

---

### 11. Two of your metrics were wrong at first. How did you find out, and what does that teach?

**Model answer:** By reading real outputs. `abstained` meant "no citations", but the
prompt tells the model to cite what it did find, so three correct "I couldn't find this"
answers scored 0. nDCG gave a perfect retrieval of two same-page facts 0.61. The lesson:
validate the metric on real outputs before you trust the number, and keep the old
reading next to the new one (`abstained_uncited`), so the change is visible.

**Common wrong answers:** "Metrics from a library are correct by definition." "Fix the
prompt to fit the metric."

---

### 12. How do you keep an evaluation suite out of production and out of CI, but still tested?

**Model answer:**
* A separate dependency group (`eval`) that `uv sync --locked` never installs.
* A lazy import inside the judge function, and a test that importing the package does
  not import ragas.
* The paid test behind a marker plus an explicit confirmation variable, run only via
  `make eval-answers`.
* CI verified with the exact locked environment without the group.
* An offline test that runs the **real** library against a mock HTTP transport. It
  caught two failures (an import-time warning and an unclosed file) that would each have
  failed a paid run.

**Common wrong answers:** "Mock the library completely." "Run evals in CI with a small
budget."
