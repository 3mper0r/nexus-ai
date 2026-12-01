# Changelog

All notable changes. Versions follow [Semantic Versioning](https://semver.org/); the
format follows [Keep a Changelog](https://keepachangelog.com/).

## [1.0.0] - 2026-12-01

The first deployable release (milestone M6). No new product features.

### Added
* **Production deployment** (`deploy/`, ADR 0036): Docker Compose project `nexus-prod`
  with Caddy as the only public container (automatic HTTPS: Let's Encrypt or a local CA
  for `localhost`; HTTP→HTTPS 308; HSTS for real domains), the web and API images, a
  one-shot `migrate` service, and PostgreSQL on an internal network without egress.
* **Images** (ADR 0037): multi-stage, digest-pinned bases, non-root, read-only root
  filesystems, Debian security updates; the embedding model baked in at its pinned
  revision and verified by SHA-256, loaded offline.
* **Fail-closed production configuration**: the API refuses placeholder or weak secrets,
  non-HTTPS CORS origins, public or broad trusted proxies, implicit registration,
  content tracing, non-positive budgets, non-JSON logs and more than one worker; a
  PostgreSQL advisory lock enforces exactly one API process. The web server refuses
  insecure cookies and more than one proxy hop. Errors name variables, never values.
* **Security headers and a nonce-based CSP** with `'strict-dynamic'` on every page
  (ADR 0038).
* **Operations**: `make deploy-init|build|up|down|ps|logs|admin|backup|restore`, backup
  and restore scripts with checksums and retention, an isolated restore drill
  (`make deploy-drill`) and an isolated deployed-stack acceptance
  (`make deploy-acceptance`).
* **CI** (ADR 0039): `audit` job (pip-audit, npm audit, gitleaks) and `images` job
  (build, Trivy, drill, deployed-stack acceptance through Caddy); every action pinned by
  commit SHA; Dependabot for Actions, uv, npm and Docker.
* Documentation: deployment guide, Mermaid architecture diagrams, portfolio case study,
  image-finding assessment, ADRs 0036–0039, M6 report, learning guide and interview prep.

### Changed
* Partial Prerendering (`cacheComponents`) is disabled: a nonce CSP needs every page
  rendered per request (ADR 0038).
* `TRUSTED_PROXY_IPS` accepts CIDR ranges and plain comma-separated values (the JSON
  decoding of the M5 version broke the CI browser job).
* Settings never echo input values in validation errors; empty variables count as unset.
* Versions are 1.0.0 (API package, OpenAPI and the startup log; web package).

### Fixed
* The single-process lock is released explicitly at shutdown (closing a pooled
  connection would have kept it).

### Security and reliability (M6 independent audit)
* **F2: 404 pages.** The 404 page was prerendered without the CSP nonce, so its scripts
  were blocked and it never hydrated. Every route now renders per request.
* **F3: single-process lock.** A database restart silently dropped the lock, and a second
  API process could start next to the running one. A watchdog now re-takes the lock,
  reports not ready meanwhile, and stops this process if another one holds the lock.
* **F4: restore.** A failed restore destroyed the live database first. Restore now goes
  into a scratch database and swaps only on success, keeping the previous one for undo.
  Checksums are required, paths are resolved correctly, and failed backups leave no
  partial file (F5–F7).
* **F11: images.** The public Caddy image (2.10.2) had 106 fixable HIGH/CRITICAL findings
  and was not scanned. It is now Caddy 2.11.9, and CI scans all four deployed images.
  PostgreSQL is built from `deploy/postgres.Dockerfile` (Debian updates, runs as
  `postgres`, no gosu).
* **F8–F10: container privileges.**
  * no setuid/setgid programs in our images;
  * all capabilities dropped (Caddy keeps `NET_BIND_SERVICE`);
  * model files read-only;
  * pip and yarn removed from the runtimes.
* **F1:** Docker Engine 28+ is required and checked.
* **F13: least-privilege database roles** (ADR 0040), implemented before release.
  * **Roles:** the API connects as `nexus_app` (rows only) and migrations run as
    `nexus_owner`; the superuser exists only in the database container and the
    one-shot `db-init`, which provisions roles, pgvector, ownership, grants and default
    privileges idempotently.
  * **Credentials:** they move to `deploy/.env.db`, and each container receives only its
    own.
  * **Startup:** production refuses a privileged role.
  * **Also closed (R1, R2):** the maintenance databases and large-object creation.
* **F12:** base images are on literal `FROM` lines for Dependabot; Node 24.22.3.
* **Acceptance extended:**
  * exposure checks with positive controls, over all addresses;
  * the edge and the hardening;
  * database-restart resilience;
  * streaming and answer rendering through the whole chain;
  * graceful and crash interruption with spend reservations;
  * a damaged-backup phase in the restore drill.

### Fixed after the first push (2026-12-01; M6 report §12)
* **Cancelled answers and runs are stored before their slot is released.**
  * **Problem:** under the streaming response's cancel scope, the shielded final writes
    ran detached, and the agent's graph task was cancelled without being awaited. A
    freed slot could therefore precede the stored `cancelled` outcome, and shutdown could
    cut off such a write and leak its connection (a rare CI flake).
  * **Fix:** must-complete writes are tracked per answer and run (`BackgroundWork`).
    Slots are released when that run's writes have landed, after at most 30 s, and
    shutdown drains them, bounded, before disposing the engine.
* **The web image enforces the Node version:** `npm ci` in the image now runs with the
  app's `.npmrc` (`engine-strict`). Before, a Node 26 base image built and passed CI.
* `spent_today` type-checks with SQLAlchemy 2.0 and 2.1 (the lock still pins 2.0).

### Security and reliability (after the first push)
* **Test runs cannot migrate a development or production database:** with
  `APP_ENV=test`, migrations refuse any database without a `_test` or `_e2e` suffix,
  before connecting. CI's backend and model jobs use the disposable `nexus_ci_test`. This
  closes the gap through which the development database was migrated to `0007` during
  the investigation; it was verified intact (M6 report §12.3).
* **Dependabot:**
  * react and react-dom are updated together;
  * TypeScript majors wait for typescript-eslint support;
  * Python and Node base images stay on the locked 3.12 and 24 lines.

  Tests fail if an image leaves the locked toolchain.

### Security advisories published on 2026-12-01 (M6 report §12.7)
* **Caddy:** the edge now runs `nexus-caddy`, built from the same digest-pinned
  `caddy:2.11.9-alpine` plus `apk upgrade`, like the other three images. This fixes
  OpenSSL CVE-2026-124709, a QUIC denial of service (QUIC was not published).
  * CI builds and scans the image.
  * Preflight requires it.
  * The acceptance setuid check covers it.
* **cross-spawn 7.0.6 → 7.1.2** (GHSA-ghv9-86vm-4v8m, Windows-only, dev dependency of
  ESLint): a lockfile-only change.

## M5 - 2026-11-29 (`13717c8`)
Accounts with email and password, server-side sessions and CSRF (ADR 0031); per-user
ownership in services and SQL, per-user daily budget (ADR 0032); MCP access boundary
(ADR 0033); existing data migrated to a bootstrap owner (ADR 0034); one accessible
workspace UI, WCAG 2.2 AA checked with axe and by hand (ADR 0035); Playwright browser
tests in CI; security mutation testing (19 mutants).

## M4 - 2026-11-29 (`3ee088d`)
MCP server over stdio with three read-only tools and an optional MCP agent backend;
Langfuse tracing (local, off by default, metadata only); evaluation dataset with retrieval
metrics in CI and a capped paid answer evaluation with RAGAS.

## M3 - 2026-11-28 (`c3b60a8`)
Agent mode: a bounded LangGraph `StateGraph` with strict read-only tools, hard limits,
persisted traces and per-call accounting; structured "key facts" extraction with
validated page provenance.

## M2 - 2026-11-28 (`69fadde`)
Grounded answers with Claude: retrieval into `search_result` blocks, streamed answers over
SSE, validated page citations, persistent conversations, a reservation-based daily budget,
prompt caching, cancellation and crash recovery.

## M1 - 2026-11-27 (`a839ad4`)
PDF ingestion (validation, per-page extraction, token-aware chunking, background queue,
deduplication, recovery), local multilingual embeddings (`multilingual-e5-small`), pgvector
search with an HNSW index, `/documents` and `/search` pages.

## M0 - 2026-11-24 (`ac80017`)
Project foundation: FastAPI app factory, settings, structured logging, error envelope,
health endpoints, PostgreSQL with pgvector and Alembic, Next.js 16 frontend, CI.
