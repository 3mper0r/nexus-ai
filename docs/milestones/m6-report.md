# M6 implementation report: production readiness (v1.0.0 candidate)

* Date: 2026-11-30. Plan: [m6-plan.md](m6-plan.md) (`c2180ef`, amendments §A binding).
* State: **implemented, independently audited (§10), fixes verified; not committed, not
  tagged.** Pending: your release approval, the commit, your push, green remote CI on
  that commit, then the tag.
* **Paid API calls: none. Spend: $0.00.** The exposed key was never used; no key was
  configured in any deployment.
* The development database was not modified: revision `0006`, same documents and
  conversations before and after. Every destructive test ran in its own Compose project
  (`nexus-spike`, `nexus-drill`, `nexus-accept`) or in the throwaway test databases.

## 1. Preflight

* **CI #7 (M5) failed in the e2e job**, reproduced locally in the Playwright container
  with the CI environment. Cause: `TRUSTED_PROXY_IPS=127.0.0.1,::1` from `.env.example`
  was JSON-decoded by pydantic-settings. Fix: `NoDecode` with CIDR validation, plus
  tests. The CI-faithful repro now passes 22/22. CI #8 (`c2180ef`, docs only) is
  expected to fail the same way until M6 is pushed.
* Model workflow: green. `actions/upload-artifact` moved to the Node 24 build (v7.0.2,
  SHA-pinned).

## 2. Spike results ($0)

| Question | Result |
|---|---|
| Nonce or hash CSP (A.1) | **Hashes infeasible:** 2 of 9 inline scripts change per request. **Nonce with PPR:** 9/20 scripts nonced, 11 violations, no hydration. **Nonce with dynamic rendering:** 18/18 nonced, 0 violations. Decision: nonce CSP, `cacheComponents` off (ADR 0038) |
| Images, offline model (A.4) | Both images build from pinned digests and locks; the model is verified by SHA-256 and loads with `--network none` |
| Three networks (A.3) | The API completes a TLS handshake with `api.anthropic.com` (no request sent). PostgreSQL has no egress and no external DNS. API, DB and web are unreachable from another network |
| Trusted proxy (A.2) | Forged `X-Forwarded-For`, `X-Real-IP`, `Forwarded` and `X-Nexus-Client-IP` are discarded by Caddy; with 3 allowed failures per IP, the 4th forged attempt is throttled |
| HTTPS (Caddy) | Local CA for `localhost`; HTTP→HTTPS 308; `__Host-` cookies `Secure`; headers on every response |
| Resources, single process | See §5; a second API process exits with status 3 |

The spike succeeded, so implementation continued without an intermediate approval, as
instructed.

## 3. What was built

| Area | Files |
|---|---|
| Images | `deploy/api.Dockerfile`, `deploy/web.Dockerfile`, `.dockerignore`, `deploy/model.sha256` |
| Compose, TLS, networks | `deploy/compose.yaml`, `deploy/Caddyfile`, `deploy/.env.production.example`, `deploy/init-env.sh`, `deploy/preflight.sh` |
| Headers and CSP | `apps/web/src/proxy.ts`, `apps/web/next.config.ts` (standalone output, PPR off, no `X-Powered-By`) |
| Fail-closed configuration | `core/config.py` (`production_problems`, CIDR proxies, `hide_input_in_errors`, empty = unset), `apps/web/src/instrumentation.ts` + `instrumentation-node.ts` |
| Single process | `core/single_process.py`, `main.py` (lifespan), `--workers 1`, `WEB_CONCURRENCY` |
| Migrations | one-shot `migrate` service; the API waits for its success |
| Health and shutdown | Compose healthchecks (API readiness, web, Caddy `:2020`), `stop_grace_period` 30 s > uvicorn 25 s |
| Backup and restore | `deploy/backup.sh`, `deploy/restore.sh`, `deploy/drill.sh` |
| Acceptance | `deploy/acceptance.sh`, `apps/web/playwright.deploy.config.ts`, `apps/web/e2e/deploy/deployed.spec.ts` |
| CI and supply chain | `ci.yml` jobs `audit` and `images`, every action SHA-pinned, `.github/dependabot.yml`, `.trivyignore` |
| Make targets | `deploy-init`, `-build`, `-up`, `-down`, `-ps`, `-logs`, `-admin`, `-backup`, `-restore`, `-drill`, `-acceptance` |
| Docs | `docs/deployment.md`, `docs/portfolio.md`, `docs/security/image-findings.md`, `CHANGELOG.md`, ADRs 0036–0039, diagrams in `docs/architecture/overview.md`, README (deploy section, consolidated limitations), learning guide, interview prep |
| Version | 1.0.0 in `pyproject.toml`, `__init__.py`, `package.json`, the lock files. **No tag** |

## 4. Test results

| Suite | Result |
|---|---|
| `make check` (ruff, format, mypy, ESLint, tsc, web build, unit, integration) | pass: **290 unit, 143 integration** |
| Real-model tests (`make test-model`) | **15/15** |
| Browser e2e, local (scripted models, `nexus_e2e`) | **22/22** |
| Browser e2e, CI-faithful (Playwright v1.65.1 container, CI env, key-free `.env`) | **22/22** |
| Security mutation testing | **19/19 killed** |
| New: production configuration (`test_production_config.py`) | 18 cases: every rule, no value echoed, no `input_value` |
| New: single-process lock (`test_single_process.py`) | pass (second acquire refused; a restart is not blocked) |
| **Deployed-stack acceptance** (`make deploy-acceptance`, isolated `nexus-accept`) | **15/15 checks + 6/6 browser tests** (below) |
| **Backup and restore drill** (`make deploy-drill`, isolated `nexus-drill`) | **identical fingerprints** after back up → destroy → restore |
| Paid tests (`-m llm`, `eval-answers`) | not run (no paid calls) |

**Deployed-stack acceptance:**
* **Stack:** all services healthy.
* **Ports:** postgres, api and web publish none; caddy publishes only 80 and 443.
* **Reachability:** the API and PostgreSQL are unreachable from another network;
  PostgreSQL has no egress; the API reaches `api.anthropic.com:443` (TLS handshake only).
* **Offline model:** loads with networking disabled.
* **Fail-closed refusals:**
  * a second API process;
  * `WEB_CONCURRENCY=2`;
  * a placeholder database password;
  * `SESSION_COOKIE_INSECURE=true` on the web server;
  * `TRUSTED_PROXY_HOPS=3`.
* **Browser tests through Caddy:**
  1. security headers on 7 pages, a fresh nonce per response, zero CSP violations,
     `__Host-` cookie `Secure` and `HttpOnly`;
  2. upload with the real model, search with citations, chat "not configured";
  3. a second account sees nothing of the first;
  4. axe (WCAG 2.2 AA rules), no serious or critical violations;
  5. a password change ends the account's other session;
  6. forged forwarding headers do not dodge the per-IP throttle.

**Drill fingerprint** (before and after; identical):
`users 2, documents 2, chunks 4, conversations 2, documents_digest a3af3f19…,
chunks_digest 17858d45…` (texts **and** embedding vectors), revision `0007`. Backup
size: 32 KB.

## 5. Resource consumption and timings (measured)

| | api | web | postgres | caddy |
|---|---|---|---|---|
| Idle memory | 1.085 GiB (model loaded) | 78 MiB | 51 MiB | 14 MiB |
| Limit | 2.5 GiB | 512 MiB | 1 GiB | 128 MiB |
| Idle CPU | 0.16 % | 0 % | 0 % | 0 % |

Other measurements:
* **Image sizes:** `nexus-api` 2.19 GB, `nexus-web` 273 MB.
* **Startup:** cold start to all healthy in about 35 s.
* **Shutdown:** `docker compose stop api` took 2.7 s (lifespan shutdown logged).
* **Shutdown with an open stream** (real uvicorn with the production flags, scripted
  slow answer): the stream closed 0.1 s after SIGTERM, and the partial answer was stored
  as `cancelled` (25 characters).
* **Dynamic rendering cost:** time to first byte through Caddy, `/login` 15 ms median
  (21 ms max), `/register` 16 ms median (10 requests each).

## 6. Security findings

### Found and fixed during M6

| # | Finding | Fix | Test |
|---|---|---|---|
| S1 | Pydantic validation errors printed `input_value` = the raw environment (secrets) | `hide_input_in_errors=True` | `test_errors_never_echo_the_database_password` |
| S2 | `REGISTRATION_ENABLED=` (empty) failed as a bool parse error, masking the real problem | `env_ignore_empty=True` (empty = unset → "must be set explicitly") | config tests |
| S3 | Session advisory lock survived `connection.close()` (pooled) | explicit `pg_advisory_unlock` | `test_single_process.py` |
| S4 | `X-Powered-By: Next.js` leaked | `poweredByHeader: false` | deployed header test |
| S5 | Nonce CSP broke hydration under PPR | PPR off (ADR 0038) | zero-violation test on every page |
| S6 | 18 fixable HIGH image findings (PAM, zlib, zstd; undici, brace-expansion in npm) | Debian security updates; npm removed from the web runtime | Trivy gate |
| S7 | Caddy crash loop on an empty ACME email, hidden by a missing healthcheck | default in Compose, preflight check for real domains, `:2020` healthcheck | acceptance "all healthy" |
| S8 | Server Actions rejected behind Caddy (`X-Forwarded-Host` without port) | `{hostport}` | upload test through Caddy |
| S9 | Web startup check used `process.exit` in a file Next.js also bundles for the edge runtime | Node-only module imported conditionally | clean build, refusal tests |

### Scans

| Scanner | Scope | Result |
|---|---|---|
| pip-audit 2.10.1 | 139 locked production packages | **0** known vulnerabilities (torch `+cpu` not on PyPI → covered by Trivy) |
| npm audit | production and development | **0** |
| Trivy 0.69.1 | both images, HIGH/CRITICAL | **0 fixable**. Unfixed OS findings: api 96 (2 CRITICAL), web 33 (1 CRITICAL), each assessed in [image-findings.md](../security/image-findings.md); none reachable; review by 2027-02-28 |
| gitleaks 8.30.1 | full history (9 commits) and the would-be-committed working tree | **no leaks** |

## 7. Deviations from the plan

| Plan | Implemented | Reason |
|---|---|---|
| D6 CSP without nonces (fallback) | Nonce CSP, PPR off | A.1; evidence in §2 and ADR 0038 |
| `images` job with BuildKit cache | Plain `docker build` (BuildKit on runners, no cache export); classic builder locally | No `buildx` plugin on the development host; layer cache was not needed for correctness. A cache can be added later |
| Restore with `pg_restore --clean --if-exists` | Drop and recreate the database, then `pg_restore` | Leaves no objects from a newer schema; simpler |
| §4.8 "API and DB unreachable from the host (connection refused)" | Checked as "no published port" plus "unreachable from another Docker network" (the spike also checked host ports: refused) | Same property, testable in CI |
| `pip-audit --strict` | Without `--strict` | torch's CPU build cannot be looked up; Trivy covers it |
| One spec file per area | One file `e2e/deploy/deployed.spec.ts` (6 tests) and shell checks in `acceptance.sh` | Network and fail-closed checks are not browser concerns |
| Extra (not in the plan) | `deploy/preflight.sh`; `env_ignore_empty` | Found during the spike |

## 8. Remaining limitations and residual risks

* **Web and API egress:** both can reach the internet. The API needs Anthropic; web
  could be isolated with a fourth network or an egress proxy (assessed, deferred).
* `style-src-attr 'unsafe-inline'` (React style attributes); no script allowance.
* Images are reproducible in their inputs, not bit-for-bit (security updates at build
  time). Release digests must be recorded.
* The CI `images` and `audit` jobs have not run remotely yet. Their local equivalents
  passed: build, the Trivy gate on all four images, the drill and the acceptance. The
  first remote run follows the push.
* **libxml2 in PostgreSQL** stays reachable through the `xml` type for anyone who can
  run SQL, including the runtime role (§11.4). Every role can change its own password
  (denial of service until the next `make deploy-up`).
* Search latency during large ingestions (5.7 s median, 7.4 s max; §10.5).
* Graceful shutdown with a live Claude stream was verified with a scripted model only
  (no paid calls).
* Single host, single API process, no PITR, no MFA: consolidated in README "Known
  limitations (v1.0)".
* Accessibility checks that need assistive technology were not run (as in M5).

## 9. Release checklist status (plan §7)

| # | Item | Status |
|---|---|---|
| 1 | Exposed key revoked; fresh key only in `deploy/.env`; gitleaks clean | gitleaks clean (§11.5); **revocation to be confirmed by you** |
| 2 | Audited, committed, pushed, remote CI green on that commit | audit **done** (§10), F13 implemented and audited (§11); commit, push and CI **pending** |
| 3 | Acceptance on a clean clone and restore drill | passed locally after the audit fixes (fresh isolated projects, rebuilt images); repeat in CI |
| 4 | Production configuration review | enforced by fail-closed startup, including the database role; template defaults: registration closed, budgets set, tracing content off; generated, distinct credentials in `deploy/.env.db` (mode 600) |
| 5 | Docs reviewed | written; **your review pending** |
| 6 | Versions 1.0.0, CHANGELOG dated | versions done; CHANGELOG says "unreleased" until the tag date |
| 7 | Annotated tag `v1.0.0` | **not created** (A.8) |

## 10. Independent adversarial audit (2026-11-30)

Method:
* **No reliance on passing tests:** every area was attacked directly in isolated
  deployments (`nexus-accept`, `nexus-drill`).
* **Reproduce, then fix:** confirmed defects were reproduced before fixing, and each got a
  regression test or acceptance check.
* **Constraints held:** no paid calls, no key; the development database was only read
  (one `pg_dump` for the upgrade test) and is still at `0006` with 9 documents and 7
  conversations.

### 10.1 Findings

| # | Severity | Finding | Reproduction | Fix | Regression |
|---|---|---|---|---|---|
| F3 | **High** | A PostgreSQL restart silently dropped the single-process lock; the API stayed ready, and a **second API process started and ran next to it** | DB restart → advisory locks 0, readiness 200; `compose run api` → second API healthy | `ProcessLock` watchdog: re-take the lock; readiness 503 while lost; SIGTERM itself if another process holds it; tolerant release | 4 integration tests + readiness test; acceptance "database restart"; both takeover outcomes verified in the stack |
| F4 | **High** | A failed restore destroyed the live database (dropped before `pg_restore`), and services were left down | Truncated dump with a valid checksum → DB dropped, `documents` gone, api/web/caddy stopped | Restore into `<db>_restore` in one transaction; swap only on success; keep `<db>_pre_restore`; restart services on failure | Drill phase 5 (damaged backup changes nothing) |
| F11 | **High** | The internet-facing Caddy image (2.10.2) had **106 fixable HIGH/CRITICAL** findings (Caddy CVEs, Go stdlib, OpenSSL CRITICAL), and the PostgreSQL image 33; CI scanned neither | Trivy on both images | Caddy 2.11.9; `nexus-postgres` (Debian updates, non-root, no gosu); CI scans all four images; two Caddy exceptions with expiry | CI Trivy gate on four images |
| F2 | Medium | The 404 page was prerendered without the CSP nonce: 12 scripts blocked, no hydration on unknown URLs and on `notFound()` for missing or foreign documents | Browser: 12/12 scripts without nonce, CSP violations | Root layout `await connection()`: every route dynamic | Deployed test: nonce on every server-rendered script, zero violations, hydration |
| F8 | Medium | setuid-root programs (`su`, `mount`, …) in all images plus default capabilities: a code-execution foothold as non-root could escalate to container root. This undermined the earlier "util-linux not reachable" assessment | `find -perm /6000` in the images; `CapEff` | setuid/setgid stripped; `cap_drop: ALL` everywhere (Caddy: `NET_BIND_SERVICE`); PostgreSQL non-root | Acceptance: capabilities, setuid count, read-only roots |
| F1 | Medium | The guide said Docker Engine 24+; engines before 28 let LAN hosts reach unpublished container ports by routing | Docker 28 release behaviour; this host has 29.8 | 28+ required, enforced by preflight and acceptance | Acceptance "host" |
| F13 | Medium (**resolved, §11**) | The API connected as the PostgreSQL superuser; an SQL injection (none known) would have allowed `COPY … TO PROGRAM`, files, DDL and roles. The API container also received every database credential | Configuration review | Administrator, schema-owner and runtime roles; `db-init`; two env files; production role check (ADR 0040) | §11 |
| F5 | Low | Restore without a checksum only warned | Restore of an unchecksummed dump proceeded | Required (`RESTORE_ALLOW_UNVERIFIED=1` to override) | Verified in the drill project |
| F6 | Low | Restore resolved relative paths after `cd` | Script reading | Resolved first | – |
| F7 | Low | A failed backup left a `.partial` file | Backup with the DB stopped | `trap` removes it | Verified: exit 1, no partial file |
| F9 | Low | Model `.lock`/`.refs` files writable by the API user (outside Compose) | `find -writable` | Removed and read-only | Image check |
| F10 | Low | `pip` (API) and `yarn` (web) left in the runtime images | Image listing | Removed | Image check |
| F12 | Low | Base images in `ARG` were invisible to Dependabot; Node 24.22.2 was behind 24.22.3 | Dependabot semantics; Docker Hub tags | Literal `FROM` lines; `docker-compose` ecosystem; Node 24.22.3 (also `.nvmrc`) | – |
| T1 | Test gap | Exposure checks had no positive control and tested only the first address of api and postgres (web not at all) | A broken probe would pass | Positive controls; every address of every internal service | Acceptance |
| T2 | Test gap | No end-to-end check of streaming through Caddy and Next.js, of answer rendering under the CSP, or of interruption and money in the deployment | – | Scripted-model phase (`deploy/testing/`) | Acceptance |
| I1 | Info | With a non-default `HTTPS_PORT` the HTTP redirect drops the port (production uses 443) | `http://localhost:28080` → `https://localhost/login` | Documented | – |
| I2 | Info | A missing conversation renders the not-found UI with status 200 (Next.js streaming); nothing leaks | Browser | – | – |
| I3 | Info | `no-new-privileges` makes every `exec` fail with Docker 29 + AppArmor on kernel 5.4, so it is not set; setuid removal and `cap_drop` give the protection instead | `docker run --security-opt no-new-privileges alpine true` → `operation not permitted` | Documented | – |

**Verified correct, no change needed:**
* **Edge:** HTTP→HTTPS 308; a foreign `Host` is answered empty by Caddy, never proxied; a
  foreign SNI fails the handshake.
* **Cookies:** `__Host-`, `Secure`, `HttpOnly`, `SameSite`; `no-store` on every page,
  including 404s.
* **Forged forwarding headers:** cannot dodge throttling.
* **Every internal address unreachable** from another network, with a positive
  control.
* **Migrations:** a failing migration stops `deploy-up`, the API stays down, the
  transaction rolls back completely (version and tables unchanged), and the deployment
  recovers.
* **Upgrade from 0006**, on a copy of the real development database: all rows and vector
  digests identical, bootstrap ownership, search works.
* **Streaming** through the full chain (more than 10 visible increments over more than
  500 ms); RAG and agent rendering (Markdown table, citations) with zero CSP violations;
  model `<script>` inert.
* **Interruption and money:** a graceful stop mid-answer → `cancelled` with the partial
  text; SIGKILL → `interrupted` at the next start; both keep their spend reservation. A
  stop during ingestion → `failed / interrupted`, no partial chunks, re-upload re-indexes.

### 10.2 Test results after the audit (each suite counted once)

| Suite | Result |
|---|---|
| Backend unit | **290** passed |
| Backend integration (real PostgreSQL) | **147** passed (143 + 4 new lock tests) |
| Real embedding model | **15** passed |
| Browser e2e, scripted backend, local | **22** passed (the same suite in the CI-faithful Playwright container with `.env.example` also passed 22/22: one suite, not counted twice) |
| Deployed-stack browser tests through Caddy | **8** passed (7 including the new F2 test, plus 1 streaming test) |
| Deployed-stack infrastructure checks (`acceptance.sh`) | **39** passed |
| Backup and restore drill | 2/2 phases (identical fingerprints; damaged backup changes nothing) |
| Security mutation testing | **19/19 killed** |
| Lint, format, mypy (144 files), ESLint, tsc, production build | clean |
| Paid tests | not run, $0.00 |

**Distinct test cases:** 482 automated tests (290 + 147 + 15 + 22 + 8), plus 39
deployment checks, 2 drill phases and 19 mutants. The CI environment-parsing
regression is covered by
`test_trusted_proxies_parse_as_a_plain_comma_separated_list`,
`test_the_env_template_loads` and the CI-faithful container run.

### 10.3 Image scans and accepted exceptions

| Image | Fixable HIGH/CRITICAL | Unfixed HIGH/CRITICAL |
|---|---|---|
| nexus-api | 0 | 96 (2 CRITICAL) |
| nexus-web | 0 | 33 (1 CRITICAL) |
| nexus-postgres | 0 | 112 (3 CRITICAL) |
| caddy 2.11.9 | 1 (accepted, expires 2027-02-28) | 1 (accepted, expires 2027-02-28) |

Other scans:
* **Application packages:** 0 at any severity.
* **pip-audit:** 0, coverage checked against the installed packages.
* **torch `+cpu`:** matched by Trivy (decoy test).
* **npm audit:** 0.
* **gitleaks:** no leaks (9 commits of history and the full working tree).

Every unfixed group is assessed with mapped-library evidence in
[image-findings.md](../security/image-findings.md). Two remaining uncertainties:
* **libxml2** in PostgreSQL is reachable for anyone who can run SQL (reassessed in §11.4);
* Trivy does not cover the CPython and Node.js binaries (both on their newest patch
  release).

### 10.4 Deployment verification (`make deploy-acceptance`, `make deploy-drill`)

Run on images rebuilt after all fixes, Docker Engine 29.8:
* **Host:** Engine 28+.
* **Stack:** all services healthy.
* **Exposure:**
  * only Caddy publishes 80 and 443;
  * a positive control on the probe's network passes;
  * all 5 internal addresses (api × 2, web × 2, postgres) are unreachable from another
    network;
  * a positive control for PostgreSQL's probe passes, and PostgreSQL has no egress;
  * the API completes a TLS handshake with `api.anthropic.com` (no request sent).
* **Edge:** HTTP→HTTPS 308; a foreign Host is not proxied.
* **Hardening:** capabilities 0 for api, web and postgres (Caddy `0x400`); read-only
  roots; 0 setuid/setgid programs in all three of our images.
* **Offline model load.**
* **Fail closed:** five refusals.
* **Database restart:** lock re-taken and logged, readiness recovers, a second process
  is still refused.
* **Browser suite:** 7 tests.
* **Scripted models:**
  * streaming and rendering pass;
  * a stop mid-answer is stored as `cancelled` with the partial text;
  * a SIGKILL mid-answer becomes `interrupted` after restart;
  * both keep their spend reservation.

**Drill:** identical fingerprints after back up → destroy → restore; a truncated backup
with a valid checksum fails and leaves data and services unchanged.

**Upgrade and migration failure (manual, isolated):** see §10.1.

### 10.5 Resource consumption under a bounded concurrent workload

* **Load:** 150-page ingestion with the real model, 3 search loops and 3 streamed
  answers.
* **Peaks:** api 2.0 GiB of 2.5 GiB and 207 % CPU (the 2-CPU limit); web 134 MiB;
  postgres 52 MiB; caddy 15 MiB. Every request succeeded.
* **Ingestion:** 300 chunks in 115 s.
* **Search during the embedding run:** 75 requests, p50 5.7 s, p95 6.8 s, max 7.4 s,
  against a 10 s web-to-API timeout. Documented as a limitation.
* **Idle:** api 1.09 GiB, web 78 MiB, postgres 51 MiB, caddy 14 MiB.
* **Shutdown:** about 3–4 s with an open stream, about 8 s during ingestion.

### 10.6 Release blockers

Superseded by §11.6 (F13 was implemented before release by decision).

## 11. Least-privilege database roles (F13, ADR 0040)

### 11.1 Implementation

| Part | Where |
|---|---|
| Roles, provisioning, runtime check | `apps/api/src/nexus_api/db/roles.py` (`provision`, `runtime_role_problems`, `python -m nexus_api.db.roles`) |
| One-shot `db-init` (administrator) → `migrate` (as `nexus_owner`) → `api` (as `nexus_app`) | `deploy/compose.yaml` |
| Production startup refuses a privileged role (`UnsafeDatabaseRoleError`) | `main.py` lifespan, before the single-process lock |
| `alembic_version` revoked from the runtime role after migrating | `migrations/env.py` |
| Settings in `deploy/.env` (env file of `migrate` and `api`, no database credential); credentials in `deploy/.env.db` (mode 600, interpolation only) | `init-env.sh`, `.env.production.example`, `.env.db.example`, `preflight.sh`, Makefile and scripts |
| Restore without owners or privileges, then `db-init` | `restore.sh` |

**Runtime role `nexus_app`:**
* `CONNECT` on the application database;
* `USAGE` on schema `public`;
* `SELECT, INSERT, UPDATE, DELETE` on application tables;
* `USAGE, SELECT` on sequences.

Default privileges extend all of this to tables that later migrations create. The role
has no other privilege, no attributes and no memberships.

**Owner role `nexus_owner`:** owns every application object and has `CREATE` on
`public`, but no attributes and no memberships.

**Administrator:** only in the `postgres` container (backups, restores) and in `db-init`.

### 11.2 Focused adversarial audit of the new boundary

| # | Severity | Finding | Fix | Regression |
|---|---|---|---|---|
| R1 | Low | The runtime role could connect to the `postgres` maintenance database (and create temporary tables there) and to `template1`: PostgreSQL's PUBLIC defaults | `db-init` revokes PUBLIC access to both | Deployed probe: both connections refused |
| R2 | Low | The runtime role could create large objects (`lo_create`), unbounded storage the application never uses | `EXECUTE` on `lo_create`, `lo_creat`, `lo_from_bytea` revoked from PUBLIC in the application database | Integration matrix and deployed probe |
| R3 | Info (accepted) | Every PostgreSQL role can change its own password, so an attacker with SQL could lock the API out | Not preventable in PostgreSQL; `db-init` resets the password on the next `make deploy-up` | Documented (ADR 0040) |
| T3 | Test defect | The acceptance's `… \| grep -q` under `pipefail` failed falsely once logs outgrew the pipe buffer (SIGPIPE) | `grep -c` | Acceptance |
| U1 | Low | `provision` validated passwords only when reaching each role, after the first statement | Everything validated before any statement | Unit test |

**Verified, no change needed:**
* no `SECURITY DEFINER` functions in `public`;
* `pg_authid` (password hashes) is refused;
* other sessions' query text is not visible;
* advisory locks work without privileges;
* `pg_isready` and backups are unaffected (backups run as the administrator).

### 11.3 Database lifecycle under role separation (isolated deployments; development database untouched)

| Case | Result |
|---|---|
| Fresh install | `db-init` creates pgvector and the roles; migrations 0001–0007 run as the **non-superuser** owner (`CREATE EXTENSION IF NOT EXISTS` is a no-op); every table belongs to `nexus_owner` |
| Upgrade from the previous schema (0006) | A copy of the 0006 database (9 documents, 446 chunks, 7 conversations, 26 messages, 23 spend rows) restored, re-provisioned and migrated by the owner. Every row and vector digest is identical; the new tables (`users`, `user_sessions`) are granted to `nexus_app` through default privileges; search works as `nexus_app` |
| Migration failure | `make deploy-up` exits 1 (`migrate` failed); the API is not started; the owner's transaction rolled back completely (revision 0006, 10 tables before and after); recovery healthy |
| Backup and scratch restore | Drill: identical fingerprints; after the restore every table belongs to `nexus_owner`, `nexus_app` has its grants (and not `alembic_version`), and the API role writes again; a damaged backup changes nothing |
| After a later migration | A table created by the owner is readable and writable, not alterable, by the API role (integration test and deployed check) |

### 11.4 libxml2 reassessment

Tested as `nexus_app`: `'<a>1</a>'::xml`, `xmlparse(...)` and `xpath(...)` all reach
libxml2. The `xml` type's input function is not subject to `EXECUTE` privileges, so no
grant closes the path, and memory corruption inside a backend controls the whole
database whatever the SQL role.

What role separation changes is the attacker's cost:
* **Before:** an SQL injection alone gave code execution (`COPY … TO PROGRAM`).
* **Now:** it needs an SQL injection (none known) **and** a working libxml2 exploit.

The result is contained by the non-root, capability-free database container without
egress. **Accepted residual risk**, documented in `docs/security/image-findings.md`.

**The two Caddy exceptions, re-reviewed:**
* Caddy 2.11.9 is still the newest release.
* The Caddyfile uses no `templates`, `markdown`, `acme_server` or `pki`.
* Both entries keep the 2027-02-28 expiry, and expiry is enforced: the same entries
  with a past date make the CI gate fail (verified).

### 11.5 Final verification (each suite counted once)

Final code, final images, 2026-11-30:

| Suite | Result |
|---|---|
| Backend unit | **301** passed (290 + 11 provisioning guards) |
| Backend integration (real PostgreSQL) | **185** passed (147 + 38 role tests: provisioning, every application flow as `nexus_app`, a 24-operation negative matrix, assuming roles, owner limits, later-migration grants, fail closed) |
| Real embedding model | **15** passed |
| Browser e2e, scripted backend | **22** passed (the same suite also passed 22/22 in the CI-faithful Playwright container with `.env.example`; counted once) |
| Deployed-stack browser tests through Caddy | **8** passed |
| Deployed-stack infrastructure checks (`acceptance.sh`) | **60** passed (39 before F13 + 21 database-role checks) |
| Backup and restore drill | passed: identical fingerprints; ownership and grants re-established; damaged backup changes nothing |
| Security mutation testing | **19/19 killed** (run on the final source) |
| Lint, format, mypy (147 files), ESLint, tsc, production build | clean |
| Trivy CI gate, all four images | pass (0 fixable HIGH/CRITICAL; 2 Caddy exceptions with enforced expiry) |
| pip-audit / npm audit / gitleaks (history and working tree) | 0 / 0 / no leaks |
| Paid calls | none, $0.00 |

**Distinct automated tests:** 531 (301 + 185 + 15 + 22 + 8), plus 60 deployment checks,
the drill and 19 mutants.

**Changes since `c2180ef`:** 74 files (44 new), +5380 / −132 lines.

**Isolation:**
* the development database is untouched (`0006`, 9 documents, 7 conversations);
* the test roles were dropped from the shared cluster, and its maintenance databases
  are unchanged;
* all `nexus-accept` and `nexus-drill` deployments, their env files and their backups
  were removed.

### 11.6 Release blockers

**No technical release blocker.** F13 is implemented, and the residual database risks
are documented (§11.4, R3).

Before the tag:
1. **Confirm** that the exposed Anthropic key is revoked (checklist item 1).
2. **Approve** the commit; you push.
3. **Remote CI** must be green on that exact commit: `backend`, `frontend`, `e2e`,
   `audit` and `images`. The four-image Trivy gate, the drill and the extended
   acceptance have only run locally so far (§A.8).
