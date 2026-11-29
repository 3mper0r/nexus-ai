# M5 Learning Guide: accounts, isolation and an accessible workspace, for a TypeScript engineer

Concise by design. Each topic says what was built, why, how it works, the closest
TypeScript/Node equivalent, and the production mistakes it avoids, with pointers to code.

---

## 1. Who owns identity in a backend-for-frontend setup

**Code:** `auth/`, `api/deps.py`, `apps/web/src/lib/session.server.ts`

The browser talks only to Next.js; Next.js talks to FastAPI. Two places could decide
"who is this?". We let exactly one, the API, do it:
* Next.js keeps an opaque token in an HttpOnly cookie and forwards it as a Bearer token.
* The API validates it on every request and returns 401 if it is invalid.
* Pages never trust the cookie's mere presence. `proxy.ts` only does an *optimistic*
  redirect when there is no cookie at all.

**Mistake avoided:** authorizing in middleware or in the page. Middleware can be
bypassed by Server Actions and route handlers; the API cannot.

## 2. Opaque sessions vs JWTs

**Code:** `auth/tokens.py`, `auth/repository.py`

A session token is 32 random bytes; the database stores only its SHA-256.
* A leaked database yields nothing usable.
* Revocation is one `UPDATE` (logout, password change).
* Expiry slides (written at most once a minute) inside an absolute limit.

A stateless JWT would need a deny-list to revoke, so you end up with a database lookup
anyway.

```ts
const token = crypto.randomBytes(32).toString("base64url");
await db.insert(sessions).values({ tokenHash: sha256(token), expiresAt });
```

## 3. Session fixation and revocation

Every successful login creates a new session and revokes any token the browser
presented. Otherwise an attacker who planted a token before login would share the
victim's session. A password change revokes **all** sessions, including other devices,
and issues a fresh one for the current browser.

## 4. CSRF when cookies authenticate

**Code:** `auth/session.py`, `app/(auth)/actions.ts`, the chat route handler

The cookie is sent automatically on cross-site requests, so we need proof the request
came from our page. Three layers:
1. `SameSite=Lax` on the cookie.
2. Origin checks: Server Actions have them built in, and the streaming route checks
   them explicitly.
3. **An explicit token.** The API derives `SHA-256("nexus-csrf:" + token)`. The page
   receives it through `/auth/me` and sends it back as `X-CSRF-Token`, and the API
   compares it in constant time.

The rule that makes it work: the Next.js server forwards **the value the page
submitted**. If it computed the token from the cookie, a forged form would pass.

Before sign-in there is no session, so the login form uses a double-submit cookie,
compared in the Server Action.

## 5. Account enumeration and timing

Login always does one Argon2 verification (a dummy hash for unknown users) and returns
one message. Without that, "unknown email" answers in 1 ms and "wrong password" in
60 ms. Registration is different: without email verification you cannot hide that an
address is taken. Be honest about it, throttle it, and close sign-up in production.

## 6. Throttling that cannot be turned into a memory leak

**Code:** `auth/throttle.py`

Count failures per key in a sliding window, but cap the number of keys (an LRU map of
10,000 entries). Spraying random emails then only evicts old keys; it cannot grow memory.
Evicting can only *forget* failures, never block someone wrongly.

## 7. Never trust X-Forwarded-For by default

**Code:** `trustedClientIp`, `client_ip`

The spike found that Next.js only *fills in* `X-Forwarded-For` when it is missing, so a
client can send any value. So:
* the API accepts a client IP only from configured proxy addresses;
* Next.js forwards one only when told how many trusted proxies sit in front
  (`TRUSTED_PROXY_HOPS`), taking the entry that many hops from the end.

## 8. Ownership in the query, not after it

**Code:** every `repository.py`, `agent/tools.py`

`get_document(session, id, owner_id=...)` filters `WHERE id = … AND owner_id = …`. It
never fetches the row first and compares afterwards. Making `owner_id` a **required
keyword** turns a forgotten filter into a type error. Return 404, not 403, so ids reveal
nothing. Deduplication must be per owner too, or "this file already exists" returns
someone else's document.

## 9. Identity must not come from the model

**Code:** `agent/graph.py`, `mcp/server.py`

The agent's tools get `owner_id` from the run, which got it from the session. The tool
schemas have no owner field and reject unknown fields, so a model (or a prompt injection
in a document) cannot ask for another user's data. Over MCP, the owner travels as request
metadata (`_meta`), outside the arguments the model writes.

## 10. Two budgets, one lock

**Code:** `rag/repository.py` (`check_budget`)

The global day and the user's day are checked together, in the transaction that
inserts the reservation, under one PostgreSQL advisory lock. Concurrent requests
serialise, so neither limit can be overshot. Settlement updates the same ledger row, so
both sums stay exact.

## 11. Migrating to multi-tenant without losing data

**Code:** `migrations/versions/0007_users_and_ownership.py`

1. Add nullable `owner_id` columns.
2. If data exists, create one owner **without a password** and assign everything to it.
3. Verify the counts and that no row is left without an owner, then switch to NOT NULL
   and foreign keys.

All of this runs in one transaction. Never create a default password; activate the
account with a CLI. Rehearse the migration on a copy of real data.

## 12. Testing many features as "some user" without rewriting every test

FastAPI's `app.dependency_overrides[require_user]` swaps in a fixed principal: the same
seam production uses, so queries stay owner-scoped. The real session path gets its own
tests that never override it, and an isolation matrix uses two real users. A **mutation
check** (deleting a filter makes tests fail) proves the matrix has teeth.

## 13. Next.js 16 specifics that bit

* Middleware is `proxy.ts`.
* `cookies()` is async and writable only in Server Actions and route handlers.
* With Cache Components, reading cookies or headers outside `<Suspense>` fails the
  build, so layouts resolve the user inside a Suspense boundary.
* Error boundaries receive `{ error, retry }`.
* A Server Component cannot reach into an object exported from a `"use client"` module
  (`Forms.ChangePassword` is undefined): export named components.

## 14. Accessibility: automated is a floor, not a verdict

**Code:** `e2e/*.spec.ts`, `components/disclosure.tsx`

axe in Playwright found four real issues:
* a styled `<summary>` announced as "generic", not as a button;
* an accessible name that did not contain the visible label (WCAG 2.5.3);
* links distinguished by colour only (1.4.1);
* `aria-label` on a plain `div`.

But axe cannot judge focus order, meaningful announcements, or how a screen reader
reads a streaming answer. Keep a written list of what was checked by hand and what was
not.

```ts
const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag22aa"]).analyze();
expect(results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);
```
