# M6 Implementation Plan: production deployment and the v1.0.0 release

* Date: 2026-11-29
* Status: **Approved 2026-11-29** (D1–D13) **with the amendments in §A**, which take
  precedence over the rest of this plan where they differ. Implementation starts in a
  later session.
* Builds on: M5 (`13717c8`). M6 is the last milestone before **NEXUS AI v1.0.0**.
* Principles: portfolio-first and realistic. One machine, Docker Compose, no new
  product features, no new infrastructure beyond what a secure single-host deployment
  needs. **No paid API calls** (final acceptance runs without a key; an optional live
  smoke test is a separate decision, D11).

## A. Approved amendments (2026-11-29)

1. **CSP: XSS protection before partial prerendering.** The spike evaluates nonce-based
   CSP (`'nonce-…' 'strict-dynamic'`, which per the Next.js docs needs dynamic rendering)
   and hash-based CSP (hashes of Next's inline scripts, where they are stable per build).
   The choice favours meaningful script restriction over PPR: if nonces need dynamic
   rendering, the workspace pages give up PPR. `'unsafe-inline'` for scripts is
   acceptable only if neither works, and then the report states the exact trade-off:
   which inline scripts exist, why, and what an attacker gains.
2. **Trusted proxies restricted to the intended infrastructure.**
   * The API trusts `X-Nexus-Client-IP` only from the web container's fixed address or
     subnet.
   * Next.js uses exactly one hop (Caddy), and Caddy *replaces* (does not append to)
     any client-supplied `X-Forwarded-For`.
   * Tests show that client-supplied `X-Forwarded-For`, `X-Real-IP`, `Forwarded` and
     `X-Nexus-Client-IP` headers cannot change the IP the throttle uses, so they cannot
     bypass login throttling. This is tested directly against the API and through the
     whole Caddy → web → API chain.
3. **Network: outbound Anthropic access, no inbound access to the API or database.**
   * Three networks:
     * `edge`: Caddy and web;
     * `app`: web and API, not internal, so the API has outbound internet access for
       `api.anthropic.com`;
     * `db`: API and PostgreSQL, `internal: true`, no egress.
   * Neither the API nor PostgreSQL publishes a port.
   * Verified: the API reaches the Anthropic endpoint at the TCP and TLS level, without
     an API call or cost; the API and database ports are unreachable from the host and
     from outside; PostgreSQL has no outbound access.
4. **Pinning and reproducibility.**
   * Base images are pinned by digest (Caddy, Python, Node, pgvector).
   * The embedding model is pinned by revision, and its files are verified by SHA-256 at
     build time.
   * Verified at runtime: the model loads with networking disabled for the container
     (`HF_HUB_OFFLINE=1` and no network on a test run).
   * Two clean builds produce the same locked dependency set; the image labels record
     the git revision.
5. **Scan findings are assessed, not just counted.** Each finding gets severity,
   exploitability (reachable code path?) and applicability (used in production
   images?). Fixable and applicable findings are fixed. Every accepted exception is
   listed in the report with its justification and a review date. The scanner ignore
   files reference that list.
6. **Backup and restore drill in an isolated deployment.** The drill runs in a separate
   Compose project with its own volumes and seed data. It backs up, destroys, restores,
   then compares row counts and checksums of documents and chunks. **The existing
   development database is never used or modified.**
7. **Fail closed at startup, tested.** Production refuses to start with:
   * any unsafe setting from §4.3;
   * placeholder or weak secrets;
   * an unsupported worker count: more than one uvicorn worker, detected from
     `WEB_CONCURRENCY`, the `--workers` setting or a second process registering. One
     API process is the supported model.
8. **Release gate.** The `v1.0.0` tag is created only after M6 is:
   1. implemented;
   2. independently audited;
   3. committed;
   4. pushed (by you);
   5. verified green by remote CI on that commit.
9. **The live smoke test (D11)** needs its own approval and a **fresh** Anthropic key.
   The exposed key is never used.

## 1. Starting point (facts)

* Only PostgreSQL is containerised (`compose.yaml`); the API and web app run from source
  (`make api`, `make web`). Langfuse has its own optional Compose project.
* The API already has:
  * liveness and readiness (`/health/live`, `/health/ready`, with database and model
    checks), and a lifespan that shuts down ingestion, chat, the agent, MCP and tracing
    in order;
  * JSON logs required in production; `/docs` off in production; the session and CSRF
    model, with `__Host-` cookies that need HTTPS.
* Next.js 16 uses Partial Prerendering (Cache Components). Its bundled docs state that
  nonce-based CSP is **incompatible** with PPR. There are no security headers today.
* Several limits are **per process**: generation and agent slots, login throttling, and
  the in-process ingestion queue. The daily budgets are global (advisory lock).
* `TRUSTED_PROXY_IPS` matches exact addresses only; in Compose the web container's
  address is assigned by Docker.
* CI has three jobs (backend, frontend, browser e2e) plus the weekly model workflow.
  There is no image build, dependency audit beyond `npm audit` (local), secret scan or
  release process. Versions are `0.1.0`.

## 2. Release-blocker review of all accepted limitations (M0–M5)

| Limitation (milestone) | Blocks a secure v1.0? | M6 treatment |
|---|---|---|
| No HTTPS; `__Host-` cookies need it (M5) | **Yes** | TLS-terminating reverse proxy in the deployment (D1) |
| API reachable directly would bypass the web layer's Origin/CSRF forwarding (M5) | **Yes** | API and database only on an internal network; only the proxy publishes ports |
| No security headers (clickjacking, MIME sniffing, referrer) (not recorded before) | **Yes** | Headers in Next.js and the proxy; CSP without nonces (D6) |
| Placeholder secrets could reach production (`change-me` in `.env.example`) | **Yes** | Startup validation refuses placeholders and weak values in production (§4.3) |
| Per-process limits multiply with several workers (M4, M5) | **Yes, unless constrained** | Exactly one API process, enforced and documented (D4); vertical scaling only |
| Trusted-proxy list cannot express a Docker network (M5) | **Yes** (per-IP throttling and client IPs wrong) | `TRUSTED_PROXY_IPS` accepts CIDR ranges; Compose pins the internal subnet |
| Exposed Anthropic key (M4) | **Yes, until confirmed rotated** | Release checklist: the new key is in place, the old one revoked, history scanned |
| In-process ingestion is not durable (M1) | No (single process; failed documents can be re-uploaded) | Documented |
| Login throttling resets on restart (M5) | No (with one process; restarts are rare) | Documented |
| No MFA, email verification, reset by email (M5) | No (portfolio scale; admin CLI) | Future improvements |
| Registration reveals taken emails (M5) | No (closed in production by default) | Documented |
| Running streams survive logout (M5) | No (bounded, owner-scoped) | Documented |
| MCP scope not a boundary against the local operator (M4/M5) | No (stdio is local-only and not part of the deployment) | MCP stays a developer feature; not exposed by the deployment |
| Aggregate spend visible to signed-in users (M5) | No | Documented |
| OCR, hybrid search, re-ranking, query rewriting (M1/M2) | No (features) | Future improvements |
| Synthetic evaluation, partial judge coverage (M4) | No | Documented |
| Accessibility checks needing people (M5) | No (documented) | Release notes list them |

## 3. Decisions requiring approval (recommendation first)

| # | Decision | Recommendation | Alternatives |
|---|---|---|---|
| D1 | TLS | **Caddy** as the only public container (ports 80/443): automatic Let's Encrypt for a real domain; `tls internal` (local CA) for `https://localhost` demos. It sets HSTS for real domains only | Bring-your-own reverse proxy (documented requirements only); nginx with manual certificates |
| D2 | Base images | **`python:3.12-slim-bookworm` + uv** (multi-stage, `uv sync --locked --no-dev`, CPU-only torch already in the lock) and **`node:24-bookworm-slim`** with Next.js `output: "standalone"`. Non-root users, read-only root filesystem where possible, no build tools in the final stage, pinned by digest | Distroless (harder debugging, Python wheels with native libs); Alpine (musl issues with torch) |
| D3 | Embedding model | **Baked into the API image** at build time, at the pinned revision (offline at runtime, ready in seconds, reproducible; about +500 MB) | Downloaded into a volume at first start (network at runtime, slower first boot) |
| D4 | Concurrency model | **One API process** (`uvicorn`, one worker), enforced: the container command fixes it and the docs explain why (per-process slots, throttling, ingestion queue). Scale vertically (`EMBEDDING_THREADS`, CPU and RAM limits) | Shared limits in PostgreSQL for several workers (new complexity; not needed at portfolio scale) |
| D5 | Migrations | **A one-shot `migrate` service** (API image, `alembic upgrade head`) that the API waits for (`service_completed_successfully`). Never at API startup; downgrade only manually | Migrate in the API's lifespan (races with several starts; failures look like API crashes) |
| D6 | Security headers and CSP | *(Amended, §A.1: nonce or hash CSP evaluated first; the policy below is the fallback only.)* Headers on every response: `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `Permissions-Policy` (camera, microphone, geolocation off), `Cross-Origin-Opener-Policy: same-origin`, and a **CSP without nonces**: `default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'`. HSTS from Caddy on real domains. Rationale: nonce CSP would require giving up PPR on every page (per the Next.js docs) | Nonce-based CSP with PPR disabled (stronger script policy, slower pages, larger change); no CSP |
| D7 | Dependency and security scanning | In CI: **`pip-audit`** on the locked API dependencies (run via `uvx`), **`npm audit --audit-level=high`**, **Trivy** on both built images (fail on fixable HIGH/CRITICAL), **gitleaks** over the full history; **Dependabot** weekly for pip, npm and GitHub Actions | Only `npm audit` and Dependabot; a commercial scanner |
| D8 | Image publishing | **Build and scan in CI on every push; no registry push** for v1.0 (users build locally with one command). Optionally publish to GHCR on the `v1.0.0` tag later | Push to GHCR on every tag now (needs `packages: write`, image retention) |
| D9 | Backups | **`deploy/backup.sh` / `restore.sh`** around `pg_dump -Fc` and `pg_restore` run inside the database container, writing to a host directory; documented cron example and a restore drill as part of acceptance. No backup service container | A sidecar backup container; WAL archiving / PITR (beyond portfolio scope) |
| D10 | Final acceptance | Playwright against the **real Compose stack through Caddy** (production images, real embedding model, `ANTHROPIC_API_KEY` unset): sign-up, upload, ingestion, search with citations, isolation, account flows, security headers, accessibility. The existing scripted-model e2e job keeps covering chat, agent and extraction | Only the scripted e2e job |
| D11 | Live smoke test with a fresh key | **Not by default** (§A.9: separate approval and a fresh key, never the exposed one). If approved: one RAG answer and one extraction against the production stack, at most $0.05, report saved | Include it by default |
| D12 | Diagrams and documentation | **Mermaid diagrams in Markdown** (rendered by GitHub): system context, deployment topology, request flow with auth and CSRF, data model with ownership, and the RAG/agent sequence. A portfolio overview `docs/portfolio.md` (problem, architecture, decisions, trade-offs, results, limitations) linking the ADRs and milestone reports | Exported PNG/SVG diagrams (drift from the code) |
| D13 | Versioning | **v1.0.0**: versions in `pyproject.toml` and `package.json`, a `CHANGELOG.md` (M0–M6 summary), the API's reported version, an **annotated tag `v1.0.0` created locally**; you push the tag | Calendar versioning; GitHub Release notes in addition (optional, by you) |

## 4. Design

### 4.1 Deployment topology (`deploy/compose.yaml`, Compose project `nexus-prod`)

```text
 Internet ──443/80──▶ caddy ──(edge net)──▶ web:3000 (Next.js standalone, non-root)
                                               │ (internal net, no published ports)
                                               ▼
                                            api:8000 (uvicorn, 1 process, non-root)
                                               │
                                               ▼
                                            postgres:5432 (pgvector, volume)
   migrate (one-shot, api image: alembic upgrade head) ── before api starts
   volumes: pgdata, caddy_data, caddy_config      backups: host directory via scripts
```

* Only Caddy publishes ports (§A.3).
  * Networks: `edge` (Caddy and web), `app` (web and API; outbound internet for
    `api.anthropic.com`), `db` (API and PostgreSQL, `internal: true`, no egress).
  * Neither the API nor PostgreSQL publishes a port.
* Trusted proxies (§A.2):
  * the `app` subnet is pinned, and the web container gets a fixed address on it;
  * the API trusts exactly that address (`TRUSTED_PROXY_IPS=<web address>/32`);
  * Next.js runs with `TRUSTED_PROXY_HOPS=1`;
  * Caddy overwrites `X-Forwarded-For` with the client's address, never appending to
    a client-supplied value.
* `restart: unless-stopped`, health checks on every service, and `depends_on` with
  `condition: service_healthy` or `service_completed_successfully`.
* The development `compose.yaml` stays as it is (database on loopback for local work).

### 4.2 Images

* **API:** `deploy/api.Dockerfile`, multi-stage.
  * Build: uv, `uv sync --locked --no-dev`, then download the pinned model into
    `/opt/models`.
  * Runtime: the venv, the model and `/app` only; `EMBEDDING_CACHE_DIR=/opt/models`,
    `HF_HUB_OFFLINE=1`; user `nexus` (uid 10001).
  * Command: `uvicorn nexus_api.main:create_app --factory --host 0.0.0.0 --port 8000
    --workers 1 --timeout-graceful-shutdown 25 --proxy-headers` with
    `--forwarded-allow-ips` set to the internal subnet.
  * `HEALTHCHECK` against `/api/v1/health/live`. No dev or eval dependencies.
* **Web:** `deploy/web.Dockerfile`: `npm ci`, `next build` with `output: "standalone"`,
  then a runtime of `node server.js` as a non-root user. It contains no source maps or
  dev dependencies.
* Both have a `.dockerignore` (no `.env`, `.git`, `node_modules`, caches or test
  artefacts), and labels (version, revision, source).

### 4.3 Configuration and startup validation (fail closed)

* One `deploy/.env.production.example` that documents every variable. Real values
  live in `deploy/.env` (git-ignored; created by `make deploy-init`, which generates
  strong random database and other secrets).
* The API refuses to start in production when any of these hold:
  * `POSTGRES_PASSWORD` is a known placeholder or shorter than 16 characters;
  * `CORS_ORIGINS` is not `https://…`;
  * `TRUSTED_PROXY_IPS` is empty or `0.0.0.0/0`;
  * `REGISTRATION_ENABLED` is unset (it must be an explicit choice in production);
  * `TRACE_CONTENT=true`;
  * the budgets are missing or zero;
  * more than one worker (§A.7).

  Each error is one clear message naming the variable, never its value.
* The web app validates its configuration at server start (`instrumentation.ts`):
  * `SESSION_COOKIE_INSECURE` is refused in production;
  * `API_BASE_URL` must be the internal service address;
  * `TRUSTED_PROXY_HOPS` must be 0 or 1.
* `TRUSTED_PROXY_IPS` accepts addresses and CIDR ranges (`ipaddress.ip_network`);
  `0.0.0.0/0` is refused in production.

### 4.4 Lifecycle: migrations, start, shutdown, upgrade

1. `make deploy-up`: build, then `migrate` runs, then the API starts and becomes ready
   (model loaded, recovery done), then the web app, then Caddy.
2. **Readiness** (`/health/ready`) gates the API's health check, so web and Caddy wait
   for a ready API. **Liveness** only restarts a hung process.
3. **Graceful shutdown:** the API gets SIGTERM and stops accepting requests; in-flight
   requests get up to 25 s; streams are closed with their outcome recorded (the
   existing lifespan order). The web app drains for 20 s (Next.js recommends 10–30 s).
   `stop_grace_period: 30s`.
4. **Upgrade:** back up, `git pull`, `make deploy-up` (rebuild, migrate, restart).
   **Rollback:** restore the backup and check out the previous tag. Downgrade migrations
   only manually, after a backup.
5. **First admin:** with registration closed, run `make deploy-admin ARGS="create-user
   --email …"` (the existing CLI in the API container).

### 4.5 Resource limits and concurrency assumptions

* Compose `deploy.resources.limits`, sized from M1–M4 measurements:
  * api: 2 CPUs, 2.5 GiB (model about 1.1 GB RSS);
  * web: 1 CPU, 512 MiB;
  * postgres: 1 CPU, 1 GiB;
  * caddy: 0.5 CPU, 128 MiB.
* Documented capacity assumptions: one API process; `LLM_MAX_CONCURRENT_GENERATIONS` 4;
  agent runs 2; ingestion one document at a time; tens of users, not thousands. Budgets
  bound spend regardless of load.
* The PostgreSQL pool stays within `max_connections` (API pool 5 + 5 overflow).

### 4.6 Backup and recovery

* `deploy/backup.sh`: `pg_dump -Fc` inside the database container, written as
  `backups/nexus-<UTC timestamp>.dump`, plus a checksum. Retention is configurable
  (default 14 files).
* `deploy/restore.sh <file>`:
  1. confirm the target;
  2. stop api and web;
  3. `pg_restore --clean --if-exists` into a fresh database;
  4. run migrations;
  5. start the services again.
* A **restore drill** is part of acceptance, in an **isolated** Compose project with its
  own volumes and seed data (§A.6): back up, destroy, restore, then compare row counts
  and checksums. The development database is never touched. The docs give a cron example and say where uploads live (in the database:
  documents and chunks; no separate file store).

### 4.7 CI/CD and production build verification

* New job **`images`** (on push and pull request):
  1. build both images with BuildKit cache;
  2. run Trivy;
  3. start the stack with Compose (Caddy `tls internal`, no API key);
  4. wait for health;
  5. run the deployment acceptance tests (D10);
  6. tear down.
* New job **`audit`**: `pip-audit`, `npm audit --audit-level=high`, gitleaks (full
  history).
* Dependabot configuration for pip, npm and GitHub Actions (weekly, grouped).
* Every action is pinned by commit SHA (as `setup-uv` already is). The existing jobs are
  unchanged and stay offline.

### 4.8 Final end-to-end acceptance (no key, no paid calls)

`apps/web/e2e/deploy/*.spec.ts`, against `https://localhost` (Caddy local CA, ignored
by the test browser only):
* **Security headers:** HSTS on non-local domains is verified only by configuration.
* **Exposure:** the API and database are unreachable from the host (connection refused
  on their ports).
* **Cookies:** `__Host-` with `Secure`.
* Sign-in → upload → ingestion with the **real** embedding model → search with page
  citations.
* Chat shows its "not configured" state cleanly.
* Isolation between two users.
* Password change and session revocation.
* axe on every page.
* The restore drill (scripted, outside the browser, isolated project).
* Forged forwarded headers through Caddy do not change the throttled client IP (§A.2).
* Network checks: the API has TLS reachability to `api.anthropic.com:443` (no request
  sent); the API and database are unreachable from the host; PostgreSQL has no egress
  (§A.3).
* Offline model load with networking disabled (§A.4).

### 4.9 Documentation

* **README:** a "Deploy" section (requirements, `make deploy-init`, `deploy-up`, first
  admin, upgrade, backup and restore, troubleshooting), and the v1.0 status.
* **`docs/deployment.md`:** topology, configuration reference, security model (TLS, the
  internal network, trusted proxy, headers, cookies, CSRF), lifecycle, resource sizing,
  operations runbook.
* **`docs/architecture/overview.md`** updated, with the Mermaid diagrams (D12).
* **`docs/portfolio.md`:** a concise technical case study for reviewers.
* **`CHANGELOG.md`**, ADRs 0036–0039 (deployment topology and TLS, images and the
  single-process model, security headers and CSP, release and supply-chain scanning),
  the M6 report, learning guide and interview prep.
* **Known limitations and future improvements**, consolidated in one place.

## 5. Implementation sequence

0. **Offline spike ($0):**
   * image sizes and build time;
   * Caddy `tls internal` with the browser tests;
   * Next.js standalone with `cacheComponents` and the proxy;
   * **CSP: nonce-based (dynamic rendering) and hash-based variants first**, then the
     fallback; measure what each costs (§A.1);
   * the uvicorn shutdown timing with an open SSE stream;
   * Trivy and pip-audit baseline findings, assessed by severity, exploitability and
     applicability (§A.5);
   * Caddy header handling with forged `X-Forwarded-For` (§A.2);
   * outbound reachability and the internal-only database network (§A.3).
1. **Configuration:** CIDR trusted proxies, production startup validation (API and web)
   with tests.
2. **Images:** API and web Dockerfiles, `.dockerignore`, the baked model, non-root,
   health checks, `output: "standalone"`.
3. **Compose deployment:** networks, migrate service, Caddy, resource limits, Make
   targets (`deploy-init`, `deploy-up`, `deploy-down`, `deploy-logs`, `deploy-admin`,
   `deploy-backup`, `deploy-restore`).
4. **Security headers and CSP;** check that nothing breaks (axe and e2e).
5. **Backup and restore scripts;** restore drill.
6. **CI:** `images` and `audit` jobs, Dependabot, SHA-pinned actions; fix or document
   scanner findings.
7. **Deployment acceptance tests** against the Compose stack; the full regression of
   M0–M5 (unit, integration, model, browser, security mutants).
8. **Documentation, diagrams, portfolio page, CHANGELOG,** ADRs 0036–0039, report,
   learning materials.
9. **Independent audit of M6**, then commit. You push; remote CI must be green on that
   commit (§A.8).
10. **Release checklist** (§7), then version 1.0.0 and the annotated tag `v1.0.0`,
    created only after step 9 is verified; you push the tag.

## 6. Definition of done

- [ ] Both images build reproducibly, run as non-root, contain no secrets, dev dependencies or test code; Trivy reports no fixable HIGH/CRITICAL
- [ ] `make deploy-up` on a clean machine brings up a working HTTPS stack; only Caddy publishes ports; API and database unreachable from outside
- [ ] Production startup refuses unsafe configuration with clear messages (tested)
- [ ] Migrations run once before the API; upgrade and rollback documented
- [ ] Health, readiness and graceful shutdown verified (an open stream is closed with its outcome recorded)
- [ ] Trusted proxy chain correct end to end (client IP reaches the API's throttle only via Caddy → web)
- [ ] Security headers and CSP present on every page, with no breakage (axe and e2e)
- [ ] Backup and restore scripts work; restore drill passes with identical row counts
- [ ] CI builds, scans and runs the deployment acceptance tests; audit job green; Dependabot configured
- [ ] All M0–M5 suites pass; security mutants 19/19 killed; no paid API calls
- [ ] README deploy section, deployment guide, diagrams, portfolio page, CHANGELOG, ADRs, report, learning materials
- [ ] CSP decision made on evidence (nonce/hash first); any inline-script allowance documented with its exact trade-off
- [ ] Forged forwarded headers cannot bypass login throttling (direct and through the chain)
- [ ] Outbound Anthropic reachability verified; API and database unreachable from outside; database network without egress
- [ ] Images and model pinned; offline model load verified; reproducible builds
- [ ] Scan findings assessed; exceptions documented with justification and review date
- [ ] Restore drill passes in an isolated deployment; development database untouched
- [ ] Production startup fails closed (unsafe config, placeholder secrets, worker count), tested
- [ ] M6 independently audited, committed, pushed, remote CI green
- [ ] Release checklist complete; version 1.0.0; annotated tag `v1.0.0` created after the CI gate (pushed by you)

## 7. Release checklist (v1.0.0)

1. The exposed Anthropic key is revoked. A fresh key, if used at all, is configured only
   in `deploy/.env` (never in the repository). gitleaks is clean over the full history.
2. M6 is independently audited, committed and pushed, and **remote CI is green on that
   exact commit** (backend, frontend, e2e, images, audit, model). No tag before this
   (§A.8).
3. Deployment acceptance passes on a clean clone (fresh volumes), and the restore drill
   passes.
4. Production configuration review:
   * registration closed (or explicitly opened);
   * strong database password;
   * budgets set;
   * `TRACE_CONTENT=false`;
   * domain and email for Let's Encrypt.
5. Docs reviewed: install, deploy, operate, limitations.
6. Versions are 1.0.0, and the CHANGELOG is dated.
7. Annotated tag `v1.0.0` with a short summary; you push `main` and the tag.

## 8. Out of scope (future improvements)

* Kubernetes and multi-host deployments.
* Several API workers with shared limits.
* A durable job queue.
* MFA, email verification and password reset by email.
* OCR, hybrid search and re-ranking.
* MCP over HTTP with OAuth.
* A read-only database role for MCP.
* Point-in-time recovery.
* Hosted observability.
* Publishing images to a registry.
* A cross-model judge for evaluation.

## 9. Risks

* **Image size and build time** (CPU torch and the model, about 2 GB): BuildKit cache in
  CI, a slim runtime stage; measured in the spike.
* **CSP:** if nonces require dynamic rendering, the workspace pages lose PPR and render
  slower; that cost is accepted in favour of script restriction (§A.1). Hashes may
  break when Next.js changes its inline scripts between versions, which a CI check would
  catch.
* **Egress:** the API needs outbound internet, so a compromised API process could reach
  external hosts. An egress allowlist (proxy to `api.anthropic.com` only) is a possible
  hardening, assessed in the spike but not required for v1.0.
* **TLS in CI and local demos** uses Caddy's local CA. Real certificates need a public
  domain and open ports 80/443 (documented).
* **Scanner findings in transitive dependencies** may need upgrades. Each is either fixed
  or documented with a justification; none is ignored silently.
