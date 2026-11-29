# ADR 0031: Accounts, server-side sessions and CSRF, owned by the API

* Status: Accepted (M5, 2026-11-29; decisions D1–D4, D8, D12 and requirement A1)

## Decision
* **FastAPI is the only identity and authorization authority.** Next.js stores the
  opaque session token in an HttpOnly cookie and forwards it as `Authorization: Bearer`
  on its server-side requests. It never decides access.
* **Credentials:** email and password.
  * Emails are normalised in one function: trim, NFKC, lower-case, validated.
  * Passwords are 12–128 characters, with no composition rules; a small bundled list of
    common passwords is refused.
  * Hashing is Argon2id (m=32 MiB, t=3, p=1, about 60 ms), run in worker threads behind
    a semaphore.
* **Sessions:** `secrets.token_urlsafe(32)`; only `SHA-256(token)` is stored
  (`user_sessions`).
  * Expiry is 7 days sliding (written at most once a minute) and 30 days absolute.
  * Logout revokes the session.
  * **Fixation:** every login creates a new session and revokes a token presented with
    it.
  * A password change revokes all sessions and issues a new one for the browser that
    made the change.
* **Default-deny:** the v1 router mounts everything except health and
  `/auth/{register,login,options}` under one dependency that validates the session. A
  route-inventory test (over the OpenAPI document) fails on any unprotected route.
* **CSRF, explicit, on top of SameSite=Lax and the Origin checks:**
  * *Signed in:* the API derives `SHA-256("nexus-csrf:" + session token)`, returns it from
    login and `/auth/me`, and rejects any non-GET request whose `X-CSRF-Token` differs
    (constant time). Pages render the token into forms and the chat client. Next.js
    forwards the **submitted** value and never derives it from the cookie.
  * *Before sign-in:* the login and registration forms use a double-submit token (an
    HttpOnly, SameSite=Strict cookie set by `proxy.ts`), compared in the Server Action
    before the API is called.
  * One documented exception: search is a read exposed as POST. The search page runs it
    on GET navigation with the token from `/auth/me`; a forged navigation only shows
    results to the victim.
* **No enumeration on login:** one Argon2 verification in every case (a dummy hash for
  unknown or credential-less accounts) and one message, "Invalid email or password."
  Registration cannot hide a taken address without email verification; it answers with
  a generic refusal, is throttled per IP, and is closed in production by default.
* **Throttling (bounded memory):** sliding windows per normalised email (5 failures in
  15 min, then a growing delay) and per client IP (50).
  * The windows are LRU maps capped at `LOGIN_THROTTLE_MAX_KEYS` (10,000), held in
    memory per process.
  * The client IP is taken from `X-Nexus-Client-IP` only when the TCP peer is in
    `TRUSTED_PROXY_IPS`. Next.js sends it only with `TRUSTED_PROXY_HOPS` ≥ 1, because it
    keeps a client-supplied `X-Forwarded-For` unchanged (spike S2).
* **Errors:** 401 without a valid session, 403 `csrf_failed`, and **404 for resources of
  other users** (the same answer as for missing ones).
* **Never logged:** passwords, tokens, CSRF values, `Authorization`/`Cookie` headers,
  emails at login. Logs and traces carry the user id only (unbound after each request).
* **Cookies:** `nexus_session` (HttpOnly, SameSite=Lax, Path=/), with `Secure` and the
  `__Host-` prefix in production.
* **Administration:** `nexus-admin create-user | set-password | list-users`; passwords
  only by hidden prompt or stdin.

## Consequences
* \+ Revocation is immediate, a database leak yields no usable session, and identity has
  exactly one implementation.
* − One session lookup per API request (an indexed primary-key-like query).
* − Throttling resets on restart and is per process (M6, with the other limits). A
  targeted account can be slowed down by failed attempts against it (growing delay, not
  a permanent lockout).
* − No MFA, no email verification or reset by email (the CLI resets passwords).

## Audit amendments (2026-11-29)
* Each login, password-change and sign-up attempt is counted **before** the awaited
  verification and taken back on success, so concurrent guesses cannot all pass the check
  (A1). Sign-up uses the per-IP window (50), so failed sign-ups behind an unknown IP cannot
  block registration for everyone (A5).
* Redirect targets after sign-in reject control characters, whitespace and backslashes,
  and must parse to our own origin (A2: `/\t/evil` used to pass).
* Cookies are cleared with the attributes they were set with, so the browser accepts
  the deletion of `__Host-` cookies (A3).
