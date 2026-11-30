# M6 Technical interview preparation

Questions an interviewer could ask about NEXUS's production deployment, with answers
grounded in what was built and measured. ★ marks the strongest stories.

---

### 1. Walk me through how a request reaches your API in production.

Browser → Caddy (TLS, security headers, forwarding headers overwritten) → Next.js
(per-request CSP nonce, Origin check, session cookie → Bearer token plus CSRF token) →
FastAPI (session lookup by token hash, CSRF check, throttle by client IP, owner-scoped
queries) → PostgreSQL on an internal network.

Only Caddy publishes ports. The acceptance test proves this from outside: no published
ports on the other services, the API and database unreachable from another network, and
no egress from the database network.

### 2. ★ How do you get the real client IP behind two proxies without letting clients spoof it?

Every hop can lie, so each hop trusts exactly its predecessor:
* Caddy overwrites `X-Forwarded-For` with the TCP peer and deletes the other forwarding
  headers;
* Next.js trusts one hop;
* the API trusts only the web container's fixed IP (`/32` on a pinned subnet).

`TRUSTED_PROXY_IPS` rejects public ranges and anything wider than a /24. I tested it
with five failed sign-ins, each forging a different IP in every header: the fourth was
throttled. If any forged header had been trusted, nothing would ever be throttled.

### 3. ★ Your plan said `'unsafe-inline'` CSP. What did you ship, and why?

A nonce CSP with `'strict-dynamic'`. The plan's reviewer required trying nonces and
hashes first, so I spiked both on Next.js 16:
* **Hashes:** impossible, because the inline RSC payload scripts change per request.
* **Nonces with Partial Prerendering:** broke hydration (the prerendered shell has no
  nonce: 11 violations).
* **Nonces with every page dynamic:** clean.

I gave up PPR. Time to first byte stayed around 15 ms through Caddy, and the loading
skeletons still stream. The remaining allowance is `style-src-attr 'unsafe-inline'` for
React's style attributes; it cannot run scripts, and I documented its residual risk.

### 4. How do you stop someone deploying with `POSTGRES_PASSWORD=change-me`?

Production startup fails closed. A function lists every unsafe value:
* placeholder or weak secrets;
* HTTP CORS origins;
* public or broad trusted proxies;
* registration not explicitly decided;
* content tracing on;
* non-positive budgets;
* more than one worker.

The process exits with the variable names. A detail that matters: Pydantic's validation
errors include the input values by default, which here means the whole environment with
its secrets. I set `hide_input_in_errors=True` and tested that no secret appears.

### 5. ★ Why exactly one API process, and how is it enforced?

Concurrency slots, login throttling, the ingestion queue and crash recovery are in
memory. Two processes would double every limit, and one could mark the other's
in-progress answers as interrupted. Moving all of that into shared state was not worth
it at this scale.

Three layers enforce it: `--workers 1`, a settings check, and a PostgreSQL advisory lock
held for the process lifetime (a second process exits with status 3).

The integration test found a real bug: closing a pooled SQLAlchemy connection doesn't
close the database session, so the lock survived. It is now released explicitly, and on
a crash the dropped TCP connection releases it.

### 6. Why run migrations in a separate one-shot container?

The API waits for `migrate` to complete successfully. Migrating in the application's
startup races when two instances start, couples a slow migration to health checks, and
makes a migration failure look like a crash loop. Restore also runs migrations, because a
backup can be older than the code.

### 7. How do you know your backups work?

`make deploy-drill` restores them. In a throwaway Compose project it:
1. seeds two users, ingested documents and conversations;
2. fingerprints the data (row counts, plus digests of documents and of every chunk's text
   and embedding vector);
3. backs up, destroys the volumes and starts an empty stack;
4. restores and compares. The fingerprints were identical.

The drill runs in CI and never touches the development database.

### 8. What happens to a streaming answer when you deploy a new version?

SIGTERM: uvicorn stops accepting connections and the open SSE stream is closed. The chat
service persists the partial answer as `cancelled` and closes the upstream model stream
(no further billing). The lifespan then stops ingestion between pages, flushes tracing
and releases the lock.

Compose's 30 s grace period exceeds uvicorn's 25 s timeout. Measured: the stream closed
0.1 s after SIGTERM, with the outcome stored. If the process is killed hard, startup
recovery marks the orphaned generation as interrupted.

### 9. Your scanner reports 96 HIGH/CRITICAL findings in the API image. Is it secure?

At first, 18 findings had a fix:
* PAM, zlib and zstd: fixed by applying Debian security updates in the runtime stage;
* undici and brace-expansion inside npm: fixed by removing npm from the runtime (nothing
  runs it).

The remaining findings have no Debian fix, so I assessed each for applicability. A few
examples:
* the critical zlib CVE is in minizip, which Debian doesn't ship;
* the SQLite CVEs need attacker-controlled SQL or database files, and the API never opens
  SQLite;
* the krb5 CVEs are in the KDC and kadmind, which don't run here.

CI fails on any HIGH/CRITICAL finding that gains a fix, and the assessment has a review
date. Gating on "zero CVEs" would be impossible on any Debian base, and teaches people to
ignore the scanner.

### 10. How do you keep the build reproducible?

The inputs are pinned:
* base images by digest;
* dependencies by lock file (`uv sync --locked`, `npm ci`);
* the embedding model by revision, verified against SHA-256 at build time;
* GitHub Actions and scanner images by commit SHA or digest.

It is not bit-for-bit: Debian security updates are applied at build time, a deliberate
trade of security over byte equality. That is why a release records its image digests.

### 11. What would you change for more traffic?

1. Move per-process state into PostgreSQL (slots, throttle counters) or Redis.
2. Make ingestion a durable job queue; then allow several API processes behind the
   proxy.
3. Put an egress allowlist proxy in front of the API (only `api.anthropic.com`).
4. Add point-in-time recovery.
5. Publish signed images to a registry.

None of this is needed for tens of users, and each adds operational weight, which is why
v1.0 enforces the simpler model instead of half-supporting the complex one.

### 12. What did the deployment testing find that unit tests could not?

Several things:
* Caddy crash-looped on an empty `email` directive.
* Server Actions were rejected until `X-Forwarded-Host` carried the port.
* `X-Powered-By` leaked.
* The nonce CSP broke hydration with PPR.
* A stale image hid a test failure.
* The advisory lock survived connection pooling.
* The web's startup check used `process.exit` in code that Next.js also bundles for the
  edge runtime.

Each one was fixed with a test that would catch it again.

### 13. ★ Your tests were green. What did an adversarial audit still find?

Six real issues, each with a reproduction first and a regression test after:
1. **The 404 page.** It was prerendered without the CSP nonce, so its scripts were
   blocked.
2. **A database restart silently dropped the single-process lock.** I started a second
   API next to the first one and it ran. The fix is a watchdog: re-take the lock, report
   not ready meanwhile, and stop if another process holds it.
3. **Restore dropped the live database before knowing the backup was good.** A truncated
   dump with a valid checksum wiped the data. Restore now goes into a scratch database,
   swaps only on success, and keeps the old one for undo.
4. **The public Caddy image was never scanned** and had 106 fixable HIGH/CRITICAL
   findings.
5. **setuid programs plus default capabilities** left a privilege-escalation path despite
   non-root users.
6. **The exposure checks would have passed with a broken probe.**

The common thread: tests checked that things work, not how they fail. The audit asked
what happens when a dependency restarts, an input is bad, or a check itself is broken.

### 14. ★ How did you apply least privilege to the database, and what does it not protect against?

I used three roles:
* **Administrator:** only inside the database container and a one-shot provisioning
  job.
* **Schema owner:** runs migrations.
* **Runtime role:** the API's; rows only.

Default privileges grant future tables automatically. A restore runs provisioning again,
because dumps are restored without owners. The API refuses to start if its role can do
more, and every container receives only its own credential, checked by value.

A deployed test confirms the runtime role is refused 28 operations, including:
* DDL and `TRUNCATE`;
* temporary tables;
* creating roles or databases;
* `COPY … TO PROGRAM`, `pg_read_file` and `lo_import`;
* `SET ROLE`;
* the maintenance databases;
* large objects.

Two limits I documented rather than hid:
* **libxml2:** PostgreSQL's XML parser is still reachable through the `xml` type, and
  memory corruption in a backend ignores SQL roles.
* **Passwords:** any role can change its own password, which is a denial-of-service
  lever.
