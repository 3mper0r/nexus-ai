# M5 Implementation Plan: accounts, per-user isolation and a cohesive product interface

* Date: 2026-11-29
* Status: **Approved 2026-11-29** (D1–D12, with the requirements in §A, which take
  precedence over the rest of this plan where they are more specific).
* Builds on: M4 (`3ee088d`). Roadmap row 6 reads "Authentication, containerised API/web,
  hardening"; the requested focus is accounts, isolation, authorization and the product
  interface. Containerisation is proposed for M6 (decision D10).
* Cost: **no paid API calls.** All tests use scripted models; the live and evaluation
  suites are not re-run. The retrieval evaluation (free) must keep passing.

## A. Approved requirements (2026-11-29)

**A1 Authentication and session security**
* FastAPI is the only authority for identity and authorization; Next.js stores and
  forwards the opaque token and never decides access.
* Tokens: `secrets.token_urlsafe(32)`; only `SHA-256(token)` is stored. Cookie
  `HttpOnly`, `SameSite=Lax`, `Path=/`; `Secure` and the `__Host-` prefix in production.
* **Explicit CSRF protection** for every state-changing browser request, including the
  authentication forms, on top of SameSite and the Origin checks:
  * *Authenticated requests:* the API derives a per-session CSRF token
    (`SHA-256("nexus-csrf:" + session token)`) and returns it from login and `/auth/me`.
    Pages render it into forms and the chat client. Next.js forwards the **submitted**
    value as `X-CSRF-Token`; it never computes it from the cookie. The API rejects any
    non-GET request made with a session whose header does not match (constant time).
  * *Login and registration* (no session yet): a double-submit token. A random
    `nexus_csrf` cookie (HttpOnly, SameSite=Strict, `__Host-` in production) is
    compared with a hidden form field in the Server Action before the API is called,
    plus the Origin check.
* **Session fixation:** every login creates a new session, and a session token presented
  at login is revoked. A password change revokes **all** sessions and issues a new one for
  the current browser.
* **Email normalisation**, one function for every path: trim, Unicode NFKC, lower-case
  (the whole address); format and ≤ 254 characters validated.
* **No enumeration:** login answers "invalid email or password" with one Argon2
  verification in every case (a dummy hash for unknown accounts). Registration of an
  existing email: *as implemented*, a generic refusal, throttled per IP, with sign-up
  closed in production by default. Without email verification a fake success cannot hide
  the existing account (that person could not sign in); deviation recorded in the M5
  report.
* **Never logged:** passwords, raw tokens, CSRF tokens, `Authorization` and `Cookie`
  headers. A log-capture test runs register, login, password change and logout.
* **Throttling with bounded memory:** fixed-capacity maps (LRU eviction, e.g. 10,000 keys)
  per account and per client IP. The client IP comes from `X-Nexus-Client-IP` **only**
  when the TCP peer is a configured trusted proxy (`TRUSTED_PROXY_IPS`, default
  loopback, i.e. our Next.js server). Next.js derives it from its own socket-facing
  `X-Forwarded-For` entry and ignores client-supplied hops unless
  `TRUSTED_PROXY_HOPS` > 0.

**A2 User isolation:** ownership is enforced in services and SQL queries (required
`owner_id` keywords), never only in routes or the frontend. Covered: upload, dedup per
owner, list and delete; ingestion and recovery; semantic search and the vector query; RAG
conversations and history; agent tools and traces; extraction; citations and page access;
MCP tools and resources; evaluation and operational endpoints. The identity always
comes from the validated session (or, for MCP, from trusted context), never from a
request parameter or a model-generated tool argument. Adversarial integration tests use
at least two independent users.

**A3 MCP:** the trusted-local-operator model is approved.
* API-managed MCP: the owner travels in MCP `_meta`, set by our client from the run's
  context; the model cannot set it (it is not in the tool schema, and arguments with
  unknown fields are rejected).
* External stdio clients: `NEXUS_MCP_USER` is required; a missing or unknown user makes
  the server exit with an error before serving (fail closed).
* Local database access is outside the isolation boundary, documented in README and ADR.
* No HTTP MCP, no OAuth.

**A4 Financial safeguards:** the global daily budget and a per-user daily cap
(`USER_DAILY_BUDGET_USD`, default $0.50) are both checked in **one** transaction under
the existing advisory lock, for every reservation (RAG, agent call, extraction).
Cancellation and settlement update the same row, so both sums stay exact. Concurrency is
tested. Evaluation rows (`kind = eval`, `user_id` NULL) count toward the global budget
as before but toward no user's cap; the evaluation's own $0.50 cap and guard stay
unchanged.

**A5 Existing data:** all documents, chunks, conversations, messages, runs, steps and
ledger rows are preserved and assigned to a bootstrap owner with **no credentials**
(`password_hash` NULL, unusable until `nexus-admin set-password`). The migration
verifies counts and orphan-free ownership, and enforces NOT NULL and foreign keys
afterwards. Dedup becomes unique per `(owner_id, sha256)`.

**A6 Product interface:** a cohesive AI workspace, not separate demo pages. Navigation and
layout, login and registration, documents, search, RAG and agent chat, citations, agent
traces, extraction, status, responsive layouts, loading, empty and error states, and
keyboard navigation, all built with Tailwind and a small component set. No new UI
dependencies, no decorative excess. Target WCAG 2.2 AA; the report separates
**automated checks** (axe, Playwright keyboard flows) from **manually verified**
criteria.

**A7 Workflow:**
* Commit this plan, verify M4 remote CI, run the free spike, then all phases.
* No paid API calls; scripted providers only. The exposed key is never reused.
* Stop after implementation and acceptance verification. Do not commit M5 and do not
  start M6 before review.

## 0. Starting point (facts from the code)

* No users. Every document, conversation, agent run and ledger row is global; every
  endpoint is reachable by anyone who can reach the API (on `127.0.0.1` by default).
* `documents.sha256` is **globally unique**. Upload dedup returns the existing document,
  so with several users, uploading a file another user owns would hand back *their*
  document. It must become unique per owner.
* The browser never calls the API directly. Pages are Server Components, mutations are
  Server Actions, and streaming answers go through one Route Handler proxy
  (`app/api/conversations/[id]/messages`, which already checks `Origin`). Every API call
  therefore leaves from the Next.js server, which is where a session can be attached.
* The agent's tools (`DatabaseToolExecutor`) and the MCP server query all documents.
  The MCP child of the API serves every request of that API process.
* The daily budget is global (advisory lock). Generation and agent slots are per process.

## 1. Scope

**In:**
1. Accounts: email + password registration and login, logout, password change, and
   server-side sessions.
2. User-level ownership of documents (and their chunks), conversations (messages, agent
   runs, steps) and ledger rows. Every read and write is scoped in SQL.
3. Authorization on every API endpoint (default-deny), in the agent's tools, in
   extraction, in search and in the MCP server.
4. Migration of existing data to a bootstrap owner without data loss.
5. A cohesive product interface: sign-in flow, app shell with account menu, an overview
   page, a consistent component set, responsive layouts, WCAG 2.2 AA, and explicit
   loading, empty and error states on every page.
6. Product-level tests: an isolation matrix over every route, session and CSRF tests,
   migration tests, browser end-to-end tests with accessibility scans.

**Out (unchanged or later):**
* Roles and admin UI.
* Teams and sharing.
* OAuth or social login.
* Email delivery (verification, reset links).
* MFA.
* MCP over HTTP.
* A durable job queue.
* Containers and multi-process deployment (M6).
* No new AI features. RAG, agent, extraction, MCP tools, tracing and evaluation keep
  their behaviour.

## 2. Decisions requiring approval (recommendation first)

| # | Decision | Recommendation | Alternatives |
|---|---|---|---|
| D1 | Who owns authentication | **The API** owns users and sessions (FastAPI, PostgreSQL). Next.js only stores the opaque session token in a cookie and forwards it as `Authorization: Bearer` on its server-side calls | Auth.js in Next.js with a signed JWT to the API (two places that understand identity; JWT revocation is hard) |
| D2 | Credentials | **Email + password**, Argon2id (`argon2-cffi`, MIT). 12–128 characters, no composition rules, rejected if on a small bundled common-password list. No email verification (no mail server) | OAuth via GitHub (external dependency and secrets; the user's data goes to a third party); magic links (need email) |
| D3 | Sessions | **Opaque random token** (32 bytes), stored only as a SHA-256 hash in `user_sessions`. 7-day sliding expiry, 30-day absolute, revoked on logout and on password change (other sessions too) | Signed stateless JWT (no server-side revocation) |
| D4 | Registration | **Open sign-up** with `REGISTRATION_ENABLED` (default `true` locally, `false` when `APP_ENV=production`), plus a CLI (`nexus-admin create-user`, `set-password`) | Invite-only; CLI only |
| D5 | Existing data | Migration `0007`: **if any rows exist**, create a bootstrap owner (`BOOTSTRAP_OWNER_EMAIL`, default `owner@localhost`) **with no usable password**, assign all rows to it, then make `owner_id` NOT NULL. `nexus-admin set-password --email …` activates it. Nothing is deleted | Assign to the first user who registers (a race, and surprising); delete old data |
| D6 | Budget | Keep the **global** daily budget and add a **per-user** daily cap (`USER_DAILY_BUDGET_USD`, default $0.50), checked under the same advisory lock. `llm_usage.user_id` (nullable: evaluation rows have none) | Global only (one user can exhaust everyone's day) |
| D7 | MCP access boundary | **Two modes, one schema.** *Desktop mode* (Claude Desktop/Code): `NEXUS_MCP_USER=<email>` is required and every tool and resource is scoped to that user; no override. *Delegated mode* (the API's own child, `AGENT_TOOL_BACKEND=mcp`): the parent sends the owner per call in MCP `_meta`, supported by FastMCP's client and server, so the pinned input-schema hashes do not change. Documented honestly: stdio MCP reads PostgreSQL with the application's credentials, so whoever can start it can read the database anyway. User scoping in MCP is about **correctness** (Claude Desktop never sees another user's documents), not a boundary against the local operator. A real boundary for remote clients needs MCP over HTTP with OAuth (still deferred) | MCP server calls the API with a per-user token instead of the database (a real boundary, but the server becomes an API client and loses the direct executor: a larger change) |
| D8 | Not-found vs forbidden | **404 for resources the user does not own**, the same response as for missing ones, so ids reveal nothing. 401 without a session | 403 (reveals existence) |
| D9 | UI building blocks | **Tailwind v4 plus a small set of our own primitives** (Button, Field, Card, Alert, EmptyState, Skeleton, Dialog via native `<dialog>`). No component library | shadcn/ui or Radix (more code and dependencies than this app needs) |
| D10 | Containerisation | **Defer to M6** (deployment milestone: containers, shared concurrency limits, the read-only MCP role) | Include Dockerfiles for API and web now |
| D11 | Browser tests | **Playwright + `@axe-core/playwright`** (dev dependencies), about 10 flows against the scripted demo backend (no API key), run locally and in a CI job with PostgreSQL | No browser tests (UI regressions and accessibility unchecked) |
| D12 | Login throttling | **Per account and per client IP**, sliding window (5 failures per account per 15 min, then a growing delay; 50 per IP). Kept in memory per process, like the other limits; a restart clears it (documented, M6 item) | Database-backed counters (survive restarts; another table) |

## 3. Design

### 3.1 Data model (migration `0007_users_and_ownership`)

* `users`: `id` uuid, `email` (normalised lower-case, unique, ≤ 254), `password_hash`
  (nullable: the bootstrap owner has none until set), `created_at`, `password_changed_at`.
* `user_sessions`: `id`, `user_id` → users (CASCADE), `token_hash` (unique), `created_at`,
  `last_seen_at`, `expires_at`, `absolute_expires_at`, `revoked_at`, `user_agent` (≤ 200,
  shown on the account page).
* `documents.owner_id` NOT NULL → users; the unique constraint becomes
  `(owner_id, sha256)`; index `(owner_id, created_at)` for the library list.
* `conversations.owner_id` NOT NULL → users; index `(owner_id, updated_at)`.
* `llm_usage.user_id` NULL → users (D6).
* Chunks, messages, agent runs and steps inherit ownership through their parent. Search
  filters chunks by owned, ready documents (the existing filtered HNSW path with
  iterative scans, ADR 0014). No owner column on chunks.
* Downgrade: possible while only one owner exists (drops ownership); documented.

### 3.2 Authentication (API)

* `POST /api/v1/auth/register`, `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`,
  `POST /auth/password`, `GET/DELETE /auth/sessions` ("sign out other sessions").
* **Default-deny:** one dependency (`CurrentUser`) on the v1 router; public routes are an
  explicit allowlist: health live/ready, register, login. A route-inventory test walks
  `app.routes` and fails if any route outside the allowlist answers without a session.
* Login always does one Argon2 verification (a dummy hash for unknown emails) and returns
  the same error and timing for "no such user" and "wrong password".
* `last_seen_at` is updated at most once a minute per session, so reads do not write on
  every request.
* Settings: `SESSION_TTL_DAYS` 7, `SESSION_ABSOLUTE_DAYS` 30, `REGISTRATION_ENABLED`,
  `BOOTSTRAP_OWNER_EMAIL`, `USER_DAILY_BUDGET_USD`.

### 3.3 Authorization (ownership)

* Repository functions that read or write user data take `owner_id` as a required
  keyword and filter in SQL. No fetch-then-check, no optional owner arguments.
* Covered paths:
  * documents: upload with dedup per owner, list, get, delete, extract;
  * search, including the `document_ids` filter, where ids not owned are ignored, as if
    absent;
  * conversations: create, list, get, delete, and posting messages (RAG and agent);
  * agent runs, steps and traces;
  * `/llm/status`: own usage, plus the global remaining budget;
  * ingestion and recovery, which keep the owner and never cross it.
* **Agent tools:** the run binds the owner when it starts (`ToolScope(owner_id)` passed to
  `execute`). `search_documents`, `list_documents` and `read_pages` only see the owner's
  ready documents. Citation validation is unchanged: it already accepts only evidence
  that was sent in the run.
* **MCP** (D7): the server resolves its scope per call (desktop: fixed user; delegated:
  `_meta`), refuses to start in desktop mode without a valid `NEXUS_MCP_USER`, and in
  delegated mode rejects calls without an owner. Resources are scoped the same way.
* **Background work:** ingestion, chat and agent recovery jobs carry the owner id from
  the row; nothing runs "as nobody".
* Tracing metadata gains the opaque `user_id` (a UUID, no email). Logs gain `user_id`
  through the structlog context.

### 3.4 Web application

* **Session cookie** `nexus_session`: `HttpOnly`, `SameSite=Lax`, `Path=/`, and `Secure` with the
  `__Host-` prefix when served over HTTPS. Set and cleared only by Server Actions (login,
  register, logout). The token never reaches client JavaScript.
* `lib/api/client.ts` reads the cookie on the server and adds `Authorization`. A 401 from
  the API clears the cookie and redirects to `/login?next=…`; `next` must be a relative
  path, to prevent open redirects.
* `proxy.ts` (Next 16) only redirects requests without a cookie, as an optimistic
  check. **Authorization is always the API's.** Pages never trust the cookie's presence.
* The SSE Route Handler keeps its `Origin` and content-type checks and forwards the
  session. Server Actions keep Next's built-in origin check. SameSite=Lax blocks
  cross-site POSTs carrying the cookie.

### 3.5 Product interface

* **Pages:**
  * `/login`, `/register`;
  * `/`, an overview: library and conversation counts, recent conversations, recent
    documents, today's spend against the user's cap, quick actions;
  * `/documents`, `/search`, `/chat`, unchanged in function;
  * `/account`: email, password change, active sessions, sign out of other sessions;
  * `/status`, moved to the footer.
* **Shell:** a consistent header with the primary navigation and an account menu (email,
  Account, Sign out). On narrow screens the navigation collapses into a disclosure menu.
  The footer shows the version and a link to status.
* **Primitives** (D9): one Button style set, form fields with labels, hints and errors
  (`aria-describedby`), Card, Alert (error, warning, info), EmptyState with a next
  action, Skeleton, and a confirmation Dialog (delete document or conversation).
* **States, per route:**
  * `loading.tsx` skeletons that match the final layout;
  * `error.tsx` with a retry and the request id;
  * `not-found.tsx`;
  * empty states: no documents yet (upload call to action), no results, no
    conversations, chat without ready documents;
  * pending states on every submit button, with double-submit protection.
* **Responsive:** 360 px to wide desktop. The chat composer and research panel stack on
  mobile; tables become lists.
* **Accessibility (WCAG 2.2 AA):**
  * every control reachable and operable by keyboard, with visible focus;
  * focus moved to the page heading after navigation and to the first error after a
    failed submit;
  * streaming answers announced with `aria-live="polite"` once per completed answer, not
    per token;
  * contrast ≥ 4.5:1, target sizes ≥ 24 px, `prefers-reduced-motion` respected;
  * axe finds no serious or critical issues on any page.

## 4. Security considerations

| Threat | Mitigation | Test |
|---|---|---|
| IDOR: another user's ids | Owner filter in SQL on every path; 404 (D8) | Isolation matrix: user B with each of A's ids on every route |
| Cross-user dedup leak | Unique `(owner_id, sha256)` | Same PDF by two users: two documents, no shared id |
| Search or agent reaching foreign documents | Owner scope in the vector query and in every tool | Isolation tests for search, the `document_ids` filter, all three tools, and `read_pages` with a foreign id |
| MCP scope | Desktop: fixed user, required. Delegated: owner per call, rejected if missing | stdio tests with two users; a call without owner fails; resources scoped |
| Unprotected new route | Default-deny dependency plus a route-inventory test | Every route except the allowlist returns 401 without a session |
| Session theft or fixation | HttpOnly cookie, token hashed at rest, new token on login, rotation on password change, expiry | Expiry, logout and password-change revocation, cookie flags |
| CSRF | SameSite=Lax; Server Action origin check; `Origin` check on the SSE proxy; JSON-only API | Cross-origin POSTs to the proxy and to actions are rejected |
| Credential stuffing, enumeration | Throttling (D12); uniform errors and timing; Argon2id | Throttle thresholds; identical responses for unknown and wrong |
| Open redirect after login | `next` limited to relative paths | Absolute or scheme-relative `next` ignored |
| Secrets in logs and traces | No tokens, passwords or emails in logs or traces; `SecretStr` for passwords in models | Log capture test during register and login |
| Budget abuse by one user | Per-user daily cap under the shared lock (D6) | Two users, cap reached for one only |
| Data migration loss | Backfill to the bootstrap owner, then NOT NULL, in one transaction | Upgrade from `0006` with existing rows; downgrade path |

Residual risks, documented:
* no MFA or email verification;
* throttling resets on restart;
* the MCP stdio trust boundary as described in D7;
* the API still binds to loopback, and running it publicly needs HTTPS (M6).

## 5. Implementation sequence

0. **Offline spike ($0):**
   * Argon2id parameters and timing on this machine (target ~50–100 ms);
   * Next 16 `proxy.ts` and cookie behaviour on `http://localhost`;
   * FastMCP `_meta` round trip over stdio;
   * migration `0007` on a copy of the dev database.
1. **Data model:** migration `0007`, models, `nexus-admin` CLI (`create-user`,
   `set-password`, `list-users`). Migration tests with and without existing data.
2. **Auth API:** users, sessions, register, login, logout, me, password, sessions,
   throttling, the default-deny dependency, and the route-inventory test.
3. **Ownership in services:**
   * documents, ingestion and dedup;
   * search;
   * conversations, RAG and the SSE stream;
   * agent runs and recovery;
   * extraction;
   * per-user budget.

   Each with isolation tests. Test harnesses (`make_serve`, demo app, evaluation) get a
   logged-in test user. The retrieval evaluation and thresholds must stay green.
4. **Agent tools and MCP scoping:** `ToolScope`, desktop and delegated modes, stdio tests
   with two users, README update for `NEXUS_MCP_USER`.
5. **Web authentication:** login, register, account, cookie handling, forwarding, 401
   handling, `proxy.ts`, the SSE proxy.
6. **Product interface:**
   * shell and account menu;
   * primitives;
   * the overview page;
   * loading, empty and error states on every route;
   * responsive layouts and accessibility.
7. **Browser tests (D11):** sign up, sign in and out, upload and search, RAG and agent
   chat (scripted), deleting with confirmation, two users isolated in the UI, keyboard
   navigation, axe scans of every page, mobile viewport.
8. **Audit, docs, report:**
   * ADRs 0031 (authentication and sessions), 0032 (ownership and authorization), 0033
     (MCP access boundary), 0034 (existing data migration), 0035 (UI system and
     accessibility);
   * README, overview, M5 report, learning guide, interview prep;
   * independent audit;
   * commit on approval.

## 6. Testing

* **Unit:**
  * password hashing and policy;
  * token generation and hashing;
  * session expiry rules;
  * throttling;
  * `next` validation;
  * the route inventory.
* **Integration** (real PostgreSQL):
  * the full isolation matrix: two users across every route, including SSE, extraction
    and deletes;
  * dedup per owner;
  * search and agent tools;
  * session lifecycle;
  * the per-user budget under concurrency;
  * migration `0007` with existing rows.
* **Model:** the real stdio MCP server in both modes with two users, and the retrieval
  evaluation unchanged.
* **Browser** (Playwright + axe): the flows in §5.7 against the scripted backend.
* **Regression:** every M0–M4 test keeps passing. Harnesses authenticate once instead of
  each test being rewritten. CI stays offline: no key, no Langfuse, no RAGAS, no network.

## 7. Definition of done

- [ ] Registration (where enabled), login, logout, password change and session revocation work in the UI and API; sessions are hashed at rest and expire as configured
- [ ] Every API route except the public allowlist requires a session (route-inventory test)
- [ ] Two users cannot see, search, cite, extract, delete, stream or otherwise reach each other's documents, conversations, runs or usage through the API, the agent tools or MCP (isolation matrix)
- [ ] Dedup is per owner; the per-user daily cap and the global budget both hold
- [ ] Existing data survives migration `0007` under a bootstrap owner that can be activated with the CLI
- [ ] MCP: desktop mode requires and enforces `NEXUS_MCP_USER`; delegated mode requires a per-call owner; tool schemas and hashes unchanged
- [ ] Cohesive interface: shell with account menu, overview page, account page, consistent primitives; every route has loading, empty and error states
- [ ] Responsive from 360 px; WCAG 2.2 AA targets met; axe reports no serious or critical issues on any page
- [ ] Browser end-to-end suite passes locally and in CI; all M0–M4 tests pass; CI remains offline
- [ ] No paid API calls; docs, ADRs 0031–0035, report, learning materials, audit; commit on approval

## 8. Risks

* **Breadth:** every service gains an owner parameter. Mitigated by required keywords
  (type-checked), one isolation matrix, and doing services in one phase.
* **Test churn:** about 350 tests assume no auth. Mitigated by authenticating inside the
  shared harnesses and fixtures, not in each test.
* **Search performance with owner filters:** HNSW with filters relies on iterative scans.
  The existing "uses the HNSW index" test is extended to the owner filter.
* **UI scope creep:** limited to the pages in §3.5. Visual polish beyond consistency is
  M6.
