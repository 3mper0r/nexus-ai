# ADR 0037: Pinned non-root images with the model baked in; exactly one API process, enforced; fail-closed configuration

* Status: Accepted (M6, 2026-11-30; D2, D3, D4, amendments A.4, A.7)

## Context
The API holds per-process state that is correct only with one process: generation and
agent-run slots, login throttling, the ingestion queue and crash recovery. Production
must not start with unsafe configuration, such as a placeholder password, an open
registration by accident or a public trusted proxy.

## Decision
* **Images** (`deploy/api.Dockerfile`, `deploy/web.Dockerfile`):
  * base images pinned by digest (`python:3.12.16-slim-bookworm`,
    `node:24.22.2-bookworm-slim`, uv 0.13.9); dependencies from the lock files
    (`uv sync --locked --no-dev`, `npm ci`);
  * multi-stage: no build tools, tests or dev dependencies in the runtime stage; Debian
    security updates applied in the runtime stage; npm, npx and corepack removed from
    the web runtime;
  * non-root (uid 10001; `node`); read-only root filesystem with tmpfs in Compose;
  * the **embedding model is baked in** at its pinned revision and verified against
    `deploy/model.sha256`; at runtime `HF_HUB_OFFLINE=1` (tested with networking off).
* **One API process:** the image starts uvicorn with `--workers 1`; settings refuse
  `WEB_CONCURRENCY > 1`; and in production the lifespan takes a PostgreSQL **session
  advisory lock** for the process lifetime. A second process against the same database
  exits with status 3. The lock is released explicitly at shutdown (a pooled connection
  would otherwise keep it) and dies with the connection on a crash.
* **Fail-closed configuration:** `production_problems()` lists every unsafe value; the
  error names the variables only. Settings use `hide_input_in_errors` so a validation
  error never echoes the environment (which holds secrets). An empty variable counts as
  unset. The web server checks its own settings in `instrumentation.ts` (Node.js runtime
  only).
* uvicorn runs with `--no-proxy-headers` (the API does its own, restricted trust) and a
  25 s graceful timeout inside Compose's 30 s stop grace period.

## Consequences
* The API image is about 2.2 GB (CPU torch and the model) but starts offline in seconds.
* Vertical scaling only. Several workers would need shared limits in PostgreSQL.
* Builds are reproducible in their inputs (digests, locks, model hashes), not
  bit-for-bit: the Debian security updates depend on the build date, so each release
  records its image digests.

## Alternatives
* Download the model into a volume at first start: network at runtime, slower first boot.
* Distroless or Alpine: harder debugging; musl issues with torch.
* Documentation-only single-process rule: easy to break by accident.

## Amendments (M6 audit, 2026-11-30)
* **The lock is supervised** (F3). A database restart ended the lock's session while the
  API kept serving, and a second API process could then start next to it (reproduced).
  `ProcessLock` now does three things:
  * it checks its session every 5 s;
  * on loss it reports readiness 503 and takes the lock again on a new session;
  * if another process took the lock in the meantime, it shuts this process down
    (SIGTERM), so the lock holder stays the only process.

  Release at shutdown tolerates a dead session. Integration tests and the deployed
  acceptance cover all three paths.
* **No privilege escalation** (F8):
  * no setuid/setgid programs in our images;
  * `cap_drop: ALL` in Compose;
  * `pip` and `yarn` removed (F10);
  * model files read-only (F9).

  `no-new-privileges` is deliberately not set: with AppArmor on older kernels it makes
  every `exec` fail.
* **The database image** (`nexus-postgres`) applies Debian security updates and runs as
  `postgres` without `gosu` (F11).
* Base images are named on literal `FROM` lines (no `ARG`) so Dependabot can update them
  (F12). Node moved to 24.22.3, the newest 24.x patch release.
