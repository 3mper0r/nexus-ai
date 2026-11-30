# Architecture overview (as of M6, v1.0)

This document describes what is **implemented**. Planned components are listed
separately and explicitly marked as such.

## Diagrams (M6)

Mermaid diagrams, rendered by GitHub. The production topology (Caddy, three networks) is
in [the deployment guide](../deployment.md#topology).

### System context

```mermaid
flowchart LR
  person([User]) -- HTTPS --> nexus[NEXUS AI<br/>Caddy → Next.js → FastAPI → PostgreSQL]
  nexus -- "Messages API (optional key,<br/>question + passages)" --> anthropic[(Anthropic API)]
  dev([Developer]) -. "MCP over stdio (local)" .-> mcp[nexus-mcp]
  mcp --> db[(PostgreSQL)]
  nexus -. "traces, metadata only (optional, local)" .-> langfuse[(Langfuse)]
```

### Request flow: session, CSRF and ownership

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant C as Caddy
  participant W as Next.js (proxy.ts, Server Action)
  participant A as FastAPI
  participant P as PostgreSQL
  B->>C: POST (cookie __Host-nexus_session, Origin)
  C->>W: X-Forwarded-For = TCP peer (forged headers dropped)
  W->>W: per-request CSP nonce; Origin must match the host
  W->>A: Authorization: Bearer <session>, X-CSRF-Token, X-Forwarded-For (from trusted hop)
  A->>P: session lookup by token hash (not revoked, not expired)
  A->>A: CSRF token matches the session; throttle by client IP
  A->>P: query scoped by owner_id (service and SQL)
  P-->>A: only the owner's rows
  A-->>W: JSON or SSE
  W-->>B: HTML / RSC stream with nonced scripts
```

### Data model and ownership

```mermaid
erDiagram
  users ||--o{ user_sessions : "signs in (CASCADE)"
  users ||--o{ documents : "owns (RESTRICT)"
  users ||--o{ conversations : "owns (RESTRICT)"
  users |o--o{ llm_usage : "is charged (SET NULL)"
  documents ||--o{ chunks : "split into (CASCADE)"
  conversations ||--o{ messages : "contains (CASCADE)"
  conversations ||--o{ agent_runs : "has (CASCADE)"
  messages ||--o| agent_runs : "answered by"
  agent_runs ||--o{ agent_steps : "records (CASCADE)"
  chunks {
    uuid id
    text text
    vector embedding "384-d, HNSW cosine"
    int page_start
    int page_end
  }
```

### Grounded answer (RAG mode; agent mode loops tools within limits)

```mermaid
sequenceDiagram
  participant W as Next.js route handler
  participant A as ChatService
  participant R as Retrieval (pgvector)
  participant L as Claude (Messages API)
  participant D as PostgreSQL
  W->>A: question (owner, conversation)
  A->>D: reserve budget (global + per user), take a generation slot
  A->>R: embed query (local e5), search the owner's chunks
  R-->>A: passages with pages
  A->>L: search_result blocks + recent turns (streaming)
  L-->>A: text deltas + citations
  A-->>W: SSE meta, delta, citation events
  A->>A: validate every citation against the sent passages
  A->>D: store answer (complete / cancelled / failed), settle the ledger
```

## System context (development)

```text
 Browser
   │  HTML / RSC stream
   ▼
┌───────────────────────────┐        server-side fetch          ┌──────────────────────────────┐
│  apps/web (Next.js 16)    │ ─────────────────────────────────▶ │  apps/api (FastAPI, ASGI)    │
│  Node 24 · :3000          │  /documents · /search · SSE answers│  uvicorn · 127.0.0.1:8000    │
│  - App Router, RSC        │  /search · X-Request-ID: web-<uuid>│  - IngestionRunner (asyncio) │
│  - Server Actions (upload)│  timeout: per call                 │  - worker threads: pypdf,    │
│  - server-only API client │                                    │    multilingual-e5-small     │
└───────────────────────────┘                                    └──────────────┬───────────────┘
                                                                                │ asyncpg (pool)
                                                                                ▼
                                                                 ┌──────────────────────────────┐
                                                                 │ PostgreSQL 17 + pgvector     │
                                                                 │ Docker · 127.0.0.1:5434→5432 │
                                                                 │ volume nexus_pgdata          │
                                                                 └──────────────────────────────┘
```

The browser never calls the API directly: pages are Server Components, uploads go through
a Server Action and streamed answers through a Route Handler proxy, so API access happens
Next.js-server → API. The API in turn calls the Anthropic Messages API (via LangChain's
`ChatAnthropic`) for grounded answers; that is the only external service, and only when
`ANTHROPIC_API_KEY` is set. Since M4 there are two optional, local side paths: an
**MCP server over stdio** (`nexus-mcp`, started by an MCP client such as Claude Desktop,
Claude Code or the API itself) and **Langfuse tracing** to a self-hosted instance on
`127.0.0.1:3100` (off by default). CORS is nevertheless
configured explicitly for the browser-direct calls (e.g. SSE streaming) planned
in later milestones.

## Backend (`apps/api`)

```text
src/nexus_api/
├── main.py              create_app() factory, lifespan, middleware + router wiring, run()
├── core/
│   ├── config.py        Settings (pydantic-settings): validated, immutable, env-only
│   ├── logging.py       structlog ↔ stdlib bridge; JSON or console rendering
│   ├── request_id.py    pure-ASGI middleware: correlation ID, access log, 500 boundary
│   ├── body_limit.py    pure-ASGI middleware: request body size limit (413)
│   └── errors.py        error envelope models, AppError, exception handlers
├── db/
│   ├── base.py          DeclarativeBase + constraint naming convention
│   ├── models.py        Document, Chunk (vector(384)), DocumentStatus, FailureCode
│   ├── engine.py        create_engine(), create_sessionmaker()
│   └── health.py        check_database(): SELECT 1 bounded by asyncio.timeout
├── embeddings/          (no HTTP, no DB)
│   ├── base.py          Embedder Protocol, EMBEDDING_DIMENSION
│   ├── e5.py            multilingual-e5-small via sentence-transformers (CPU, offline)
│   ├── provider.py      background model loading, readiness state
│   └── download.py      `make models`: fetch the pinned revision
├── llm/                 (no HTTP, no DB)
│   ├── generator.py     AnswerGenerator Protocol, typed events, GenerationError
│   ├── claude.py        ChatAnthropic implementation: request layout, events, error mapping
│   └── pricing.py       dated price table, cost and worst-case reservation
├── agent/               (no HTTP) M3, ADRs 0022-0024
│   ├── model.py         AgentModel Protocol; ClaudeAgentModel (strict tools, tool_choice auto|none)
│   ├── tools.py         3 read-only tools: strict schemas, Pydantic inputs, DatabaseToolExecutor
│   ├── graph.py         AgentRunner: LangGraph StateGraph, limits, evidence, per-call accounting
│   ├── prompt.py        constant agent system prompt, final-answer notice
│   ├── repository.py    admission, per-call reservations, steps, run outcome
│   └── service.py       AgentService: admission, the run (own task), persistence, outcomes
├── extraction.py        structured key-fact extraction (output_config.format), ADR 0025
├── observability.py     M4: Tracing facade over Langfuse (off by default, metadata only), ADR 0028
├── auth/                M5, ADR 0031 (no HTTP except session.py's Request helpers)
│   ├── emails.py        one email normalisation (NFKC, lower-case, validated)
│   ├── passwords.py     policy + Argon2id behind a semaphore; uniform verification
│   ├── tokens.py        session token (only its SHA-256 is stored), derived CSRF token
│   ├── throttle.py      bounded LRU failure windows (per account, per trusted IP)
│   ├── repository.py    users, sessions: create, find, slide, revoke
│   ├── service.py       register, login (fixation-safe), logout, password change
│   └── session.py       Principal; Bearer + CSRF validation; trusted client IP
├── admin.py             `nexus-admin`: create-user, set-password, list-users
├── mcp/                 M4, ADRs 0026-0027 (no HTTP)
│   ├── server.py        FastMCP server: 3 read-only tools + 2 resources over the agent's executor
│   ├── __main__.py      `nexus-mcp`: stdio entry point (logs to stderr)
│   └── client.py        McpToolExecutor: stdio child, allowlist + pinned schema hashes
├── evaluation/          M4, ADRs 0029-0030 (offline tooling; never imported by the API)
│   ├── dataset.py       eval/dataset loader, validation, SHA-256 manifest
│   ├── pdf.py           deterministic PDF writer (also used by the tests)
│   ├── metrics.py       hit@k, recall@k, MRR, nDCG@10, page accuracy (phrase-level gold)
│   ├── retrieval.py     ingest through the API, search, retrieval report
│   ├── answers.py       RAG/agent answers through the API, deterministic checks, EvalBudget
│   └── judge.py         RAGAS judge (eval group only): guarded HTTP, ledger kind eval, cache
├── rag/                 (no HTTP)
│   ├── context.py       budgeted, per-document context assembly
│   ├── citations.py     citation validation and numbering, markers
│   ├── prompt.py        constant system prompt, history window
│   ├── repository.py    conversations/messages SQL, advisory-locked budget admission
│   ├── service.py       ChatService: admission, streaming, outcomes, recovery, status
│   └── errors.py        404/409/429/503 domain errors
├── documents/           (no HTTP)
│   ├── pdf.py           validation + per-page extraction (pypdf), normalisation
│   ├── chunking.py      page-bounded, token-aware chunking (pure functions)
│   ├── repository.py    SQL: dedupe insert, status transitions, atomic save, search
│   ├── ingestion.py     IngestionRunner: bounded queue, threads, recovery
│   ├── service.py       upload use case: validate → dedupe → reserve → insert → submit
│   └── errors.py        AppError subclasses (413/415/422/404/409/503)
└── api/
    ├── deps.py          typed dependencies: settings, engine, session, provider, runner
    └── v1/
        ├── router.py    /api/v1 prefix
        ├── health.py    /health/live, /health/ready (database + embedding model)
        ├── documents.py POST/GET/GET{id}/DELETE /documents, POST /documents/{id}/extract
        ├── search.py    POST /search
        └── conversations.py  /conversations CRUD, POST …/messages (SSE; mode rag|agent), GET /llm/status
```

### Layering

| Layer | Knows about HTTP? | Example |
|---|---|---|
| `api/` (transport) | Yes | maps `DatabaseHealth` → 200/503 + response model |
| `documents/`, `embeddings/`, `db/` (domain/infrastructure) | No | `accept_upload()`, `chunk_pages()`, `search_chunks()`; domain errors subclass `AppError` |
| `core/` (cross-cutting) | Only at the edges | config, logging, middleware, error mapping |

### Request lifecycle

Middleware order (outermost first):

1. **Starlette `ServerErrorMiddleware`** (framework-provided, last resort)
2. **`CORSMiddleware`**: outermost of ours, so even our generated 500s carry CORS headers
3. **`RequestIdMiddleware`**: resolves/generates `X-Request-ID`, binds it to
   structlog context vars and `request.state`, writes it to the response header,
   logs `request_completed`, and converts unhandled exceptions into a generic
   500 envelope (stack trace logged, never returned)
4. **`BodySizeLimitMiddleware`**: rejects bodies above `MAX_UPLOAD_BYTES` + 64 KiB with 413,
   by `Content-Length` or while streaming (ADR 0015)
5. **`ExceptionMiddleware`**: our handlers for `HTTPException`, `RequestValidationError`, `AppError`
6. Router → dependencies → endpoint

### Application lifespan

* **Startup:** create the `AsyncEngine` (no connection is opened yet, so the API starts
  even if the DB is down) and the `async_sessionmaker`; start loading the embedding model in
  a worker thread (`EmbedderProvider`, including the torch import); start the
  `IngestionRunner`, whose first job is startup recovery (mark orphaned
  `pending`/`processing` documents `failed/interrupted`, retrying until the DB is
  reachable). Startup itself takes milliseconds; readiness reports the model as `loading`.
* **Shutdown:** stop the runner (cancel in-flight ingestion, mark it `interrupted`), stop
  waiting for the model loader, then `await engine.dispose()`. The order matters: the
  runner still writes status updates.

### Health semantics

| Probe | Touches DB | Healthy | Unhealthy |
|---|---|---|---|
| `GET /api/v1/health/live` | No | 200 `{"status":"ok"}` | process not serving |
| `GET /api/v1/health/ready` | Yes, `SELECT 1` within `DB_HEALTH_TIMEOUT_SECONDS` (bound covers pool wait, connect and query); plus embedding model state | 200 `ready` | 503 `not_ready`; `database.error: timeout \| unavailable`; `embedding_model.error: loading \| unavailable` |

### Error contract

```json
{"error": {"code": "validation_error", "message": "Request validation failed.",
           "request_id": "9f8d…", "details": [{"loc": ["query","limit"], "message": "…", "type": "int_parsing"}]}}
```

* `code` is a stable machine-readable slug; `message` is safe for display.
* Validation `details` omit Pydantic's echoed `input` (may contain secrets).
* Unhandled exceptions → `internal_error`, generic message, no internals.

### Database access

* One `AsyncEngine` per process, pool `DB_POOL_SIZE` + `DB_MAX_OVERFLOW`,
  `pool_pre_ping`, `pool_recycle=1800`, asyncpg connect timeout, `application_name=nexus-api`.
* One `AsyncSession` per request via `DbSessionDep`. **No implicit commit**: code that
  performs a unit of work calls `await session.commit()`; anything uncommitted is
  rolled back when the session closes (verified by integration tests). `commit()` returns
  the connection to the pool immediately, so long non-DB work after a commit (LLM calls)
  holds no connection. For streaming responses, see the guidance in ADR 0003.
* Alembic's `env.py` builds its URL from the same `Settings`, so migrations and the
  app can never target different databases.

## Ingestion and search (M1)

```text
POST /documents ─ size (413) ─ %PDF- magic (415) ─ pypdf open: encrypted / pages (422)
   ─ runner accepting? (503) ─ sha256 dedupe (200 existing) ─ reserve slot (503 + Retry-After)
   ─ INSERT pending · COMMIT ─ 202 + Location ───────────────────────────────────┐
                                                                                ▼
IngestionRunner task  [Semaphore(INGEST_MAX_CONCURRENCY=1)]         (in-process, asyncio)
   UPDATE → processing                                            (short transaction)
   to_thread: open + extract page 1..n (pypdf, NFKC, hyphen re-join)  (no DB connection)
   to_thread: chunk each page, ≤ 400 model tokens, overlap 60
   to_thread × batches of 16: embed "passage: …" (e5, 384-d, unit length)
   ONE transaction: SELECT … FOR UPDATE (still processing?) · INSERT chunks · status=ready
   on error → failed + error_code ∈ {no_extractable_text, extraction_failed,
              embedding_failed, interrupted, internal_error}

POST /search {query, top_k, document_ids?}
   to_thread: embed "query: …" ─ one transaction:
   set_config('hnsw.ef_search', 64, local) · set_config('hnsw.iterative_scan', 'relaxed_order', local)
   SELECT … FROM chunks JOIN documents WHERE embedding_model = <active model>
   ORDER BY embedding <=> :q LIMIT top_k   (HNSW, vector_cosine_ops) → page citations
```

Details and trade-offs: ADRs [0009](../decisions/0009-document-and-chunk-data-model.md)–[0015](../decisions/0015-upload-limits-and-validation.md).

## Grounded answers (M2)

```text
POST /api/v1/conversations/{id}/messages {content, document_ids?}
 prepare (JSON errors, nothing stored on rejection)
   key configured? (503) · chat recovered? (503) · generation slot free? (429 llm_busy)
   short txn: conversation exists (404) + last 4 completed Q&A pairs
   to_thread: embed "query: <previous question>\n<question>" → HNSW top-8 (short txn)
   assemble context (24k chars, per document, by position)
   no passages → store no_context turn, fixed answer, no API call
   ONE txn under pg_advisory_xact_lock: no streaming turn in this conversation (409);
       today's ledger COALESCE(cost, reservation) + worst case ≤ budget (429); insert user row +
       assistant row {status: streaming} + llm_usage row {reserved_cost_usd}
       (the ledger has no FK: deleting conversations never removes spend)
 stream (text/event-stream; NO database connection held)
   meta → ChatAnthropic.astream(system[cache] + history[cache on last] +
          [search_result per document (one text block per chunk), question])
        → delta… / citation (validated against what was sent) / markers [n](#cite-n)
   done {status, grounded, usage incl. cache, cost} | error {code, retryable}
   ONE short txn: content, citations snapshot, usage, cost, status
   disconnect/aclose → upstream closed, status cancelled (partial kept, shielded write)
   never started (client gone before the first byte) → response guard: cancelled, cost 0
 startup: streaming rows → interrupted (reservation keeps counting)
```

Details: ADRs [0016](../decisions/0016-rag-pipeline-and-answer-generator.md)–[0021](../decisions/0021-chat-ui-markdown-and-error-model.md).

## Agent mode and structured extraction (M3)

```
POST /api/v1/conversations/{id}/messages {content, mode: "agent"}
 admission (JSON errors before the first byte)
   key configured? (503) · agent slot (429 agent_busy, max 2) · generation slot (429)
   ONE txn under the budget lock: busy (409) · daily budget for call 1 (429) ·
       user + assistant rows (mode agent) · llm_usage row (call 1) · agent_runs row
 run (graph in its own asyncio task; events via LangGraph's stream writer)
   agent node:  guard (last allowed call → tool_choice none; run cap; daily reservation)
                → Claude (strict tools, effort medium) → delta/citation events
                → settle ledger row, record step   (no DB connection during the call)
   tools node:  limit check (count, time, retrieved text) → validate (Pydantic) →
                repeat cache → execute ≤ 3 in parallel (own read session each, 10 s timeout)
                → tool_call/tool_result events → step rows as each tool finishes
                → if the next tool step + a final call might not fit: final = True
   citations: tool results carry search_result blocks; indices refer to every search
              result sent in the run (in order), source must match
   end: message (answer, citations, totals) + run (status, stop_reason) in short txns
   stop/disconnect → task cancelled → upstream closed → cancelled (partial kept)
   hard deadline → failed (agent_timeout) · startup → running runs become interrupted

POST /api/v1/documents/{id}/extract {focus?}
   document ready? → whole pages ≤ 24k chars (page tags defused) → ledger reservation
   → Claude output_config.format (ExtractionOutput) → settle → drop facts on pages not
   sent → {facts: [{fact, page}], dropped_facts, truncated, cost}
```

Details: ADRs [0022](../decisions/0022-agent-orchestration-with-langgraph.md)–[0025](../decisions/0025-structured-extraction.md).

## Accounts, ownership and the workspace (M5)

```text
 Browser ──(HttpOnly cookie nexus_session; CSRF token in the page)──▶ Next.js server
   proxy.ts      optimistic: no cookie → /login?next=…; pre-sign-in CSRF cookie for forms
   (auth) pages  login / register: Server Actions check the double-submit token, call the
                 API, put the issued token in the cookie
   (app) layout  /auth/me (once per render) → SessionProvider {email, csrf} → AppShell
   every API call: Authorization: Bearer <cookie token>; mutations: X-CSRF-Token
                   <the value the page submitted>; X-Nexus-Client-IP only behind
                   TRUSTED_PROXY_HOPS trusted proxies
        ▼
 FastAPI  /api/v1: health + auth/{register,login,options} public; everything else under
          require_user → Principal(user_id) from the validated session
          non-GET: X-CSRF-Token must equal SHA-256("nexus-csrf:"+token) (403 otherwise)
   services and repositories take owner_id (required keyword) → WHERE owner_id = … in SQL
     documents (dedup per owner) · search / HNSW · conversations · RAG · agent runs ·
     agent tools (execute(..., owner_id)) · extraction · /llm/status (own spend)
   admission: one txn under the budget lock: owns conversation? · global day + user day
     · turn + ledger row (user_id)
   MCP child (delegated): owner per call in _meta["nexus/owner"]; external nexus-mcp:
     NEXUS_MCP_USER resolved at start, else exit 2
```

Details: ADRs [0031](../decisions/0031-authentication-and-sessions.md)–[0035](../decisions/0035-product-ui-and-accessibility.md).

## MCP, tracing and evaluation (M4)

```text
 Claude Desktop / Claude Code            NEXUS API (AGENT_TOOL_BACKEND=mcp, optional)
        │ spawns                                  │ spawns (keep_alive=False, env allowlist)
        ▼                                         ▼
 ┌──────────────────────────── nexus-mcp (stdio: JSON-RPC on stdin/stdout, logs on stderr) ─┐
 │ FastMCP server · strict input validation · internal errors masked                         │
 │ tools (readOnlyHint): search_documents · list_documents · read_pages                      │
 │ resources: nexus://documents · nexus://documents/{id}/pages/{page}                        │
 │   └─ parse_input (agent's Pydantic models) → DatabaseToolExecutor (SELECTs + local e5)    │
 └───────────────────────────────────────────────────────────────────────────────────────────┘
 McpToolExecutor (in the API): at connect, list tools → keep only allowlisted names whose
   input-schema SHA-256 equals the pinned hash (else "unavailable") → call_tool with a
   timeout → validate structured result (Pydantic) → trim to the run's text grant →
   rebuild search_result blocks locally → same citations, limits, trace as direct mode

 Tracing (TRACING_ENABLED=true + keys; else a no-op object):
   chat.answer ─┬─ retrieval            agent.answer ─┬─ claude (per model call)
                └─ claude (generation)                └─ tool.<name> (per tool call)
   document.extract ── claude
   metadata only (counts, ids, status, usage, cost); text only with TRACE_CONTENT=true;
   own TracerProvider; export in the background; every SDK call guarded; shutdown ≤ 3 s

 Evaluation (offline tooling, eval/ + nexus_api/evaluation/):
   make eval-retrieval  real e5 + test DB, no API: hit@k, recall@k, MRR, nDCG@10, page acc.
                        thresholds enforced in model.yml
   make eval-answers    PAID: RAG + agent answers through the real API → deterministic
                        checks → RAGAS judge (Sonnet 5.5) behind httpx hooks: host allowlist,
                        worst-case cap check, ledger kind eval; one $0.50 cap for everything
```

Details: ADRs [0026](../decisions/0026-mcp-server-over-stdio.md)–[0030](../decisions/0030-evaluation-cost-control-and-ci.md);
methodology and limitations in [eval/README.md](../../eval/README.md).

## Frontend (`apps/web`)

```text
src/
├── app/
│   ├── layout.tsx         fonts (geist, self-hosted), metadata, AppShell
│   ├── globals.css        Tailwind v4 + @theme design tokens (dark, cyan accent)
│   ├── page.tsx           overview (static)
│   ├── status/page.tsx    static shell + <Suspense> dynamic HealthPanel (PPR)
│   ├── documents/         page.tsx (upload + library, PPR), actions.ts (Server Actions)
│   ├── search/page.tsx    GET form (next/form) + results streamed behind <Suspense>
│   ├── chat/              layout (conversation list, budget, disclosure), page, [id]/page, actions
│   └── api/conversations/[id]/messages/route.ts   SSE proxy (same-origin, JSON, abort-linked)
├── components/            app-shell, nav-link (client), status-badge
│   ├── documents/         upload-form, document-library, auto-refresh, delete-button, extract-facts
│   ├── search/            result-card (page citation, similarity)
│   └── chat/              chat-thread (streaming client, RAG/Agent switch), agent-trace, answer-markdown, conversation-nav/buttons
└── lib/
    ├── env.server.ts      server-only env parsing (lazy, validated)
    ├── format.ts          bytes, timestamps, page labels, failure messages
    └── api/
        ├── types.ts       response contracts + runtime type guards
        ├── client.ts      server-only apiRequest(): JSON/multipart/204, timeout, ApiResult
        ├── health.ts      getLiveness(), getReadiness()
        ├── documents.ts   listDocuments(), uploadDocument(), deleteDocument()
        ├── search.ts      searchDocuments()
        └── conversations.ts   conversations CRUD, getLlmStatus()
    (lib/sse.ts: fetch-stream SSE reader; types.ts: chat contracts + stream event guards)
```

* **Cache Components / PPR:** `/status` prerenders a static shell at build time; the
  `HealthPanel` calls `connection()` and streams at request time. The build therefore
  never contacts the backend, and every view shows fresh status.
* **Server-only boundary:** `API_BASE_URL`/`API_TIMEOUT_MS` are not `NEXT_PUBLIC_`, are
  read lazily, and modules that use them `import "server-only"` (importing them from a
  Client Component fails the build). Verified: zero occurrences in `.next/static`.
* **Failure handling:** `apiRequest` never throws for transport/protocol problems; it
  returns `ApiResult<T>` with `kind: timeout | network | http | invalid_response` (plus the
  API's error `code`), and the UI renders each state.
* **Uploads:** `<form action>` → `uploadAction` (Server Action, `useActionState`) → API
  multipart. `refresh()` re-renders the library in the same round trip; `AutoRefresh` calls
  `router.refresh()` every 2 s while any document is pending/processing.
* **Search** is a GET form, so result pages are shareable URLs (`/search?q=…&doc=…&k=…`).
* **Chat** streams through the Route Handler proxy into a client component that parses SSE
  with `fetch` + `ReadableStream`, batches deltas per animation frame and renders Markdown
  with `react-markdown` (raw HTML as text, no images); Stop aborts the fetch, which aborts
  the proxy's upstream request and makes the API cancel generation.
* The primary nav reads the pathname inside `<Suspense>` (required for dynamic routes such
  as `/chat/[id]` under Cache Components).

## Infrastructure

* **Production (M6):** `deploy/compose.yaml`, Compose project `nexus-prod`:
  * Caddy: the only published ports, TLS, the header policy;
  * the web and API images;
  * the one-shot `db-init` (administrator: roles and grants) and `migrate` (schema
    owner);
  * PostgreSQL on an internal network.

  Database roles (ADR 0040): the API connects as `nexus_app` and may read and write
  rows only. Details and operations:
  [deployment guide](../deployment.md); decisions: ADRs 0036–0039.
* **Development** (below): only PostgreSQL in Docker.
* `compose.yaml` with explicit project name `nexus` → container `nexus-postgres-1`,
  network `nexus_default`, volume `nexus_pgdata`. Isolated from other Compose projects.
* Port published on **loopback only** (`127.0.0.1:5434`). The host PostgreSQL on 5432
  is untouched.
* Health check `pg_isready`; `make db-up` uses `docker compose up --wait`.
* The `vector` extension is created **only** by Alembic migration `0001`.
* **Optional (M4):** `infra/langfuse/compose.yaml`, Compose project `nexus-langfuse`
  (Langfuse web + worker, ClickHouse, MinIO, Redis, Postgres; about 2.9 GiB RAM idle).
  Only the UI is published, on `127.0.0.1:3100`. Secrets and project keys are generated
  once into the git-ignored `infra/langfuse/.env` (`make observability-init`).

## CI (`.github/workflows/ci.yml`)

Five jobs on `ubuntu-24.04` (every action pinned by commit SHA; Dependabot weekly):

* **backend**: Python from `.python-version`, uv 0.13.9 (via `astral-sh/setup-uv` pinned to the
  v10.4.0 commit SHA), `uv sync --locked`, ruff
  check, ruff format --check, mypy, unit tests (`not integration and not model`),
  `alembic upgrade head`, integration tests (`integration and not model`) against a
  `pgvector/pgvector:0.8.7-pg17-bookworm` service. **No model download**: a deterministic
  fake embedder is injected.
* **frontend**: Node from `.nvmrc`, `npm ci`, ESLint, `next typegen && tsc`, `next build`
  (no backend available, by design).
* **e2e** (M5): Playwright and axe against the production web build and the scripted
  demo API (`tests.e2e.demo_app`: real sessions, ownership, retrieval, citations and SSE;
  scripted models; hash embedder) on a throwaway `nexus_e2e` database. No API key.
* **audit** (M6): pip-audit on the locked production dependencies, `npm audit
  --audit-level=high`, gitleaks over the full history.
* **images** (M6, after backend and frontend):
  * builds the API, web and database images;
  * runs Trivy on all four deployed images including Caddy, failing on fixable
    HIGH/CRITICAL findings without an expiring, documented exception;
  * runs the isolated backup and restore drill, including a damaged backup;
  * runs the deployed-stack acceptance through Caddy:
    * exposure with positive controls, egress, the edge, hardening;
    * offline model, fail-closed checks, database-restart resilience;
    * the browser suite;
    * scripted-model streaming and interruption checks.

`.github/workflows/model.yml` (separate): downloads the pinned model (cached by revision)
and runs `pytest -m model` (real-model tests and end-to-end ingestion/search) on manual
dispatch, weekly, and on pushes that touch `embeddings/`, `documents/`, `evaluation/`,
`mcp/`, `eval/dataset/` or `uv.lock`. Since M4 this includes the retrieval evaluation with
thresholds and the real stdio MCP tests. The `eval` dependency group (RAGAS) is never
installed in CI; the paid answer evaluation is local and opt-in only.

Live Anthropic API tests (`-m llm`) are opt-in, local only; routine CI uses fakes and
offline wire-format contract tests.

## Not implemented (future improvements)

Several API processes with shared limits and throttling (one process is enforced
instead, ADR 0037), a durable job queue, a read-only database role for MCP, an egress
allowlist proxy, point-in-time recovery, publishing images to a registry, MCP over HTTP
with OAuth, MFA, email verification and password reset by email, OCR, hybrid search and
re-ranking.
