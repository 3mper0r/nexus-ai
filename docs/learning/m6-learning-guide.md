# M6 Learning Guide: production deployment for a TypeScript engineer

Concise by design. Each topic says what was built, why, how it works, the closest
TypeScript/Node equivalent, and the production mistakes it avoids, with pointers to code.

---

## 1. One public container: the reverse proxy as the only door

**Code:** `deploy/compose.yaml`, `deploy/Caddyfile`

Only Caddy publishes ports. Web, API and PostgreSQL are reachable only on Docker
networks:
* `edge`: caddy and web;
* `app`: web and api (outbound internet allowed for Anthropic);
* `db`: api and postgres, `internal: true`, so it has no route out at all.

The web layer's Origin check and CSRF forwarding (M5) only form a boundary if nobody can
reach the API directly. Not publishing the port achieves that, and network
segmentation limits what a compromised container can reach.

**Mistake avoided:** `ports: ["5432:5432"]` "for debugging". Docker publishes past host
firewalls (it writes its own iptables rules), so the database ends up on the internet.

## 2. Automatic HTTPS and `__Host-` cookies

Caddy gets a Let's Encrypt certificate for a real domain (HTTP-01 on port 80) and uses its
own local CA for `localhost`. `__Host-` cookies are only accepted over HTTPS, with
`Secure`, `Path=/` and no `Domain`; the M5 cookies therefore required M6.

HSTS is sent only for real domains (`HSTS_MAX_AGE`): HSTS on `localhost` would pin every
local development server to HTTPS in that browser.

## 3. Client IPs behind proxies: who may say "the client is X"?

**Code:** `Caddyfile` (`header_up`), `apps/web/src/lib/session.server.ts`, `auth/session.py`
(`_is_trusted`, `client_ip`)

Per-IP login throttling needs the real client address, and every hop can lie about it:
* **Caddy** *overwrites* `X-Forwarded-For` with the TCP peer it actually sees and deletes
  `X-Real-IP`, `Forwarded` and `X-Nexus-Client-IP`. A browser's forged header never
  passes the edge.
* **Web** trusts exactly one hop (`TRUSTED_PROXY_HOPS=1`).
* **API** trusts only the web container's fixed address (`172.30.10.10/32`). The subnet
  is pinned in Compose so the address is stable.

The deployed test sends five sign-ins, each claiming a different IP in every header. The
fourth is throttled, which proves all five counted as one client.

```ts
// Express equivalent: never `app.set("trust proxy", true)`, which trusts any hop.
app.set("trust proxy", "172.30.10.10/32");
```

## 4. Content Security Policy with nonces

**Code:** `apps/web/src/proxy.ts`, `next.config.ts`, ADR 0038

A nonce is a random value per response. The CSP allows scripts carrying it
(`'nonce-…'`), plus scripts those scripts load (`'strict-dynamic'`). An injected
`<script>` has no nonce and does not run.

Next.js reads the nonce from the request's CSP header and stamps it on its own scripts.
That only works when the page is rendered per request. A prerendered shell (Partial
Prerendering) was built before the nonce existed, and the spike measured it: 11
violations and no hydration. Hashes failed too, because the inline RSC payloads differ
per request.

So we chose security over the prerendered shell, as the amended plan requires.

**Mistake avoided:** `script-src 'unsafe-inline'`. With it, the CSP blocks almost nothing
that an XSS needs.

## 5. Fail closed: configuration as an attack surface

**Code:** `core/config.py` (`production_problems`), `apps/web/src/instrumentation-node.ts`

Production refuses to start, rather than warn, when:
* the database password is a placeholder;
* a CORS origin is HTTP;
* a trusted proxy is public or a /8;
* registration is not explicitly decided;
* content tracing is on;
* there is more than one worker.

The error names the variables, never their values: `hide_input_in_errors=True`, because
Pydantic otherwise prints the input dict, which contains every secret.

```ts
// Node equivalent: validate env with zod at boot and exit(1); log keys, not values.
const parsed = Env.safeParse(process.env);
if (!parsed.success) { console.error(Object.keys(parsed.error.flatten().fieldErrors)); process.exit(1); }
```

## 6. "Exactly one process" as an enforced invariant

**Code:** `core/single_process.py`, `main.py` (lifespan), `tests/integration/test_single_process.py`

The API keeps per-process state: generation slots, throttling, the ingestion queue and
crash recovery. Two processes would double every limit and could mark each other's work
as interrupted. Enforcement has three layers:
* `--workers 1` in the image;
* `WEB_CONCURRENCY > 1` refused by the settings;
* a **PostgreSQL session advisory lock** (`pg_try_advisory_lock`) held for the process
  lifetime. A second process exits with status 3.

**Bug found by the test:** closing a pooled connection returns it to the pool, and a
session-level lock survives that. The lock is now released explicitly with
`pg_advisory_unlock` at shutdown. On a crash the TCP connection dies and PostgreSQL drops
the lock anyway.

## 7. Migrations as a one-shot service

`migrate` runs `alembic upgrade head` and exits; the API has
`depends_on: migrate: service_completed_successfully`. Migrating in the app's startup
races when two instances start, and a failed migration looks like a crashing API.

## 8. Images: pinned, small surface, non-root, offline

**Code:** `deploy/api.Dockerfile`, `deploy/web.Dockerfile`, `deploy/model.sha256`

* **Pinning:** base images by digest, dependencies from lock files (`uv sync --locked`,
  `npm ci`), and the model revision checked against SHA-256 at build time.
* **Multi-stage builds:** the runtime stage has no compilers, tests or dev dependencies.
  npm itself was removed from the web runtime: it carried the only fixable findings and
  nothing runs it.
* **Least privilege:** non-root users and read-only root filesystems, with tmpfs for
  scratch space.
* **Offline model:** baked in and loaded with `HF_HUB_OFFLINE=1`; the acceptance runs it
  with `--network none`.

## 9. Graceful shutdown

SIGTERM → uvicorn stops accepting → open SSE streams are closed → the chat service stores
the partial answer as `cancelled` → the lifespan stops ingestion, flushes tracing and
releases the lock.

Compose's `stop_grace_period: 30s` exceeds uvicorn's 25 s timeout, so cleanup finishes
before SIGKILL. Measured: about 3 s; in the probe, a stream was closed 0.1 s after SIGTERM
with its outcome recorded.

## 10. Backups you have actually restored

**Code:** `deploy/backup.sh`, `restore.sh`, `drill.sh`

* **Backup:** `pg_dump -Fc` inside the container, plus a checksum file and retention.
* **Restore:** verify the checksum, require the project name typed as confirmation, stop
  the writers, recreate the database, `pg_restore`, then migrate (a backup may be older
  than the code).
* **Drill:** runs everything in a separate Compose project. It fingerprints the data
  (counts plus digests of documents and chunk texts *and vectors*), backs up, destroys
  the volumes, restores and compares. A backup is only a backup once you have restored
  it.

## 11. Supply-chain scanning that people actually act on

**Code:** `.github/workflows/ci.yml` (`audit`, `images`), `docs/security/image-findings.md`

* `pip-audit` on the exported lock and `npm audit`.
* **gitleaks** over the full history, with redacted output.
* **Trivy** on the built images, failing only on HIGH or CRITICAL findings *with a fix*.

Unfixed OS findings are assessed for applicability: the zlib CVE is in minizip, which
Debian does not ship, and no SQLite database is ever opened. Each assessment has a review
date. Failing on everything trains people to ignore the scanner; ignoring everything
hides the problems.

Actions are pinned by commit SHA (tags can be moved), with Dependabot proposing updates.

## 12. What the independent audit found (and why the tests had missed it)

| Finding | Why the passing tests missed it | Lesson |
|---|---|---|
| A **404 page** without the CSP nonce (F2) | The suite visited only existing pages | Test the error paths of a security control, not just the happy path. `next build` marks static routes `○`; with a nonce CSP there must be none |
| **Lock lost on a database restart** (F3) | Tests started and stopped processes but never restarted the dependency | An invariant that lives in a remote session needs supervision. Ask what happens to it when the *other* side restarts |
| **Restore dropped the live database first** (F4) | The drill used only good backups | Test the failure path of destructive operations: restore into scratch, swap on success, keep the old copy |
| **Caddy never scanned** (F11), 106 fixable findings | CI scanned only the images we build | Scan what you *run*, including third-party images, the public-facing one above all |
| **setuid binaries plus default capabilities** (F8) | Non-root felt sufficient | Non-root is one layer; also drop capabilities and remove setuid programs |
| **Exposure checks without positive controls** | A broken probe reports "unreachable" | Every negative check needs a positive control that proves the probe can succeed |

## 13. Least-privilege database roles (ADR 0040)

**Code:** `apps/api/src/nexus_api/db/roles.py`, the `db-init` service, `migrations/env.py`

The image's `POSTGRES_USER` is a **superuser**. An app connected as it turns any SQL
injection into a shell (`COPY … TO PROGRAM`). So there are three roles:
* the **administrator** runs `db-init`;
* the **owner** runs migrations;
* the **runtime** role can only read and write rows.

The details that are easy to miss:
* **Default privileges:** `ALTER DEFAULT PRIVILEGES FOR ROLE nexus_owner … GRANT … TO
  nexus_app` makes tables from *future* migrations usable without editing each one.
* **Restore without owners:** `pg_restore --no-owner --no-privileges` gives everything
  to the restoring superuser; provisioning must hand it back to the owner.
* **Hidden PUBLIC rights:** PostgreSQL grants `PUBLIC` `CONNECT` and `TEMP` on
  `postgres`, and large-object creation everywhere. Least privilege means revoking
  defaults, not just granting little.
* **Credentials by file:** an `env_file` hands a container *every* variable in it. The
  database passwords therefore live in a second file that Compose only interpolates,
  and the acceptance checks each container's environment by value.
* **What it does not fix:** parsers reachable from plain SQL (libxml2 via `::xml`) run
  inside the server process. Least privilege removes the easy escalation, not memory
  corruption.

```ts
// Same idea with Prisma: migrate with a DDL-capable URL, run the app with a DML-only one.
// DATABASE_URL=postgres://app:...   MIGRATION_DATABASE_URL=postgres://owner:...
```
