# NEXUS AI

An AI engineering platform built as a production-quality portfolio project.

> **Status: Milestone 3 (Agent mode).** PDFs are ingested and embedded locally (M1). In
> `/chat`, **RAG mode** answers from one retrieval pass and **Agent mode** researches with
> three read-only tools (search, list documents, read pages) in a bounded LangGraph loop.
> Both answer **only from retrieved passages**, streamed live, with every claim linked to
> its document and page (M2). Documents offer a structured **Key facts** extraction. Every
> model call is accounted for against a daily budget. No MCP or authentication yet.

> **Privacy:** for answers and extraction, the question, the retrieved passages or
> document text, and recent turns of the conversation are sent to Anthropic's API.
> Embeddings and search stay local. Use non-sensitive documents.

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
| Frontend | Next.js 16 App Router, strict TypeScript, Tailwind v4, `/documents`, `/search`, `/chat` (RAG/Agent switch, streaming Markdown answers, live research trace with tool progress and retrieved sources, citation chips and sources, Stop, budget panel), "Key facts" on `/documents`, `/status` |
| Quality | Ruff, mypy (strict), pytest (unit · real-DB integration · real-model), ESLint, `tsc`, GitHub Actions (routine CI + separate model workflow) |

## Repository layout

```text
nexus-ai/
├── apps/
│   ├── api/                 # Python backend (uv project, src layout)
│   │   ├── src/nexus_api/   # core/, db/, embeddings/, documents/, llm/, rag/, api/v1/
│   │   ├── migrations/      # Alembic: 0001 pgvector, 0002 documents + chunks, 0003 conversations, 0004 usage ledger
│   │   └── tests/           # unit/ · integration/ (PostgreSQL) · model/ · llm/ (live API) · e2e/
│   └── web/                 # Next.js frontend (src/app, src/components, src/lib)
├── docs/                    # architecture/, decisions/ (ADRs), milestones/, learning/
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
make migrate          # alembic upgrade head (pgvector, documents, chunks, HNSW index)
make models           # one-time: download the pinned embedding model (~490 MB)
# optional, for /chat: put ANTHROPIC_API_KEY=... into .env (never commit it)
make api              # http://127.0.0.1:8000  (docs: /docs)
make web              # http://localhost:3000  (in another terminal)
```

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

## Testing strategy

* **Unit** (`tests/unit`, 185 tests): hermetic. Real ASGI app in-process, database on a closed
  port, a deterministic feature-hashing embedder instead of the neural model, PDFs generated
  in-test (no binary fixtures). Covers chunking invariants, PDF validation/normalisation,
  filename sanitising, size limits (declared and streamed), error contracts, configuration.
* **Integration** (`-m integration`, 92 tests): real PostgreSQL in a throwaway
  `<db>_test` database. Covers ingestion end to end, deduplication incl. concurrent
  duplicates, failure paths, graceful and crash interruption, the bounded queue, "no
  connection held while embedding", cascade delete, keyset pagination, HNSW usage, filtered
  and post-filtered search, schema constraints, and the audit regressions (text-expansion
  bombs, uploads while the model loads, re-ingestion after a model change, concurrent
  retries, shutdown with queued documents).
* **Model** (`-m model`, 12 tests): the real pinned model. Dimension/normalisation,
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
  Last runs: 6/6 (M2, about $0.03), 4/4 (M3, $0.028).
* Routine tests never see the API key, even when `.env` holds one: `tests/conftest.py`
  removes `ANTHROPIC_API_KEY` from the environment, and only `-m llm` gets it back.
* Routine CI never downloads the model and never calls the Anthropic API;
  `.github/workflows/model.yml` verifies the embedding model separately.

## Documentation

* [Architecture overview](docs/architecture/overview.md) · [ADRs](docs/decisions/)
* [M1 implementation report](docs/milestones/m1-report.md) · [M1 plan](docs/milestones/m1-plan.md) · [M0 report](docs/milestones/m0-report.md)
* [M3 implementation report](docs/milestones/m3-report.md) · [M3 plan](docs/milestones/m3-plan.md)
* [M2 implementation report](docs/milestones/m2-report.md) · [M2 plan](docs/milestones/m2-plan.md)
* Learning: [M3 guide](docs/learning/m3-learning-guide.md) · [M3 interview prep](docs/learning/m3-interview-prep.md) · [M2 guide](docs/learning/m2-learning-guide.md) · [M2 interview prep](docs/learning/m2-interview-prep.md) · [M1 guide](docs/learning/m1-learning-guide.md) · [M1 interview prep](docs/learning/m1-interview-prep.md) · [M0 guide](docs/learning/m0-learning-guide.md) · [M0 interview prep](docs/learning/m0-interview-prep.md)

## Known limitations (M3)

* Agent runs cost more and take longer than RAG answers. Measured: $0.02 for a
  three-call run, 7 s; the first tool decision takes about 1.5–5 s at effort `medium`.
  Reservations are conservative, so a tight run cap stops research early; the answer then
  says what is missing.
* Prompt caching covers the tools and the system prompt; tool results inside one run are
  not cached (an option for M4).
* A crash mid-run leaves the run `interrupted`; there is no resume (no checkpointer).
* Agent mode does not take a document scope; the agent chooses its searches.
* Extraction checks each fact's page, not its wording, and reads whole pages from the
  start up to 24,000 characters (stated in the UI before sending; each result reports
  `char_budget` and `chars_sent`).
* MCP is planned for M4.

## Known limitations (M2)

* Grounded answers send passages and questions to Anthropic (disclosed in the UI). Costs
  are computed from public prices (measured: $0.0014–0.0075 per answer, TTFT ≈ 0.7–1.0 s).
  The daily budget is enforced conservatively: each question reserves about $0.03, and a
  cancelled or failed answer keeps that reservation because its usage is never reported.
  Spend is kept in a ledger (`llm_usage`), so deleting conversations does not reset it.
* No query rewriting: very terse follow-ups rely on the previous question being added to
  the retrieval query.
* A citation marker that the model places inside a raw HTML line renders as text (the
  source is still listed).

## Known limitations (M1)

* No authentication/authorization or rate limiting (M5). The API binds to loopback.
* In-process ingestion is not durable: a crash fails in-flight documents (re-upload retries
  them), and only one API process is supported (ADR 0012).
* pypdf extraction: no OCR (scanned PDFs fail with `no_extractable_text`), math symbols and
  figure labels extract poorly, running headers/footers stay in passages (ADR 0010).
* Search ranks by similarity only: no hybrid keyword search, no re-ranking, no relevance
  threshold (e5 scores are compressed). Search slows to ~0.3–1 s while a document is being
  embedded (shared inference lock).
* No Dockerfiles for the API or web app; only PostgreSQL is containerised.
