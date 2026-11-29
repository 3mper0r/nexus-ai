# M5 Technical interview preparation

Twelve questions grounded in the NEXUS AI M5 implementation (accounts, isolation, the
workspace UI). Senior-level model answers plus common incorrect answers. ★ marks
questions aimed at engineers moving into AI engineering.

---

### 1. Your Next.js app talks to a FastAPI backend. Where does authentication live, and why?

**Model answer:** In the API. It is the only component that can enforce access for every
path: pages, Server Actions, route handlers and the MCP server all end up there.
* Next.js stores an opaque token in an HttpOnly cookie and forwards it as a Bearer token.
* It never decides access; its proxy only redirects when no cookie exists.

One identity implementation means one place to audit.

**Common wrong answers:** "Check the session in middleware." "Use a JWT so the frontend
can read the user."

---

### 2. Why opaque, hashed session tokens instead of JWTs?

**Model answer:**
* Revocation is immediate: logout, password change and "sign out other sessions" are
  one UPDATE.
* Only SHA-256 hashes are stored, so a database leak gives no usable token.
* Expiry slides inside an absolute limit.

The cost is one indexed lookup per request, which a JWT would also need once you add
revocation.

**Common wrong answers:** "JWTs are more secure because they are signed." "Store the raw
token so you can show it later."

---

### 3. How do you prevent CSRF when the browser authenticates with a cookie?

**Model answer:** Layers: SameSite=Lax, Origin checks, and an explicit per-session token.
* The API derives the token from the session; pages receive it and send it back as a
  header.
* The BFF forwards the **submitted** value and never derives it from the cookie.
  Deriving it would let a forged request pass.
* Before sign-in, a double-submit cookie protects the login form.
* One documented exception: a read-only search exposed as POST.

**Common wrong answers:** "SameSite solves CSRF." "Our API uses JSON, so CSRF is
impossible."

---

### 4. What is session fixation and how did you prevent it?

**Model answer:** An attacker plants a session id in the victim's browser before login
and shares the session afterwards. We always issue a new token at login, revoke any
token presented with the login request, and rotate all sessions on a password change.

**Common wrong answers:** "HttpOnly prevents it." "Regenerate the CSRF token only."

---

### 5. How do you stop login from revealing which emails have accounts?

**Model answer:**
* One generic message, and exactly one Argon2 verification in every case (a dummy hash
  for unknown accounts), so timing does not leak.
* Normalise the email before throttling and lookup.

Registration cannot be fully hidden without email verification, so it is throttled,
answered generically, and closed in production by default. We document that rather than
pretend.

**Common wrong answers:** "Return 404 for unknown users." "Add a random sleep."

---

### 6. How do you throttle logins safely?

**Model answer:**
* Sliding windows per normalised email and per client IP.
* Bounded memory: an LRU map with a key cap, so spraying cannot exhaust RAM.
* A growing delay rather than a permanent lockout.
* A client IP only from trusted proxies: Next.js keeps a client-supplied
  `X-Forwarded-For`, so without a trusted proxy we do not use IPs at all.

It is per process for now; shared state is a deployment item.

**Common wrong answers:** "Use X-Forwarded-For." "Lock the account after 5 failures."

---

### 7. ★ How do you make sure an LLM agent's tools cannot read another user's data?

**Model answer:** Identity is not a model concern.
* The run carries the owner from the validated session, and every tool call receives it
  as a parameter (`execute(call, owner_id=...)`); every query filters on it in SQL.
* The tool schemas have no owner field and reject unknown fields, so neither the model
  nor a prompt injection inside a document can choose a user.
* Over MCP, the owner travels in request metadata, outside the arguments.
* An isolation test lets user B's agent call `read_pages` with user A's document id and
  expects "not found".

**Common wrong answers:** "The system prompt tells the model to stay in scope." "Filter
the results after the tool returns."

---

### 8. ★ How does MCP fit into a multi-user system without HTTP auth?

**Model answer:** It depends on who starts the server.
* **External stdio clients** (Claude Desktop) run a server for one configured user; a
  missing or unknown user fails closed before anything is served.
* **The API's own child** gets the owner per call from trusted context.

Be explicit about the boundary: a stdio server reads the database with app credentials,
so whoever can start it can read the database anyway. The scoping protects users from
each other's clients, not from the local operator. Remote clients need MCP over HTTP with
OAuth.

**Common wrong answers:** "MCP has auth built in." "Pass the user id as a tool argument."

---

### 9. How do you enforce ownership so a forgotten check is unlikely?

**Model answer:**
* Filter in SQL, in every repository function, with `owner_id` as a required keyword (a
  type error if forgotten).
* Return 404 for foreign ids.
* Make dedup unique per owner.
* Re-check ownership inside the admission transaction.
* Back it with a two-user adversarial matrix, and prove the tests bite with a mutation
  check: remove a filter, and they fail.

**Common wrong answers:** "Check ownership in the route handler." "Hide other users' items
in the UI."

---

### 10. Two spending limits, many concurrent requests: how do both hold?

**Model answer:** Check the global day and the user's day in the same transaction that
inserts the reservation, under one advisory lock. Concurrent admissions serialise, and a
reservation is the worst case, settled to the actual cost on the same row. Evaluation
spend has no user: it counts globally only. A test fires 12 concurrent admissions for two
users and checks both sums.

**Common wrong answers:** "Check the totals before calling the model." "Use a Redis
counter" (without the reservation and settlement model).

---

### 11. How do you add tenancy to a database that already has data?

**Model answer:**
1. Add nullable owner columns.
2. If data exists, create one bootstrap owner without credentials and assign everything
   to it; evaluation rows stay unowned.
3. Verify row counts and that no row is left without an owner, then enforce NOT NULL and
   foreign keys, all in one transaction.

Change unique constraints (dedup) to include the owner. Activate the account with a CLI,
never a default password. Rehearse on a copy of real data and test the downgrade.

**Common wrong answers:** "Give old data to the first user who signs up." "Create
admin/admin."

---

### 12. What did automated accessibility testing catch, and what can it not?

**Model answer:** axe in Playwright caught four real issues:
* a `<summary>` exposed as "generic";
* an accessible name missing its visible label (2.5.3);
* colour-only links (1.4.1);
* `aria-label` on a plain div.

It cannot judge focus order, whether announcements make sense, or how a screen reader
handles a streaming answer. So we add keyboard flows and 320 px reflow tests, and keep a
written list of manual checks: done by inspection, and not yet done with a screen reader.

**Common wrong answers:** "axe passes, so we are WCAG compliant." "Accessibility is a
design-phase concern."
