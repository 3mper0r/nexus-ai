# Deploying NEXUS AI (v1.0)

One host, Docker Compose, HTTPS through Caddy. This guide covers installation,
configuration, the security model, operations (backup, restore, upgrade, rollback) and
troubleshooting. Design decisions: ADRs [0036](decisions/0036-deployment-topology-tls-and-operations.md)–[0039](decisions/0039-supply-chain-scanning-and-release.md).

## Topology

```mermaid
flowchart LR
  user([Browser]) -- "HTTPS :443<br/>(HTTP :80 → 308)" --> caddy
  subgraph host [Docker host]
    subgraph edge [network: edge]
      caddy[caddy<br/>TLS, headers,<br/>forwarding headers overwritten]
      web
    end
    subgraph app ["network: app (172.30.10.0/24)"]
      web[web · Next.js standalone<br/>fixed IP 172.30.10.10]
      api[api · FastAPI, 1 process<br/>embedding model baked in<br/>DB role: nexus_app, rows only]
    end
    subgraph db ["network: db (internal, no egress)"]
      postgres[(postgres<br/>pgvector)]
      dbinit[db-init<br/>one-shot, administrator]
      migrate[migrate<br/>one-shot, nexus_owner]
    end
  end
  caddy --> web
  web -- "HTTP, Bearer + CSRF<br/>X-Forwarded-For (1 hop)" --> api
  api --> postgres
  dbinit --> postgres
  migrate --> postgres
  api -. "TLS egress (optional key)" .-> anthropic[(api.anthropic.com)]
```

| Service | Image | Networks | Published | Limits | Notes |
|---|---|---|---|---|---|
| `caddy` | `nexus-caddy` (Caddy 2.11.9 Alpine, digest-pinned, Alpine updates) | edge | 80, 443 | 0.5 CPU, 128 MiB | Only public container. Let's Encrypt for a real domain, local CA for `localhost` |
| `web` | `nexus-web` (Node 24, standalone) | edge, app | none | 1 CPU, 512 MiB | Fixed address on `app`: the API trusts exactly this IP |
| `api` | `nexus-api` (Python 3.12, CPU torch, model) | app, db | none | 2 CPU, 2.5 GiB | Exactly one process; connects as `nexus_app` (rows only); read-only root |
| `db-init` | `nexus-api` | db | none | – | One-shot, as the database administrator: roles, pgvector, ownership, grants (ADR 0040) |
| `migrate` | `nexus-api` | db | none | – | One-shot `alembic upgrade head` as `nexus_owner`, after `db-init`; the API waits for it |
| `postgres` | `nexus-postgres` (pgvector 0.8.7 / PostgreSQL 17, digest-pinned, Debian updates) | db | none | 1 CPU, 1 GiB | Runs as `postgres` from the start. `db` is `internal`: no route to the internet |

Hardening (verified by `make deploy-acceptance`):
* **Users:** the API runs as uid 10001, the web server as `node`, PostgreSQL as
  `postgres`. None of them holds a Linux capability (`cap_drop: ALL`); Caddy keeps only
  `NET_BIND_SERVICE` for ports 80 and 443.
* **No setuid programs:** our four images contain no setuid or setgid programs, so a
  compromised process cannot raise its privileges (M6 audit F8). `no-new-privileges` is
  not set: with AppArmor on older kernels (seen on 5.4 with Docker 29) it makes every
  `exec` fail.
* **Filesystems:** API, web, migrate and Caddy run with a read-only root filesystem
  and tmpfs for scratch space.

## Requirements

* Linux host with **Docker Engine 28 or newer** and the Compose plugin, 2 CPUs and 4 GB
  RAM minimum (the API holds the embedding model, about 1.1 GB resident, 2 GB peak).
  Engine 28 is what stops other machines on the network from reaching unpublished
  container ports by routing through the host. On older engines the API and database
  would be reachable that way, so `make deploy-up` refuses them (audit F1).
* About 3 GB of disk for images, plus the database.
* For a public domain: a DNS record pointing to the host, and ports 80 and 443 reachable
  from the internet (Let's Encrypt HTTP-01 challenge).
* Optional: an Anthropic API key for chat, agent and extraction. Without it, upload,
  ingestion and search work and the chat pages say they are not configured.

## Install

```bash
git clone <repository> nexus-ai && cd nexus-ai
make deploy-init                                   # deploy/.env (settings) + deploy/.env.db (generated DB credentials)
# For a real domain instead of the localhost demo:
#   NEXUS_DOMAIN=nexus.example.org make deploy-init   (sets HSTS), then set ACME_EMAIL
$EDITOR deploy/.env                                # review; optional ANTHROPIC_API_KEY
make deploy-build                                  # ~10 min the first time (torch, model)
make deploy-up                                     # migrate, start, wait until healthy
make deploy-admin ARGS="create-user --email you@example.org"   # asks for a password
```

Open `https://<NEXUS_DOMAIN>/`. For `localhost` the certificate comes from Caddy's local
CA, so the browser warns once (or trust Caddy's root: `docker compose -p nexus-prod cp
caddy:/data/caddy/pki/authorities/local/root.crt .`).

Registration is closed by default (`REGISTRATION_ENABLED=false`); create accounts with
`make deploy-admin` (`create-user`, `set-password`, `list-users`). Set it
to `true` only if anyone who can reach the site may create an account.

## Configuration (`deploy/.env` and `deploy/.env.db`)

Both files are git-ignored and created by `make deploy-init` with mode 600.
* **`deploy/.env`: settings.** It is the env file of the `migrate` and `api` containers,
  so it must contain **no database credential**; `make deploy-up` refuses one. Compose
  adds the fixed values: `APP_ENV=production`, `LOG_FORMAT=json`, the trusted proxy,
  `CORS_ORIGINS`, `WEB_CONCURRENCY=1`, and the database role of each container.
* **`deploy/.env.db`: database credentials, all generated.** Compose reads it for
  interpolation only (`--env-file .env --env-file .env.db`); no container receives it
  whole. Each container gets exactly one credential (ADR 0040):

| Variable (`.env.db`) | Used by | Role |
|---|---|---|
| `POSTGRES_USER` (`nexus`), `POSTGRES_PASSWORD`, `POSTGRES_DB` (`nexus`) | `postgres`, `db-init`, backups and restores | administrator (superuser) |
| `NEXUS_OWNER_PASSWORD` | `migrate` | `nexus_owner`: owns the schema, runs migrations |
| `NEXUS_APP_PASSWORD` | `api` | `nexus_app`: rows only (`SELECT/INSERT/UPDATE/DELETE`) |

`make deploy-up` refuses missing, template or repeated passwords, an application role
as the administrator, and a credentials file that is not mode 600.

Settings in `deploy/.env`:

| Variable | Default | Meaning |
|---|---|---|
| `NEXUS_DOMAIN` | `localhost` | Public host name; drives the certificate and `CORS_ORIGINS` |
| `ACME_EMAIL` | empty | Let's Encrypt contact; required for a real domain (`make deploy-up` checks) |
| `HSTS_MAX_AGE` | `0` | Seconds; `deploy-init` sets one year for a real domain |
| `HTTP_PORT` / `HTTPS_PORT` | 80 / 443 | Published ports |
| `REGISTRATION_ENABLED` | `false` | Must be explicit in production |
| `BOOTSTRAP_OWNER_EMAIL` | `owner@localhost` | Owner of data migrated from before M5 |
| `ANTHROPIC_API_KEY` | empty | Optional; use a fresh key, never commit it |
| `LLM_DAILY_BUDGET_USD` / `USER_DAILY_BUDGET_USD` | 1.00 / 0.50 | Global and per-user daily caps (must be > 0) |

Every other setting of the API (`.env.example` at the repository root) can be added too,
except the database ones (`POSTGRES_*`), which Compose sets per container.

### Fail-closed startup

The API refuses to start in production, and names the variable (never its value), when:

* `POSTGRES_PASSWORD` is shorter than 16 characters, a known weak value or contains a
  placeholder marker (`change-me`, `example`, `password`, …);
* `ANTHROPIC_API_KEY` is set to a placeholder;
* `CORS_ORIGINS` contains anything but `https://` origins;
* `TRUSTED_PROXY_IPS` is empty, public, or wider than a /24 (IPv4) or /64 (IPv6);
* `REGISTRATION_ENABLED` is not set explicitly;
* `TRACE_CONTENT` is true, a budget is not positive, `LOG_FORMAT` is not `json`;
* `WEB_CONCURRENCY` is greater than 1;
* another API process already holds the database's single-process lock (exit status 3);
* its database role is more privileged than `nexus_app` may be: superuser, role or
  database creation, replication, RLS bypass, membership in another role, owning an
  application object, or `CREATE`/`TEMP` rights (`unsafe database role`, ADR 0040).

The web server refuses `SESSION_COOKIE_INSECURE=true`, `TRUSTED_PROXY_HOPS` other than
0 or 1, and a missing or malformed `API_BASE_URL`.

## Security model

* **TLS** terminates at Caddy. HTTP redirects to HTTPS (308). Session and CSRF cookies are
  `__Host-` cookies with `Secure`, `HttpOnly` (session) and `SameSite=Lax`.
* **Only Caddy publishes ports.** The API and PostgreSQL have no published port and are not
  reachable from other Docker networks; the `db` network is `internal` (no egress, no
  DNS). The API reaches the internet through the `app` network (Anthropic API, TLS).
* **Client IP chain** (login throttling): Caddy *overwrites* `X-Forwarded-For` with the
  TCP peer and deletes `X-Real-IP`, `Forwarded` and `X-Nexus-Client-IP`; the web server
  trusts one hop (`TRUSTED_PROXY_HOPS=1`) and forwards the client IP; the API trusts only
  the web container's fixed address (`TRUSTED_PROXY_IPS=172.30.10.10/32`). Forged
  headers from a browser are discarded at the edge (tested: every attempt with a
  different forged IP is still throttled as one client).
* **Headers** (Caddy and Next.js): a per-request **nonce CSP** with `'strict-dynamic'`
  (no `'unsafe-inline'` for scripts), `frame-ancestors 'none'`, `object-src 'none'`,
  `base-uri 'none'`, `form-action 'self'`; `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, `Permissions-Policy`,
  `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy: same-origin`, HSTS for
  real domains. `Server` and `X-Powered-By` are removed. Trade-off in ADR 0038.
* **CSRF:** the web server checks `Origin` on every mutation and forwards the session's
  CSRF token; the API checks it again (ADR 0031).
* **Database roles** (ADR 0040):
  * the API connects as `nexus_app`, which can read and write rows and nothing else;
  * it is refused DDL, `TRUNCATE`, temporary tables, roles, databases, extensions,
    large objects, server files and programs, other databases, `alembic_version`,
    and assuming another role (28 operations checked by `make deploy-acceptance`);
  * migrations run as `nexus_owner`;
  * the superuser exists only in the database container and the one-shot `db-init`.
* **Secrets:** database credentials live only in `deploy/.env.db`, the optional API key
  in `deploy/.env`. Each container receives only the credential it needs, verified by
  value in the acceptance. Images contain no secrets, no dev dependencies and no tests
  (checked by Trivy and the `.dockerignore`).

## Operations

| Task | Command |
|---|---|
| Status and health | `make deploy-ps` |
| Logs (JSON) | `make deploy-logs` |
| Stop / start (data kept) | `make deploy-down` / `make deploy-up` |
| Accounts | `make deploy-admin ARGS="list-users"` |
| Backup | `make deploy-backup` |
| Restore | `make deploy-restore FILE=deploy/backups/<file>.dump` |
| Restore drill (isolated) | `make deploy-drill` |
| Acceptance (isolated) | `make deploy-acceptance` |

### Health and shutdown

* `GET /api/v1/health/live`: the process is up. `GET /api/v1/health/ready`: database
  reachable, model loaded, and the single-process lock held; Compose starts `web` only when `api` is
  ready, and `caddy` only when `web` answers.
* `docker compose stop` sends SIGTERM and waits 30 s. The API stops accepting requests,
  closes running answer streams (the partial answer is stored as `cancelled`), stops
  ingestion between pages, flushes tracing (bounded), releases its single-process lock
  and exits. Measured: about 3 to 4 s with a stream open; up to about 8 s during
  ingestion, because the current batch finishes. The document is then `failed` with
  reason `interrupted` and no partial chunks; uploading it again re-indexes it.
* **A crash** (SIGKILL) leaves no lock behind, because the lock dies with its
  connection. The next start marks orphaned answers and runs as `interrupted`.
* **Spend after interruptions:** cancelled and interrupted answers keep their budget
  reservation as their recorded cost, so spend is never under-counted. All of this is
  verified by `make deploy-acceptance`.
* **A database restart** ends the session that holds the single-process lock. The API
  notices within 5 s, reports not ready and takes the lock again. If another API process
  took the lock in that window, this one shuts itself down, so exactly one keeps
  running (M6 audit F3: before the fix the API kept serving without the lock, and a
  second process could start next to it).

### Backup

Everything a user stored lives in PostgreSQL: accounts, documents (metadata and page
text), chunks with embeddings, conversations, agent runs and the usage ledger. There is no
separate file store; the original PDF bytes are not kept.

```bash
make deploy-backup                     # deploy/backups/nexus-nexus-prod-<UTC>.dump + .sha256
```

`pg_dump` runs inside the database container (custom format, compressed); the directory
is mode 700 and the newest `BACKUP_KEEP` (default 14) backups are kept. Copy backups off
the host. Nightly with cron:

```cron
15 3 * * * cd /srv/nexus-ai && deploy/backup.sh >> /var/log/nexus-backup.log 2>&1
```

### Restore

```bash
make deploy-restore FILE=deploy/backups/nexus-nexus-prod-20261130T031500Z.dump
```

The script:
1. **Checks before anything changes:**
   * the checksum file must exist and match (`RESTORE_ALLOW_UNVERIFIED=1` overrides a
     missing one);
   * the file must be a `pg_dump` archive;
   * the target deployment's database must be running.
2. **Asks you to type the project name.**
3. **Restores into a scratch database** (`<db>_restore`), in one transaction, with
   `caddy`, `web` and `api` stopped. **If that fails, nothing changes:** the scratch
   database is dropped, the services start again on the old data, and the script exits
   1 (audit F4; previously the live database was dropped first).
4. **Swaps the databases:** the current one is kept as `<db>_pre_restore`, and the
   restored one takes its name.
5. Runs `db-init`, because the dump is restored without owners or privileges: it
   hands every object to `nexus_owner` and grants `nexus_app` again. Then it runs
   migrations (a backup may be older than the code) and starts everything. The drill
   checks ownership and grants after the restore.

**Undo a restore** (until the next restore replaces `<db>_pre_restore`):

```bash
cd deploy && C="docker compose --env-file .env --env-file .env.db -p nexus-prod"
$C stop caddy web api
$C exec -T postgres psql -U nexus -d postgres \
  -c 'ALTER DATABASE nexus RENAME TO nexus_restored' -c 'ALTER DATABASE nexus_pre_restore RENAME TO nexus'
$C up -d --wait --no-build
```

Drop `nexus_pre_restore` when you no longer need it, because it uses disk space.

`make deploy-drill` proves the round trip in a throwaway deployment:
* seed, then fingerprint the data (row counts and digests of documents and of chunks
  including vectors);
* back up, destroy, restore, compare;
* restore a truncated backup with a valid checksum, which must leave the data and the
  running services unchanged.

### Upgrade

1. `make deploy-backup` (always before an upgrade).
2. `git pull` (or check out the release tag), read `CHANGELOG.md`.
3. `make deploy-build NEXUS_VERSION=<version>` and set `NEXUS_VERSION` for Compose (or
   keep `local`).
4. `make deploy-up`: `migrate` applies new migrations before the new API starts.
5. `make deploy-ps`; sign in and search once.

Migrations are forward-only in normal operation. All migrations from M1 to M5 are
additive or data-preserving.

**Tested in the M6 audit**, in isolated deployments and never on the development
database:
* **Upgrade from the pre-accounts schema (0006):** a copy of a real 0006 database
  (9 documents, 446 chunks, 7 conversations, 26 messages, 23 spend rows) migrated to
  0007 through `restore.sh`. Every row and vector digest was identical, everything was
  owned by the credential-less bootstrap owner, and search worked after
  `set-password`.
* **A failing migration:**
  * `make deploy-up` exits 1 with `service "migrate" didn't complete successfully`;
  * the API is not started;
  * the migration rolls back completely (PostgreSQL runs DDL in a transaction);
  * fixing the cause and running `make deploy-up` again recovers.

### Rollback

* **No migration between the versions:** check out the previous tag, `make deploy-build`,
  `make deploy-up`.
* **With a migration:** restore the backup taken before the upgrade with the previous
  version's images (`make deploy-restore`), or, if the migration has a tested downgrade,
  `docker compose -p nexus-prod run --rm migrate alembic downgrade <revision>` before
  starting the old images. Restoring the backup is the documented, tested path.

## Resource use (measured, M6)

| Container | Idle memory | Limit |
|---|---|---|
| api | 1.09 GiB (model loaded) | 2.5 GiB |
| web | 78 MiB | 512 MiB |
| postgres | 51 MiB (small data set) | 1 GiB |
| caddy | 14 MiB | 128 MiB |

Images: `nexus-api` about 2.2 GB (CPU torch and the model), `nexus-web` about 270 MB.
Cold start to healthy: about 35 s. Time to first byte for a dynamically rendered page
through Caddy: 15 ms median on the test host.

**Under a bounded concurrent workload** (M6 audit; scripted models, no paid calls):
* **Load:** a 150-page PDF ingested with the real model (300 chunks, 115 s), three
  concurrent search loops and three concurrent streamed answers.
* **Peaks:** api 2.0 GiB of its 2.5 GiB limit at 207 % CPU (its 2-CPU limit); web
  134 MiB; postgres 52 MiB; caddy 15 MiB. Every request succeeded.
* **Search during embedding:** about 5.7 s median and 7.4 s at worst. Search waits for
  the embedding model's shared inference lock. The web server's API timeout is 10 s, so
  heavier concurrent load could time out searches while a large document is indexed.

Capacity: one API process, 4 concurrent answers, 2 agent runs, one document ingested at a
time; tens of users, not thousands. The budgets bound spend regardless of load. Scale
vertically (`EMBEDDING_THREADS`, CPU and memory limits); several API processes are not
supported (enforced).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `make deploy-up` stops at `api` | `make deploy-logs`; an `unsafe production configuration: …` line names the variable to fix |
| API exits with status 3 | Another API process uses this database; stop it (exactly one is supported) |
| `unsafe database role for the API: …` | The API was given a privileged credential. In production it must be `nexus_app` with `NEXUS_APP_PASSWORD` (compose.yaml sets this); run `make deploy-up` again so `db-init` repairs the roles |
| `preflight: deploy/.env contains database credentials` | Move `POSTGRES_*` and `NEXUS_*_PASSWORD` to `deploy/.env.db` (the API container receives `deploy/.env`) |
| Log `single_process_lock_lost`, readiness 503 for a few seconds | The database restarted. The API takes its lock again (`single_process_lock_reacquired`) and becomes ready; no action needed |
| Log `single_process_lock_taken_by_another_process`, API stops | Another API process took the lock while ours had lost it. Ours stops so that exactly one runs. Find and stop the other process |
| Restore says "the backup did not restore" | The backup is damaged or incompatible; nothing was changed. Try an older backup |
| Caddy unhealthy, certificate errors | DNS not pointing to the host, or ports 80/443 not reachable; `ACME_EMAIL` missing |
| Actions fail with "The request could not be verified" | The site is opened under another host name than `NEXUS_DOMAIN` (Origin check) |
| Chat says it is not configured | No `ANTHROPIC_API_KEY`; add one to `deploy/.env` and `make deploy-up` |
| Network pool overlaps | Another deployment uses `172.30.10.0/24`; set `APP_SUBNET` and `WEB_IP` in `deploy/.env` |
