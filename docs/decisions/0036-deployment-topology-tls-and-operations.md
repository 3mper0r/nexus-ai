# ADR 0036: One-host Compose deployment behind Caddy, three networks, scripted backups

* Status: Accepted (M6, 2026-11-30; D1, D5, D9, amendments A.2, A.3, A.6)

## Context
Before M6, NEXUS ran only in development: plain HTTP, the API and database on host ports.
`__Host-` cookies need HTTPS, and the web layer's Origin and CSRF checks are only a
boundary if the API cannot be reached directly. The target is one host at portfolio
scale, operable by one person.

## Decision
* **Docker Compose** project `nexus-prod` (`deploy/compose.yaml`) with five services:
  `caddy`, `web`, `api`, a one-shot `migrate` and `postgres`.
* **Caddy is the only container with published ports** (80, 443). Let's Encrypt for a
  real domain; its local CA for `localhost`. HTTP redirects to HTTPS. HSTS only when
  `HSTS_MAX_AGE` is set (a real domain).
* **Three networks:**
  * `edge` (caddy, web);
  * `app` (web, api) with a fixed subnet and a fixed web address, not internal, so the
    API reaches `api.anthropic.com`;
  * `db` (api, migrate, postgres), `internal`: no egress, no DNS to the outside.
* **Client IP chain:** Caddy overwrites `X-Forwarded-For` with the TCP peer and deletes
  `X-Real-IP`, `Forwarded` and `X-Nexus-Client-IP`; web trusts one hop; the API trusts
  only `WEB_IP/32`. `TRUSTED_PROXY_IPS` accepts CIDR and is validated.
* **Migrations** run in `migrate` (`alembic upgrade head`); the API starts only after it
  completed successfully. Never migrated at API startup.
* **Backups:** `deploy/backup.sh` (`pg_dump -Fc` in the database container, SHA-256 file,
  retention), `deploy/restore.sh` (checksum, typed confirmation, stop, recreate,
  `pg_restore`, migrate, start) and `deploy/drill.sh`, which proves the round trip in an
  isolated project with fingerprints of all user data.

## Consequences
* One command brings up a working HTTPS stack; the database and API have no exposure.
* The API (and web) keep general internet egress. An egress proxy restricted to
  `api.anthropic.com` would narrow what a compromised process can reach; deferred.
* Restore recreates the database (`DROP … WITH (FORCE)`, `CREATE`) instead of
  `pg_restore --clean`: simpler and leaves no objects behind from a newer schema.
* No point-in-time recovery: the recovery point is the last backup.

## Alternatives
* Bring-your-own reverse proxy: requirements could only be documented, not tested.
* nginx with manual certificates: more moving parts for the same result.
* A backup sidecar or WAL archiving: beyond portfolio scope.

## Amendments (M6 audit, 2026-11-30)
* **Docker Engine 28+ is required** and checked by `make deploy-up` (F1). Older engines
  let hosts on the same network reach unpublished container ports by routing through the
  Docker host.
* **Restore no longer destroys before it has succeeded** (F4). It restores into a scratch
  database in one transaction and swaps only on success, keeping the previous database as
  `<db>_pre_restore` for undo. A checksum file is required (F5), paths are resolved
  before changing directory (F6), and a failed backup leaves no partial file (F7). The
  drill now also restores a truncated backup and requires data and services to be
  unchanged.
* **Least privilege:** every container drops all Linux capabilities (Caddy keeps
  `NET_BIND_SERVICE`). PostgreSQL runs as `postgres` from the start, from
  `deploy/postgres.Dockerfile` (F8, F11).
* **Acceptance:**
  * the exposure checks gained positive controls and cover every address of every
    internal service;
  * new checks for the edge (redirect, foreign Host), the hardening, database-restart
    resilience, and streaming plus interruption through the whole chain, using the
    scripted demo models in the production API image (`deploy/testing/`).
* **F13 (resolved before release):** separate administrator, schema-owner and runtime
  roles, a one-shot `db-init` service, and two env files: settings in `deploy/.env`,
  credentials in `deploy/.env.db`. See ADR 0040.
