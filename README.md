# NEXUS AI

An AI engineering platform built as a production-quality portfolio project.

> **Status: v1.0.0 candidate (M6: production deployment).** One command deploys NEXUS
> on a single host with HTTPS (Caddy), hardened containers and fail-closed
> configuration; see [Deploy](#deploy-production). PDFs are ingested and embedded
> locally (M1). In `/chat`, **RAG mode** answers from one retrieval pass and **Agent mode**
> researches with three read-only tools (search, list documents, read pages) in a bounded
> LangGraph loop. Both answer **only from retrieved passages**, streamed live, with every
> claim linked to its document and page (M2, M3). Documents offer a structured **Key
> facts** extraction. Every model call is accounted for against a daily budget. New in
> M4: the library as an **MCP server** for Claude Desktop and Claude Code (stdio,
> read-only), optional **Langfuse tracing** (local, off by default, metadata only) and an
> **evaluation suite** (free retrieval metrics in CI, capped paid answer evaluation with
> RAGAS). New in M5: **accounts** (email and password, server-side sessions, CSRF
> protection), **per-user isolation** of documents, search, conversations, agent tools,
> extraction, MCP and spend (with a per-user daily cap), and one cohesive, accessible
> **workspace** UI.

> **Privacy:** for answers and extraction, the question, the retrieved passages or
> document text, and recent turns of the conversation are sent to Anthropic's API.
> Embeddings and search stay local. Use non-sensitive documents. The MCP server and
> Langfuse run locally; traces carry no question, answer or document text unless you set
> `TRACE_CONTENT=true`. An MCP client you connect (Claude Desktop, Claude Code) sends the
> passages it reads to its own model provider. Each account sees only its own data; people
> who can read the database or start the MCP server locally are outside that boundary
> (ADR 0033).

## What exists today

| Area | Implemented |
|---|---|
| Backend | FastAPI app factory, lifespan-managed resources, Pydantic Settings, structlog, request-ID middleware, error envelope, CORS, body-size limit, `/api/v1/health/{live,ready}`, `/api/v1/documents`, `/api/v1/search` |
| Ingestion | PDF validation (size, magic bytes, encryption, page count), per-page extraction with **pypdf**, page-bounded token-aware chunking, background ingestion with a bounded queue, status polling, SHA-256 deduplication, interruption recovery |
| Embeddings | `intfloat/multilingual-e5-small` (384-d, MIT) via sentence-transformers on CPU-only PyTorch, pinned revision, offline loading |
| Database | PostgreSQL 17 + pgvector 0.8.7 (Docker, `127.0.0.1:5434`), async SQLAlchemy 2.0, Alembic `0001` (pgvector) + `0002` (documents, chunks, HNSW cosine index) + `0003`–`0005` (conversations, usage ledger, agent runs) |
| Grounded answers | `/api/v1/conversations` + SSE answers: retrieval → `search_result` blocks → Claude (`claude-sonnet-5-5` via LangChain `ChatAnthropic`) → validated page citations; persistent conversations; reservation-based daily budget, concurrency limit, prompt caching, cancellation and crash recovery |
| Agent mode | LangGraph `StateGraph` on `claude-sonnet-5-5` (effort `medium`); strict, Pydantic-validated read-only tools; hard limits per run (6 model calls, 10 tool calls, 120 s, $0.15) and 2 concurrent runs; per-call ledger accounting; persisted, inspectable trace (no reasoning stored); cancellation |
| Structured extraction | `POST /api/v1/documents/{id}/extract`: key facts as Pydantic-validated JSON (`output_config.format`) with pages checked against the pages sent |
| MCP | `nexus-mcp`: FastMCP 4 server over **stdio** with 3 read-only tools (`search_documents`, `list_documents`, `read_pages`) and 2 resources; same validation and executor as the agent. Optional agent backend `AGENT_TOOL_BACKEND=mcp` (tool allowlist, pinned schema hashes, env allowlist, no leaked child process) |
| Observability | Langfuse tracing (self-hosted, optional Compose project): request → retrieval → each model call (tokens, cost) → each tool call. Off by default, metadata only, failures never reach requests, bounded shutdown |
| Evaluation | Hash-pinned bilingual dataset (5 documents, 40 questions); retrieval metrics (hit@k, recall@k, MRR, nDCG, page accuracy) with thresholds in CI; paid answer evaluation (RAG vs agent) with deterministic checks and a RAGAS judge under one $0.50 cap |
| Frontend | Next.js 16 App Router, strict TypeScript, Tailwind v4, `/documents`, `/search`, `/chat` (RAG/Agent switch, streaming Markdown answers, live research trace with tool progress and retrieved sources, citation chips and sources, Stop, budget panel), "Key facts" on `/documents`, `/status` |
| Deployment (M6) | Docker Compose behind Caddy (automatic HTTPS), three networks (database without egress), non-root read-only images with the model baked in, nonce CSP and security headers, fail-closed configuration, exactly one API process (advisory lock), migrations as a one-shot service, backup/restore with an isolated drill |
| Quality | Ruff, mypy (strict), pytest (unit · real-DB integration · real-model), ESLint, `tsc`, GitHub Actions (routine CI + separate model workflow) |

## Repository layout

```text
nexus-ai/
├── apps/
│   ├── api/                 # Python backend (uv project, src layout)
│   │   ├── src/nexus_api/   # core/, db/, embeddings/, documents/, llm/, rag/, agent/, mcp/, evaluation/, api/v1/
│   │   ├── migrations/      # Alembic: 0001 pgvector … 0005 agent runs, 0006 ledger kind "eval"
│   │   └── tests/           # unit/ · integration/ (PostgreSQL) · model/ · llm/ (live API) · e2e/
│   └── web/                 # Next.js frontend (src/app, src/components, src/lib)
├── docs/                    # architecture/, decisions/ (ADRs), milestones/, learning/
├── eval/                    # evaluation dataset (hash-pinned) and methodology; results/ is git-ignored
├── infra/langfuse/          # optional self-hosted Langfuse (Compose project "nexus-langfuse")
├── .github/workflows/       # ci.yml (routine), model.yml (real embedding model)
├── compose.yaml             # PostgreSQL + pgvector (Compose project "nexus")
├── Makefile                 # developer command surface (`make help`)
├── .env.example             # backend + Compose configuration template
├── .nvmrc                   # Node 24.22.2
└── .python-version          # Python 3.12.16
```

## Prerequisites

| Tool | Version used | Notes |
|---|---|---|
| Python | 3.12.16 | uv picks it up from `.python-version` |
| uv | 0.13.9 | Python package/project manager |
| Node.js | 24.22.2 | `nvm use` reads `.nvmrc` |
| npm | 11.x | bundled with Node |
| Docker + Compose v2 | 26.x / 2.27+ | for PostgreSQL only |
| GNU Make | any | optional, wraps the commands below |

Resources: ~1.3 GB for the Python environment (CPU-only PyTorch), ~490 MB for the model
cache, ~1.1 GB RAM for the API process once the model is loaded. No GPU needed.

## Quick start

```bash
make setup            # create .env from .env.example, uv sync --locked, npm ci
make db-up            # start PostgreSQL + pgvector on 127.0.0.1:5434 (waits for healthy)
make migrate          # alembic upgrade head (incl. 0007: accounts and ownership)
make models           # one-time: download the pinned embedding model (~490 MB)
# optional, for /chat: put ANTHROPIC_API_KEY=... into .env (never commit it)
make api              # http://127.0.0.1:8000  (docs: /docs)
make web              # http://localhost:3000  (in another terminal)
```

Open <http://localhost:3000>: you are sent to **Sign in**; choose **Create an account**
(open locally; closed when `APP_ENV=production`, where `make admin ARGS="create-user
--email you@example.com"` creates accounts). **Upgrading from M4?** Migration 0007 gives
all existing documents and conversations to `owner@localhost`, which has no password:
`make admin ARGS="set-password --email owner@localhost"` activates it.

`/status` shows the API, the database and the embedding model. The model loads in the
background a few seconds after the API starts (readiness says `loading` until then).

## Demo (about 3 minutes)

1. Open <http://localhost:3000/documents> and upload a text-based PDF (up to 20 MB). Any
   English or German document works. Public test PDFs are available in the
   [py-pdf sample corpus](https://github.com/py-pdf/sample-files) (CC-BY-SA-4.0), e.g.
   `009-pdflatex-geotopo/GeoTopo-komprimiert.pdf` (117 pages, German).
2. The upload answers immediately; the row moves `pending → processing → ready` while the
   page refreshes itself (~25 s for 117 pages on 8 cores).
3. Upload the **same file again**: it is recognised by content hash and not re-processed.
   Upload a password-protected PDF: it is rejected with a specific message.
4. Open <http://localhost:3000/search> and ask, for the GeoTopo example:
   * `Was ist ein topologischer Raum?` → top hit on **p. 6** ("Definition 1: Ein
     topologischer Raum ist …")
   * `What is a metric space?` → German passages on metric spaces (**cross-lingual**)
   * Use **Scope** to search a single document. Each result shows its page citation and
     cosine similarity.
5. Delete a document from the library: its passages disappear from search.
6. With `ANTHROPIC_API_KEY` set, open <http://localhost:3000/chat>, start a conversation
   and ask, e.g. for the GeoTopo example, `Was ist ein topologischer Raum?` or
   `What is a metric space?`. The answer streams in; citation chips link to the sources
   list (document, page, passage). Ask a follow-up, press **Stop** during an answer, and
   watch the budget panel. Ask something the documents don't cover: the answer says so.
7. Switch the composer to **Agent** and ask a question that needs several lookups, e.g.
   `Compare what the handbook says about leave with the travel policy's rules on flights`.
   The **Research** panel shows each step live: the tools called, their arguments, status
   and the documents and pages they retrieved. The answer cites the pages it used.
   Reload: the trace is kept. Press **Stop** during research: finished steps are kept.
8. On `/documents`, open **Key facts** on a ready document and press **Extract**: facts
   with their page numbers, the number of unverifiable facts dropped, and the cost.

Without an API key you can still see the full chat, agent and extraction flows with
scripted models (real retrieval, tools, citations, streaming and persistence; no Claude):
`cd apps/api && uv run --env-file ../../.env uvicorn tests.e2e.demo_app:create_demo_app --factory`
(instead of `make api`).

The same flow via the API:

```bash
curl -F "file=@GeoTopo-komprimiert.pdf;type=application/pdf" http://127.0.0.1:8000/api/v1/documents
curl http://127.0.0.1:8000/api/v1/documents/<id>                    # poll until "ready"
curl -H 'Content-Type: application/json' -d '{"query":"Was ist ein topologischer Raum?","top_k":3}' \
     http://127.0.0.1:8000/api/v1/search
```

## Deploy (production)

Single host, Docker Compose, HTTPS. Full guide: [docs/deployment.md](docs/deployment.md).

```bash
make deploy-init        # deploy/.env (settings) + deploy/.env.db (generated DB credentials)
make deploy-build       # images: API (model baked in) and web
make deploy-up          # migrate, start, wait until healthy → https://localhost
make deploy-admin ARGS="create-user --email you@example.org"
```

For a real domain: `NEXUS_DOMAIN=nexus.example.org make deploy-init`, set `ACME_EMAIL`,
open ports 80 and 443. Operations: `make deploy-ps`, `deploy-logs`, `deploy-backup`,
`deploy-restore FILE=…`, `deploy-drill` (isolated restore drill) and
`deploy-acceptance` (isolated end-to-end check of the deployed stack). An Anthropic API
key is optional; without it, chat, agent and extraction are disabled.

## Use NEXUS from Claude Desktop or Claude Code (MCP)

`nexus-mcp` serves your document library over **stdio**: the client starts it as a
child process; there is no network port. It needs PostgreSQL (`make db-up`), the
migrated database and the embedding model (`make models`), not an API key. Each client
starts its own server, which loads the model (~1 GB RAM, a few seconds).

What the client gets (all read-only):

| Name | Kind | What it returns |
|---|---|---|
| `search_documents` | tool | the most relevant passages (document, page, text) for a query, optionally within given documents |
| `list_documents` | tool | ready documents with ids, filenames and page counts, optionally filtered by filename |
| `read_pages` | tool | the text of a page range of one document |
| `nexus://documents` | resource | the document list as JSON |
| `nexus://documents/{document_id}/pages/{page}` | resource template | the text of one page |

Replace `/ABS/PATH/nexus-ai` with the absolute path of this repository (both clients start
the server from their own working directory).

**Claude Code**, for your user only (`--scope project` writes a shareable `.mcp.json`):

```bash
claude mcp add nexus-ai -e NEXUS_MCP_USER=you@example.com -- \
  uv run --directory /ABS/PATH/nexus-ai/apps/api --env-file /ABS/PATH/nexus-ai/.env nexus-mcp
claude mcp list     # nexus-ai should show as connected
```

**Claude Desktop**: Settings → Developer → Edit Config, then add to
`claude_desktop_config.json` and restart the app:

```json
{
  "mcpServers": {
    "nexus-ai": {
      "command": "uv",
      "args": [
        "run", "--directory", "/ABS/PATH/nexus-ai/apps/api",
        "--env-file", "/ABS/PATH/nexus-ai/.env",
        "nexus-mcp"
      ],
      "env": { "NEXUS_MCP_USER": "you@example.com" }
    }
  }
}
```

If the client cannot find `uv`, use its absolute path (`which uv`). Then ask, for
example, "Search my NEXUS documents for the leave policy and cite the pages". Logs go to
the client's MCP log (stderr); stdout is the protocol. To check the server without a
client: `cd apps/api && uv run --env-file ../../.env nexus-mcp` should start and wait
silently for input (Ctrl-C to stop).

Notes:
* **`NEXUS_MCP_USER` is required** (M5): the server acts as exactly that NEXUS account
  and sees only its documents. Without it, or with an unknown email, the server exits
  before serving anything. It reads the database with the application's credentials, so
  anyone who can run it locally could read the database directly: the per-user scope
  protects users from each other's clients, not from the machine's operator.
* Document text returned to the client is untrusted content; NEXUS's server instructions
  say so, but how a third-party client handles injected instructions is up to that
  client.
* The `.env` file also holds your Anthropic key; the server never reads it. To keep it
  out of the server's environment entirely, point `--env-file` at a copy with only the
  `POSTGRES_*` and `EMBEDDING_*` lines.
* Inside NEXUS, `AGENT_TOOL_BACKEND=mcp` makes the agent use the same server as a child
  process (default `direct`, in-process). `/status` shows which backend is active.

## Tracing (optional, local Langfuse)

```bash
make observability-init   # once: generates infra/langfuse/.env (secrets, project keys)
make observability-up     # Langfuse on http://127.0.0.1:3100 (about 2.9 GiB RAM)
```

Copy `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` from `infra/langfuse/.env` into
`.env`, set `TRACING_ENABLED=true` and restart the API. Each chat, agent and extraction
request becomes one trace: `retrieval`, every `claude` call (tokens incl. cache, cost)
and every `tool.<name>` call with timings. By default only metadata is sent (counts, ids,
statuses, pages, cost); `TRACE_CONTENT=true` adds question, answer and tool-argument
text. If Langfuse is down or misconfigured, requests are unaffected and `/status` says
why. `make observability-down` stops it (data kept).

## Evaluation

```bash
make eval-retrieval   # free: real model + test DB, no API; report in eval/results/
make eval-answers     # PAID, hard cap EVAL_BUDGET_USD ($0.50): RAG + agent answers + RAGAS judge
```

Dataset, metrics, the 2026-11-29 baselines and their limitations:
[eval/README.md](eval/README.md). Baseline on the synthetic corpus: retrieval hit@5 1.0,
MRR 0.93, nDCG@10 0.95; answers grounded with page-accurate citations in all 15
answerable cases (10 RAG, 5 agent), all unanswerable questions declined, no injection
followed. These
numbers measure our pipeline on a small invented corpus, **not** expected quality on
real documents.

## Configuration

Backend and Docker Compose share one file: **`.env`** at the repository root
(copy of [`.env.example`](.env.example), git-ignored). The backend reads **only**
process environment variables; the Makefile injects `.env` with `uv run --env-file`.

| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `local` | `local` \| `test` \| `production` (production disables `/docs` and requires JSON logs) |
| `LOG_LEVEL` / `LOG_FORMAT` | `INFO` / `console` | Root log level; `console` (dev) or `json` |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8000` | Used by the `nexus-api` entry point |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated explicit origins; `*` is rejected |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `127.0.0.1` / `5434` | Host-side address of the database |
| `POSTGRES_USER` / `POSTGRES_DB` | `nexus` / `nexus` | Also used by Compose to initialise the DB |
| `POSTGRES_PASSWORD` | **required** | No default, by design |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `5` / `5` | SQLAlchemy pool sizing |
| `DB_CONNECT_TIMEOUT_SECONDS` / `DB_HEALTH_TIMEOUT_SECONDS` | `5` / `2` | Connect timeout; readiness bound |
| `MAX_UPLOAD_BYTES` / `MAX_PDF_PAGES` | `20971520` / `500` | Upload limits (20 MiB) |
| `MAX_PAGE_CHARS` / `MAX_DOCUMENT_CHARS` | `100000` / `5000000` | Extracted-text caps (raw text per page, total per document); exceeding them fails the document with `text_limit_exceeded` |
| `EMBEDDING_MODEL_NAME` | `intfloat/multilingual-e5-small` | Hugging Face model id |
| `EMBEDDING_MODEL_REVISION` | `614241f6…cc418b3` | **Commit hash** (validated); never a branch |
| `EMBEDDING_CACHE_DIR` | unset | Model cache; unset = Hugging Face default (`$HF_HOME/hub`) |
| `EMBEDDING_BATCH_SIZE` / `EMBEDDING_THREADS` | `16` / `4` | Inference batch size; PyTorch threads |
| `CHUNK_TOKENS` / `CHUNK_OVERLAP_TOKENS` | `400` / `60` | In model tokens; `CHUNK_TOKENS ≤ 496` |
| `INGEST_MAX_CONCURRENCY` / `INGEST_QUEUE_CAPACITY` | `1` / `8` | Parallel ingestions; accepted-but-unfinished limit |
| `SEARCH_TOP_K_MAX` / `SEARCH_EF_SEARCH` | `20` / `64` | Result cap; HNSW candidate list size |
| `ANTHROPIC_API_KEY` | unset | **Secret.** Enables grounded answers; server-only, never sent to the browser |
| `LLM_MODEL` / `LLM_EFFORT` | `claude-sonnet-5-5` / `low` | Answer model (must have a price entry) and effort |
| `LLM_MAX_OUTPUT_TOKENS` | `2048` | Output limit per answer (includes thinking) |
| `LLM_DAILY_BUDGET_USD` | `1.00` | Daily spending limit (UTC); worst-case cost reserved per question |
| `LLM_MAX_CONCURRENT_GENERATIONS` / `LLM_TIMEOUT_SECONDS` | `4` / `120` | Concurrency limit (429 beyond); per-answer timeout |
| `RAG_TOP_K` / `RAG_CONTEXT_CHAR_BUDGET` / `RAG_HISTORY_TURNS` | `8` / `24000` / `4` | Passages retrieved; context size; history turns sent |
| `AGENT_EFFORT` / `AGENT_MAX_MODEL_CALLS` / `AGENT_MAX_TOOL_CALLS` | `medium` / `6` / `10` | Agent effort and per-run step limits |
| `AGENT_TIMEOUT_SECONDS` / `AGENT_RUN_BUDGET_USD` / `AGENT_MAX_CONCURRENT_RUNS` | `120` / `0.15` / `2` | Per-run time and cost caps; concurrent agent runs (429 beyond) |
| `AGENT_MAX_TOOL_RESULT_CHARS` / `AGENT_TOOL_TIMEOUT_SECONDS` | `40000` / `10` | Retrieved text per run; timeout per tool call |
| `EXTRACT_CONTEXT_CHAR_BUDGET` | `24000` | Document text sent for key-fact extraction |
| `AGENT_TOOL_BACKEND` | `direct` | `direct` (in-process) or `mcp` (the agent's tools through the stdio MCP server) |
| `MCP_MAX_RESULT_CHARS` / `MCP_CALL_TIMEOUT_SECONDS` | `12000` / `15` | Text per MCP tool result; timeout per MCP call |
| `TRACING_ENABLED` | `false` | Langfuse tracing; also needs both keys |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | unset | **Secret key.** From `infra/langfuse/.env` |
| `LANGFUSE_BASE_URL` / `TRACING_SAMPLE_RATE` | `http://127.0.0.1:3100` / `1.0` | Langfuse address; share of requests traced |
| `TRACE_CONTENT` | `false` | Also send question, answer and tool-argument text to Langfuse |
| `EVAL_BUDGET_USD` | `0.50` | Hard cap per `make eval-answers` run (answers, agent runs, judge, retries) |
| `USER_DAILY_BUDGET_USD` | `0.50` | Per-user daily API cap, enforced together with `LLM_DAILY_BUDGET_USD` |
| `SESSION_TTL_DAYS` / `SESSION_ABSOLUTE_DAYS` | `7` / `30` | Sliding and absolute session lifetime |
| `REGISTRATION_ENABLED` | unset | Unset: open sign-up except in production |
| `BOOTSTRAP_OWNER_EMAIL` | `owner@localhost` | Owner of pre-M5 data (migration 0007), created without a password |
| `TRUSTED_PROXY_IPS` | `127.0.0.1,::1` | Peers allowed to state the client IP (`X-Nexus-Client-IP`) |
| `LOGIN_MAX_FAILURES_PER_ACCOUNT` / `_PER_IP` / `LOGIN_WINDOW_SECONDS` | `5` / `50` / `900` | Login throttling (bounded memory, per process) |
| `NEXUS_MCP_USER` | unset | The account an external MCP client acts as (required by `nexus-mcp`) |

Frontend (optional `apps/web/.env.local`, see [`apps/web/.env.example`](apps/web/.env.example)):

| Variable | Default | Purpose |
|---|---|---|
| `API_BASE_URL` | `http://127.0.0.1:8000` | **Server-only.** API base URL as seen from the Next.js server |
| `API_TIMEOUT_MS` | `3000` | **Server-only.** Default request timeout (uploads use 30 s, search 10 s) |

## Commands

Run `make help` for the full list.

| Command | What it does |
|---|---|
| `make db-up` / `make db-down` | Start (wait for healthy) / stop PostgreSQL. Data persists in volume `nexus_pgdata` |
| `make db-status`, `make db-logs`, `make db-psql` | Inspect the database container |
| `make db-reset` | **Destructive.** Deletes `nexus_pgdata` (asks for confirmation), recreates, migrates |
| `make migrate` / `make migrate-down` / `make migrate-status` | Upgrade to head / revert one / show state |
| `make models` | Download the pinned embedding model into the Hugging Face cache |
| `make api` / `make web` | Run backend (reload) / frontend (dev) |
| `make lint`, `make typecheck`, `make format` | Ruff + ESLint, mypy + tsc, Ruff auto-format |
| `make test-unit` | Backend unit tests: **no database, no model** |
| `make test-integration` | Integration tests against real PostgreSQL (fails, never skips, if the DB is down) |
| `make test-model` | Real embedding model tests incl. end-to-end ingestion (needs `make models` + `make db-up`) |
| `make test-llm` | Live Anthropic API tests, RAG + agent + extraction (needs `ANTHROPIC_API_KEY`; about $0.06) |
| `make test` | Unit + integration (no model, no API) |
| `make check` | Everything routine CI runs (requires `make db-up`) |
| `make observability-init` / `-up` / `-down` / `-logs` | Optional local Langfuse |
| `make eval-retrieval` / `make eval-answers` / `make eval-manifest` | Free retrieval metrics / **paid** answer evaluation ($0.50 cap) / re-pin the dataset |
| `make e2e` | Browser tests (Playwright + axe) against the scripted backend; no API cost. Set `PLAYWRIGHT_CHANNEL=chrome` where Playwright's Chromium is unavailable |
| `make security-mutants` | Mutation testing of the 19 security checks (owner filters, CSRF, guard, sessions, budget, MCP): each must make a test fail. Test database only; about 35 minutes; `ARGS="M06 M15"` selects |
| `make admin ARGS="…"` | `create-user`, `set-password`, `list-users` (passwords by hidden prompt or `--password-stdin`) |
| `make deploy-init` / `-build` / `-up` / `-down` / `-ps` / `-logs` | Production deployment (Compose project `nexus-prod`, see [docs/deployment.md](docs/deployment.md)) |
| `make deploy-admin ARGS="…"` | `nexus-admin` inside the deployed API |
| `make deploy-backup` / `make deploy-restore FILE=…` | Back up / **destructively** restore the deployed database (checksum, typed confirmation) |
| `make deploy-drill` | Backup and restore drill in an isolated throwaway deployment (`nexus-drill`) |
| `make deploy-acceptance` | Deployed-stack acceptance in an isolated deployment (`nexus-accept`): exposure, egress, offline model, fail-closed checks, browser suite through Caddy. No API key |

## Testing strategy

* **Unit** (`tests/unit`, 301 tests): hermetic. Real ASGI app in-process, database on a closed
  port, a deterministic feature-hashing embedder instead of the neural model, PDFs generated
  in-test (no binary fixtures). Covers chunking invariants, PDF validation/normalisation,
  filename sanitising, size limits (declared and streamed), error contracts, configuration.
* **Integration** (`-m integration`, 185 tests): real PostgreSQL in a throwaway
  `<db>_test` database. Covers ingestion end to end, deduplication incl. concurrent
  duplicates, failure paths, graceful and crash interruption, the bounded queue, "no
  connection held while embedding", cascade delete, keyset pagination, HNSW usage, filtered
  and post-filtered search, schema constraints, and the audit regressions (text-expansion
  bombs, uploads while the model loads, re-ingestion after a model change, concurrent
  retries, shutdown with queued documents).
* **Model** (`-m model`, 15 tests): the real pinned model. Dimension/normalisation,
  prefixes, a bilingual EN/DE golden set (MRR 1.0), cross-lingual retrieval, real-tokenizer
  chunk limits, and end-to-end upload → search with exact page citations.
* **Chat** tests use a scripted answer generator (unit, integration over a real uvicorn
  server and PostgreSQL) and **contract tests** that run the real LangChain/Anthropic adapter
  against Claude's SSE wire format offline: citations, usage incl. cache, stop reasons,
  error mapping, cancellation.
* **Agent** tests drive the real LangGraph loop, real tools and real PostgreSQL with a
  scripted model (`ScriptedAgentModel`):
  * citations from tool results;
  * invalid or unknown tool calls, tool failures and timeouts, repeated calls;
  * every limit (model calls, tool calls, run cost, daily budget, hard timeout,
    concurrency);
  * cancellation (also mid-batch), never-started streams, crash recovery;
  * no connection held during model calls.

  Contract tests check the agent's wire format (strict tools, `tool_choice`, thinking
  blocks sent back, the final-answer notice merged after tool results).
* **Live** (`-m llm`, 10 tests, opt-in):
  * M2: model id, cited German answer, cache read, "not found", injection resistance,
    cancellation.
  * M3: a two-document comparison with validated citations, injection through tool
    results, the forced tool-less final call, and structured extraction.

  Each request is recorded (tokens, cost, TTFT), and a cap (`LLM_TEST_BUDGET_USD`, default
  $0.50) stops the run before overspending. `LLM_TEST_REPORT=<file>` writes the ledger.
  Last runs: 6/6 (M2, about $0.03), 4/4 (M3, $0.028). The live key fixture is a
  `SecretStr`, so a failing test's printed arguments never show it.
* **MCP** (M4): published schemas against the pinned hashes, validation and masked
  errors, resources, refusal of changed or missing tools, invalid server output,
  cancellation, environment allowlist (unit, in-memory server); direct-vs-MCP parity of
  a full agent run and of limit enforcement (integration); and the **real stdio server**
  spawned by the app: all three tools in an agent run, citations with pages, no keys in
  the child's environment, cancellation, no surviving child process (model).
* **Tracing** (M4): span tree and attributes with an in-memory exporter, no content by
  default, failing exporter and broken SDK swallowed, bounded shutdown, no SDK import
  when disabled.
* **Evaluation** (M4): dataset manifest and deterministic PDFs, metric definitions,
  budget gating, the judge guard with the real Anthropic SDK over a mock transport
  (cap stop, unbilled errors, ledger), the real RAGAS stack offline, cache atomicity,
  telemetry off; the retrieval evaluation with thresholds (model). The paid answer
  evaluation (`-m eval`) runs only through `make eval-answers`.
* Routine tests never see the API key, even when `.env` holds one: `tests/conftest.py`
  removes `ANTHROPIC_API_KEY` from the environment, and only `-m llm` gets it back.
* Routine CI never downloads the model, never calls the Anthropic API, never needs
  Langfuse and never installs RAGAS; `.github/workflows/model.yml` verifies the embedding
  model, the retrieval thresholds and the real stdio MCP server separately.
* **Accounts and isolation** (M5): auth building blocks (unit); real sessions, CSRF,
  fixation, revocation, expiry, throttling, uniform errors, secrets kept out of logs and a
  route inventory proving default-deny (`test_auth.py`); a two-user adversarial matrix
  over every feature (`test_isolation.py`, checked by mutation); both budgets under
  concurrency (`test_budgets.py`); migration 0007 with existing data; MCP fail-closed and
  owner propagation. Most other tests run as one fixed test user through FastAPI's
  dependency override; the real session path is never overridden in the files above.
* **Security mutation testing** (M5, `make security-mutants`, `apps/api/scripts/security_mutants.py`):
  removes one security check at a time and runs the security suites; all 19 mutants must
  be killed. Files are backed up, restored and checksum-verified (a killed run is restored
  on the next start); tests use only the throwaway `<db>_test` database. A unit test keeps
  every mutant's pattern applicable.
* **Browser** (M5, `make e2e`, 22 tests): sign-up and sign-in, redirects, a password
  change signing out another browser, upload/search/extraction, RAG and agent chat, two
  users in two browsers, CSRF rejection, axe scans of every page, keyboard flows and a
  phone viewport.
* **Deployed stack** (M6, `make deploy-acceptance`, `deploy/acceptance.sh` and
  `apps/web/e2e/deploy`): the production images in an isolated Compose project behind
  Caddy over HTTPS. Exposure (only Caddy publishes ports, API and database unreachable
  from other networks, no database egress, TLS reachability of `api.anthropic.com`),
  offline model load, fail-closed startup (second process, worker count, placeholder
  password, insecure web settings), and 8 browser tests (including streaming with scripted models and the 404 CSP check): security headers with a fresh
  nonce and zero CSP violations on every page, upload with the real model, search with
  citations, isolation, password change, axe, and forged forwarding headers against the
  login throttle. `make deploy-drill`: backup, destroy, restore, identical fingerprints.
* **Production configuration** (M6, `tests/unit/test_production_config.py`,
  `tests/integration/test_single_process.py`): every fail-closed rule, no secret in
  errors, the single-process lock.
* **Database roles** (ADR 0040, `tests/integration/test_db_roles.py` and the deployed
  acceptance):
  * every application flow runs as the runtime role `nexus_app`;
  * 24 privileged operations are refused in the tests and 28 in the deployment;
  * tables created by later migrations are granted but not alterable;
  * production refuses a privileged role;
  * each container holds only its own credential.
* Integration sessions hold an exclusive lock per test database, so two sessions cannot
  drop each other's database.

## Documentation

* [Portfolio case study](docs/portfolio.md) · [Deployment guide](docs/deployment.md) · [CHANGELOG](CHANGELOG.md)
* [Architecture overview](docs/architecture/overview.md) (diagrams) · [ADRs](docs/decisions/) · [Image findings](docs/security/image-findings.md)
* [M6 implementation report](docs/milestones/m6-report.md) · [M6 plan](docs/milestones/m6-plan.md)
* [M1 implementation report](docs/milestones/m1-report.md) · [M1 plan](docs/milestones/m1-plan.md) · [M0 report](docs/milestones/m0-report.md)
* [M5 implementation report](docs/milestones/m5-report.md) · [M5 plan](docs/milestones/m5-plan.md)
* [M4 implementation report](docs/milestones/m4-report.md) · [M4 plan](docs/milestones/m4-plan.md) · [Evaluation](eval/README.md)
* [M3 implementation report](docs/milestones/m3-report.md) · [M3 plan](docs/milestones/m3-plan.md)
* [M2 implementation report](docs/milestones/m2-report.md) · [M2 plan](docs/milestones/m2-plan.md)
* Learning: [M6 guide](docs/learning/m6-learning-guide.md) · [M6 interview prep](docs/learning/m6-interview-prep.md) · [M5 guide](docs/learning/m5-learning-guide.md) · [M5 interview prep](docs/learning/m5-interview-prep.md) · [M4 guide](docs/learning/m4-learning-guide.md) · [M4 interview prep](docs/learning/m4-interview-prep.md) · [M3 guide](docs/learning/m3-learning-guide.md) · [M3 interview prep](docs/learning/m3-interview-prep.md) · [M2 guide](docs/learning/m2-learning-guide.md) · [M2 interview prep](docs/learning/m2-interview-prep.md) · [M1 guide](docs/learning/m1-learning-guide.md) · [M1 interview prep](docs/learning/m1-interview-prep.md) · [M0 guide](docs/learning/m0-learning-guide.md) · [M0 interview prep](docs/learning/m0-interview-prep.md)

## Known limitations (v1.0)

Consolidated from M1–M6; the milestone reports have the measurements behind each item.

**Deployment and operations**
* One host and **exactly one API process** (enforced, ADR 0037): concurrency slots,
  login throttling and the ingestion queue are in memory. Scale vertically only.
* Login throttling resets on restart. Ingestion is not durable: a crash fails in-flight
  documents (re-upload retries them); a crash mid-answer or mid-run leaves it
  `interrupted` (no resume).
* The API (and web) container keeps general internet egress (needed for Anthropic); an
  allowlist proxy is a future improvement. The database network has no egress.
* The API connects as `nexus_app`, which can read and write rows only (ADR 0040).
  Remaining exposure if an SQL injection existed (none is known): PostgreSQL's XML
  parser (libxml2, unfixed CVEs) stays reachable through the `xml` type. Every role
  can also change its own password, which would lock the API out until the next
  `make deploy-up`.
* Search waits for the embedding model while a document is being indexed: measured 5.7 s
  median and 7.4 s at worst during a 150-page ingestion with concurrent searches. The web
  layer's API timeout is 10 s.
* Docker Engine 28 or newer is required (older engines expose unpublished container
  ports to routed traffic); `make deploy-up` checks it.
* Backups are logical dumps: the recovery point is the last backup (no PITR). Original
  PDF files are not kept, only their text and chunks.
* Images are built locally (no registry), reproducible in their inputs but not
  bit-for-bit (Debian security updates at build time). Unfixed OS findings are assessed
  in [docs/security/image-findings.md](docs/security/image-findings.md).
* Pages render dynamically (nonce CSP; no Partial Prerendering). `style-src-attr
  'unsafe-inline'` remains for React style attributes (ADR 0038).

**Accounts and security**
* No MFA, email verification or password reset by email (`make deploy-admin` resets).
  Registration, when opened, cannot hide that an address exists (generic refusal,
  throttled); it is closed in production by default.
* Streams and agent runs already running finish after logout or a password change (they
  were authorized when they started; every new request is checked).
* The global daily budget is shared by all users (each also has their own cap), and its
  total is visible to signed-in users.
* MCP is a local developer feature (stdio), not part of the deployment. It is read-only
  in code but uses the application's database role; people who can read the database or
  start the MCP server are outside the per-user boundary (ADR 0033).

**Answers, agent and extraction**
* Grounded answers send passages and questions to Anthropic (disclosed in the UI). The
  budget is enforced conservatively: each question reserves about $0.03, and a cancelled
  or failed answer keeps its reservation.
* No query rewriting; very terse follow-ups rely on the previous question being added to
  the retrieval query.
* Agent runs cost more and take longer than RAG answers; a tight run cap stops research
  early (the answer says what is missing). Agent mode takes no document scope. Tool
  results inside a run are not prompt-cached.
* Extraction checks each fact's page, not its wording, and reads at most 24,000
  characters.
* A citation marker inside a raw HTML line renders as text (the source is still listed).

**Ingestion and search**
* pypdf extraction: no OCR (scanned PDFs fail with `no_extractable_text`), weak on math
  and figure labels, running headers and footers stay in passages.
* Similarity ranking only: no hybrid keyword search, re-ranking or relevance threshold.
  Search slows to about 0.3–1 s while a document is being embedded.

**Evaluation and observability**
* The evaluation corpus is synthetic and small (5 documents, 40 questions); the judge is
  the generating model and scored only part of the answers under the $0.50 cap
  ([eval/README.md](eval/README.md)).
* Traces without `TRACE_CONTENT` show where time and money go, not why an answer is
  wrong. The local Langfuse stack is heavy (six services) and is not part of the
  deployment.

**Accessibility**
* Automated WCAG 2.2 AA checks (axe), keyboard, reflow and text-spacing tests pass;
  checks that need assistive technology (screen readers, voice control) were not run
  (M5 report §6).
