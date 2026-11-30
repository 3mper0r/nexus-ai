# Architecture decision records

Format: context → decision → consequences (incl. trade-offs and alternatives rejected).
Status values: Proposed · Accepted · Superseded.

| # | Title | Status |
|---|---|---|
| [0001](0001-monorepo-layout.md) | Monorepo with independent app toolchains | Accepted |
| [0002](0002-uv-and-python-quality-tooling.md) | uv, Ruff and strict mypy for Python | Accepted |
| [0003](0003-async-sqlalchemy-asyncpg.md) | Async SQLAlchemy 2.0 + asyncpg, explicit session lifecycle | Accepted |
| [0004](0004-pgvector-managed-by-alembic.md) | pgvector on PostgreSQL 17, extension managed by Alembic | Accepted |
| [0005](0005-health-probe-semantics.md) | Separate liveness and readiness probes | Accepted |
| [0006](0006-request-correlation-and-error-envelope.md) | Request correlation and a single error envelope | Accepted |
| [0007](0007-frontend-server-side-api-access.md) | Server-side API access from Next.js with Cache Components | Accepted |
| [0008](0008-integration-test-database-policy.md) | Integration tests: real database, throwaway schema, fail-not-skip | Accepted |
| [0009](0009-document-and-chunk-data-model.md) | Document and chunk data model, content-hash deduplication | Accepted |
| [0010](0010-pdf-extraction-with-pypdf.md) | PDF extraction with pypdf instead of PyMuPDF | Accepted |
| [0011](0011-local-multilingual-embeddings.md) | Local multilingual embeddings (multilingual-e5-small) on CPU | Accepted |
| [0012](0012-in-process-background-ingestion.md) | Bounded in-process background ingestion with explicit recovery | Accepted |
| [0013](0013-page-bounded-token-aware-chunking.md) | Page-bounded, token-aware chunking | Accepted |
| [0014](0014-vector-search-hnsw-cosine.md) | Vector search with HNSW, cosine distance and iterative scans | Accepted |
| [0015](0015-upload-limits-and-validation.md) | Upload path, size limits and validation | Accepted |
| [0016](0016-rag-pipeline-and-answer-generator.md) | RAG pipeline and the `AnswerGenerator` boundary (LangChain `ChatAnthropic`) | Accepted |
| [0017](0017-grounding-and-search-result-citations.md) | Grounding and native `search_result` citations | Accepted |
| [0018](0018-prompt-layout-and-caching.md) | Prompt layout for prompt caching | Accepted |
| [0019](0019-streaming-cancellation-and-transactions.md) | SSE streaming, cancellation and transaction boundaries | Accepted |
| [0020](0020-token-and-cost-controls.md) | Token and cost controls with race-free budget enforcement | Accepted |
| [0021](0021-chat-ui-markdown-and-error-model.md) | Chat UI, safe Markdown and the error model | Accepted |
| [0022](0022-agent-orchestration-with-langgraph.md) | Agent orchestration with an explicit LangGraph `StateGraph` | Accepted |
| [0023](0023-agent-tools-limits-and-security.md) | Agent tools, execution limits and security | Accepted |
| [0024](0024-agent-run-persistence-and-accounting.md) | Agent run persistence and per-call accounting | Accepted |
| [0025](0025-structured-extraction.md) | Structured extraction with validated page provenance | Accepted |
| [0026](0026-mcp-server-over-stdio.md) | An MCP server over stdio, as a thin adapter over the agent's tools | Accepted |
| [0027](0027-mcp-client-allowlist-and-parity.md) | The agent's optional MCP backend: allowlist, pinned schemas, parity | Accepted |
| [0028](0028-tracing-with-langfuse.md) | Tracing with self-hosted Langfuse: off by default, metadata only, never fatal | Accepted |
| [0029](0029-evaluation-dataset-and-metrics.md) | Evaluation dataset and deterministic metrics | Accepted |
| [0030](0030-evaluation-cost-control-and-ci.md) | Answer evaluation with RAGAS: one hard cap, a guarded judge, outside CI | Accepted |
| [0031](0031-authentication-and-sessions.md) | Accounts, server-side sessions and CSRF, owned by the API | Accepted |
| [0032](0032-ownership-and-authorization.md) | Per-user ownership enforced in services and SQL; per-user daily budget | Accepted |
| [0033](0033-mcp-access-boundary.md) | MCP access boundary: one user per external server, owner per call when delegated | Accepted |
| [0034](0034-existing-data-migration.md) | Existing data goes to a bootstrap owner without credentials | Accepted |
| [0035](0035-product-ui-and-accessibility.md) | One workspace, a small component set, WCAG 2.2 AA with automated and manual checks | Accepted |
| [0036](0036-deployment-topology-tls-and-operations.md) | One-host Compose deployment behind Caddy, three networks, scripted backups | Accepted |
| [0037](0037-images-and-single-process-model.md) | Pinned non-root images with the model baked in; exactly one API process; fail-closed configuration | Accepted |
| [0038](0038-security-headers-and-nonce-csp.md) | Nonce-based CSP with dynamic rendering; Partial Prerendering given up | Accepted |
| [0039](0039-supply-chain-scanning-and-release.md) | Dependency, image and secret scanning in CI; release gated on audit and green CI | Accepted |
| [0040](0040-least-privilege-database-roles.md) | Least-privilege database roles: administrator, schema owner, runtime | Accepted |
