# M5 Implementation Report: accounts, per-user isolation and a cohesive workspace

* Date: 2026-11-29
* Status: **Implemented, initial acceptance approved, independently audited (§9).
  Not committed; awaiting final approval.** M6 not started.
* Plan: [m5-plan.md](m5-plan.md) (approved 2026-11-29, decisions D1–D12 and
  requirements A1–A7), committed as `5636415`. Spike: [m5-spike.md](m5-spike.md).
* Prerequisite: M4 `3ee088d` on `origin/main` with green remote CI (CI #6, Embedding
  model #4). M3 `c3b60a8`: CI #5, Embedding model #3.
* **Paid API calls in M5: none.** Every test uses scripted models; the exposed key was
  not used. The live (`-m llm`) and paid evaluation (`-m eval`) suites were not run.

## 1. Results

| Suite | Result | M4 |
|---|---|---|
| Backend unit (`make api-check`: ruff, format, mypy strict, unit) | **270 passed** | 236 |
| Backend integration (real PostgreSQL) | **142 passed** | 101 |
| Real embedding model (incl. retrieval-evaluation thresholds, real stdio MCP) | **15 passed** | 15 |
| Browser (Playwright + axe; desktop Chrome and Pixel 7) | **22 passed** (see §7) | n/a |
| Web: ESLint, `tsc`, production build | pass | pass |

Final figures after the audit (§9). Every M0–M4 test is unchanged in purpose; existing
test files were touched only for owner parameters or to run as the fixed test user (§5).

## 2. What was built

**Authentication and sessions (ADR 0031).** FastAPI owns identity.
* Endpoints: `/auth/register`, `/login`, `/logout`, `/me`, `/password`, `/sessions`,
  `/sessions/others` and `/options`.
* Accounts use Argon2id and one email normalisation. Sessions are opaque, stored as
  hashes only, with 7 days sliding and 30 days absolute expiry.
* Session fixation is prevented (new session at every login, the presented one
  revoked); a password change revokes all sessions.
* Login errors are uniform and take uniform time. Throttling uses bounded memory, per
  account and per trusted IP.
* Explicit CSRF: a per-session token, derived by the API, checked on every non-GET
  request. The login and registration forms use a double-submit token, checked before
  the API is called.
* The `nexus-admin` CLI creates users, sets passwords and lists users.
* The web layer keeps the session token in an HttpOnly cookie (`Secure` and `__Host-`
  in production) and forwards the CSRF value each page submitted.

**Isolation (ADR 0032).** `owner_id` is a required keyword in every request-scoped
repository function and is filtered in SQL. Covered:
* documents, with dedup per owner;
* ingestion and recovery;
* search and the HNSW vector query;
* conversations, history and RAG;
* agent runs, traces and the three tools (`execute(..., owner_id=)`, never from the
  model);
* extraction;
* citations: snapshots and page access;
* `/llm/status`.

Admission re-checks ownership under the budget lock.

**MCP (ADR 0033).**
* External clients: `NEXUS_MCP_USER` is required; a missing or unknown user exits with
  status 2 before serving.
* The API's child runs in delegated mode and takes the owner per call from `_meta`. The
  tool schemas and their pinned hashes are unchanged.
* The trusted-local-operator boundary is documented in the README and the ADR.

**Budgets (ADR 0032).** Every reservation is checked against the global day and the
user's $0.50 day in **one** locked transaction. Ledger rows carry `user_id`. Evaluation
rows stay unowned: they count globally, and their own cap is unchanged.

**Existing data (ADR 0034).** Migration `0007`:
* gives existing data to a bootstrap owner with **no password**;
* verifies row counts and that no row is left without an owner;
* enforces NOT NULL and the foreign keys;
* makes dedup unique per owner.

Rehearsed on a copy of the dev database: nothing lost.

**Workspace UI (ADR 0035).**
* Sign-in and sign-up pages, and one shell with navigation and an account menu (account,
  status, sign out).
* An overview dashboard, and an account page (sessions, password change, sign out of
  other sessions).
* Shared components: Field, Alert, EmptyState, Skeleton, PageHeader, Disclosure.
* Loading, error, not-found and empty states; a phone menu; per-user and shared budget
  meters in chat and on the status page.
* No new runtime dependency.

**Browser tests.** Playwright and axe (dev dependencies only) run against the scripted
demo API and a throwaway `nexus_e2e` database, locally via `make e2e` and in a new CI
job.

## 3. Deviations from the plan (all recorded in the plan or ADRs)

| Item | Plan | Implemented | Why |
|---|---|---|---|
| Registration of a taken email | "Answers like a success" | Generic refusal, throttled per IP; sign-up closed in production by default | Without email verification a fake success cannot hide an existing account (the person could not sign in). Login enumeration is prevented as planned |
| Client IP for throttling | Next.js states it from its own `X-Forwarded-For` entry | Forwarded only with `TRUSTED_PROXY_HOPS` ≥ 1; default: no IP, so only the per-account limit applies | Spike S2: Next.js keeps a client-supplied `X-Forwarded-For`, so the header is spoofable without a trusted proxy |
| Search and CSRF | All state-changing requests forward the submitted token | Search (a read exposed as POST) uses the token from `/auth/me` on GET navigation | Search changes nothing; a forged navigation only shows results to the victim (ADR 0031) |
| MCP resources in delegated mode | Scoped like tools | Not served | The API's agent uses only tools; nothing to scope |
| `/status` | Footer link | Behind sign-in | `/llm/status` now reports the user's own spend; health probes stay public |

## 4. Confirmed defects found and fixed during M5

| # | Severity | Defect | How found | Fix | Regression test |
|---|---|---|---|---|---|
| F1 | **High** | `require_user` cached the principal on `request.state`. The ASGI test stack shares that dict across requests, so after logout or a password change the old principal was still accepted. Uvicorn copies the state per request, but relying on that is unsafe | `test_register_me_and_logout` (failed: 200 instead of 401) | No caching; FastAPI already evaluates the dependency once per request | `test_auth.py` (logout, password change, sign out others) |
| F2 | High (design) | `documents.sha256` was globally unique: uploading another user's file would have returned their document | Plan review (§0) | Unique per `(owner_id, sha256)` in migration 0007 | `test_dedup_never_returns_another_users_document` |
| F3 | Medium | Menus built on `<summary>` were exposed to assistive technology as generic elements, not buttons | Playwright (role query failed) | `Disclosure` component: `<button aria-expanded>`, Escape closes and returns focus | keyboard and mobile e2e tests |
| F4 | Medium | Account page crashed: a Server Component read properties off an object exported from a client module | Playwright + server log | Named exports | e2e password-change and account tests |
| F5 | Medium (WCAG 2.5.3) | Account button's accessible name did not contain its visible text | axe `label-content-name-mismatch` | Name starts with the visible email | axe on every page |
| F6 | Medium (WCAG 1.4.1) | Links in running text distinguished by colour only | axe `link-in-text-block` | Underlined | axe |
| F7 | Low (pre-existing since M1) | `aria-label` on plain `div` loading skeletons (not permitted) | axe `aria-prohibited-attr` | `role="status"` | axe |
| F9 | Medium (WCAG 1.4.10) | `/account` scrolled sideways on phones (511 px at 412 px wide): long user-agent strings did not truncate inside grid and flex items | Playwright reflow check | `min-w-0` on the cards, truncating session rows | mobile and 320 px reflow tests |
| F8 | Low (tests) | The migration round-trip test drops `users`, so later tests lost the seeded test user (and one run busy-looped until killed) | Full integration run | Re-seed before each test | whole suite |

## 5. How the existing tests were kept

Most tests check features, not sign-in, so they run as one fixed test user through
FastAPI's `dependency_overrides[require_user]`. The override is applied in the shared
harnesses (`client_for`, `make_serve`), and the user's row is seeded with the test
database. Every handler still receives a principal and every query is still
owner-scoped. These files never use the override:
* `test_auth.py`: real sessions, CSRF and the route inventory;
* `test_isolation.py`: two real users;
* `test_budgets.py`;
* `test_migration_0007.py`;
* `test_mcp_access.py`;
* the browser tests.

Mutation check: removing the owner filter from the vector query or from `read_pages`
makes three isolation tests fail (restored afterwards).

## 6. Accessibility (WCAG 2.2 AA target)

**Automated (Playwright):**
* axe with the WCAG 2.0/2.1/2.2 A and AA rule sets on sign-in, sign-up, overview,
  documents, search (empty and with results), chat, a conversation, account and status,
  plus a phone viewport. No serious or critical violation;
* keyboard: skip link, opening the account menu and following its link, sign-in by
  keyboard only;
* reflow without horizontal scrolling at a 412 px phone viewport and at 320 CSS px
  (1.4.10).

**Checked manually by inspection of the code and styles (no assistive technology):**

| Criterion | Result |
|---|---|
| 1.4.3 Contrast | Text tokens ≥ 4.5:1 on canvas and surfaces (ratios documented in `globals.css`); placeholder text uses `muted/70`, which is below 4.5:1, but placeholders never carry essential information (every field has a label) |
| 2.4.7 / 2.4.11 Focus visible, not obscured | Global `:focus-visible` outline (2 px accent). The sticky header is 56 px, and scrolled-to focus targets are not hidden behind it in the tested flows |
| 2.4.3 Focus order, 3.2.x Predictable | DOM order equals visual order; menus open only on activation; focus moves to the error heading after a failure and to the email field on sign-in |
| 2.5.8 Target size (minimum) | Buttons ≥ 32 px high; the small text actions ("Delete", "Key facts") are about 24 px high with spacing, which is at the minimum |
| 2.3.3 / motion | `prefers-reduced-motion` disables transitions and animations (skeleton pulse) |
| 3.3.1 / 3.3.2 Errors and labels | Every input has a visible label; hints and errors are linked with `aria-describedby`; server errors are shown in an Alert with `role="alert"` |
| 4.1.3 Status messages | Upload, sign-out-others and sessions messages use `aria-live="polite"`; Next.js's route announcer announces navigation |

**Added in the audit (automated):** forced-colors emulation (buttons keep an edge, the
current page is underlined, the selected answer mode is outlined, meters keep a bar),
200 % zoom as a 640 px desktop viewport, and WCAG 1.4.12 text-spacing overrides on every
page (§9).

**Cannot be verified manually in this environment** (headless Linux, no assistive
technology, no Windows):
* screen readers (NVDA, JAWS, VoiceOver, Orca) on any page, in particular the streamed
  chat answer and the research trace;
* real Windows high-contrast themes (only Chromium's forced-colors emulation was used;
  under it, axe's contrast rule measures the emulated system palette, so contrast in
  forced colors is the theme's and was not judged);
* real browser zoom to 200 % and 400 % (emulated by viewport width), and text-only zoom;
* speech input, switch access and screen magnifiers;
* cognitive review of wording and error messages by users.

## 7. Acceptance verification

| Check | Command | Result |
|---|---|---|
| Backend static + unit | `make api-check` | 270 passed |
| Security mutation testing | `make security-mutants` | 19/19 killed (audit run); in-repo tool re-verified on M15 and M19 |
| Integration | `make test-integration` | 142 passed |
| Model | `make test-model` | 15 passed |
| Browser | `PLAYWRIGHT_CHANNEL=chrome make e2e` (Playwright starts both servers itself) | 22 passed |
| Web | `make web-check` | pass |
| Spike | see m5-spike.md | done ($0) |

Local runs used the installed Chrome (`PLAYWRIGHT_CHANNEL=chrome`), because Playwright
1.65 cannot download Chromium for Ubuntu 20.04. The CI job installs Playwright's
Chromium on Ubuntu 24.04; **it has not run remotely yet** (nothing is pushed).

## 8. Known limitations

**Accepted on 2026-11-29 (audit approval).** These are deliberate and documented, not
open defects:
1. Streams and agent runs already in progress finish after a logout or password change;
   every new request is checked.
2. Login throttling is in memory, per process, and resets on restart; per-IP limits need
   a trusted proxy (`TRUSTED_PROXY_HOPS`).
3. Registration cannot hide that an email is taken (no email verification); it is
   throttled and closed in production by default.
4. `/llm/status` shows the instance's aggregate spend and activity to signed-in users.
5. MCP's per-user scope is not a boundary against whoever runs the server locally.
6. No MFA, no email verification, no password reset by email (the CLI resets).
7. Accessibility not verifiable here: screen readers, real Windows high-contrast themes,
   real 200–400 % and text-only zoom, speech and switch input, user review of wording.
8. Not deployable on the public internet yet: HTTPS, containers and shared
   multi-process limits are M6.

The developer tool used for the audit's mutation testing is kept in the repository:
`apps/api/scripts/security_mutants.py` (`make security-mutants`).

Details of the items above and the remaining ones:

* No MFA, email verification or password reset by email (the CLI resets). Registration
  cannot hide a taken address.
* Login throttling is in memory, per process, and resets on restart. Per-IP throttling
  needs a trusted proxy; a targeted account can be slowed down by failed attempts
  (growing delay, no permanent lockout).
* The global daily budget is shared; each user also has a cap.
* MCP's per-user scope is not a boundary against the local operator (documented).
* Streams and agent runs that are already running finish after a logout or password
  change. They were authorized when they started, are owner-scoped and bounded by the
  run limits; every new request is checked (§9).
* The dev database is still at revision 0006: run `make migrate`, then
  `make admin ARGS="set-password --email owner@localhost"`.
* `actions/upload-artifact@v4` in the new CI job: version not re-checked against the
  latest release.
* Not deployable to the public internet yet (HTTPS, containers, multi-process limits:
  M6).

## 9. Independent audit (2026-11-29)

Adversarial review of the whole M5 implementation, without assuming the passing tests
proved anything. Every confirmed defect was reproduced first (on the old build or code),
fixed, and given a regression test. No paid calls; destructive tests used the throwaway
`nexus_test`, `nexus_test_m7` and `nexus_e2e` databases. The dev database was never
written (still revision 0006, 9 documents, 7 conversations).

### Findings

| # | Severity | Finding | Reproduction | Fix | Regression test |
|---|---|---|---|---|---|
| A1 | **High** | Login throttling could be outrun: the check and the failure count were separated by the awaited Argon2 verification, so concurrent guesses all passed the check | 20 parallel wrong logins against a limit of 5: **20 verified, 0 throttled** | Each attempt is counted before the verification (no await between check and count) and taken back on success; same for password change and sign-up | `test_parallel_guesses_cannot_outrun_the_throttle` (5 × 401, 15 × 429), `test_a_successful_login_does_not_use_up_the_allowance` |
| A2 | **High** | Open redirect after sign-in: `safeNext` checked prefixes only; `next=/\t/evil.example` passed, and the browser, which strips tabs, followed `//evil.example` | Playwright on the old build: the page left the site (`chrome-error://` because the domain does not resolve) | Reject control characters, whitespace and backslashes; parse against a fixed origin and require it | `no next URL redirects off-site` (7 payloads; failed on the old build) |
| A3 | Medium | Logout did not remove the `__Host-` session cookie: a deletion without `Secure` is ignored by the browser (the session itself was revoked server-side, so the leftover token was dead) | Cookie jar after sign-out still held `__Host-nexus_session` | Expire with the same attributes (`Secure`, `Path=/`, `HttpOnly`, `SameSite`); same for the pre-sign-in CSRF cookie | `signing out removes the session cookie and another user sees only their data` (failed on the old build) |
| A4 | Medium | Upload: a file chosen before hydration was ignored (known limitation, now fixed) | JavaScript delayed 1.5 s, file chosen early: button stayed disabled | A stable ref callback adopts the file the input already holds when it attaches | `a file chosen before the page is interactive is still uploaded` (failed on the old build) |
| A5 | Medium | Without a trusted proxy every sign-up shares one IP key, and registration used the per-account limit (5): five taken emails blocked registration for everyone | Code review, confirmed by test | Registration uses the per-IP window (50) | `test_failed_sign_ups_cannot_block_registration_for_everyone` |
| A6 | Medium (accessibility) | Forced colors: primary buttons had no edge, and the current page, the selected answer mode and the budget meters were shown by background only | Forced-colors emulation on the old build: no underline on the current page | System-color borders, underline, outline and meter rules under `@media (forced-colors: active)` | `forced colors keep buttons, the current page and the selected mode visible` (failed on the old build) |
| A7 | Low | The plan promised the user id in traces; it was missing | Review | Opaque `user_id` from the request context (never the email) | `test_traces_carry_the_opaque_user_id_never_the_email` |
| A8 | Low (test gap) | Removing the absolute session lifetime check went unnoticed | Mutation M19 survived | No code change needed | `test_the_absolute_lifetime_ends_a_session_that_is_still_sliding` |
| A9 | Low (test gap) | Removing the router-level default-deny guard went unnoticed (handlers also take the user) | Mutation M16 survived | Structural test | `test_every_non_public_router_sits_behind_the_session_guard` |
| A10 | Low (test gap) | Defence-in-depth owner filters unreachable through the API (`reset_for_reingestion`, `delete_conversation`) were untested | Mutations M03, M10 survived | Repository-layer tests with a foreign owner | `test_repository_ownership.py` |

### Mutation testing (critical security checks)

19 mutants, each removing one check, run against the security suites:

* **First run:** 14 killed; M03, M10, M16 and M19 survived; M07 had a pattern setup
  error.
* **After the tests above:** all 19 killed. Files were verified restored by checksum.

| Mutant | Killed by |
|---|---|
| Document get / dedup lookup / delete / list owner filters | `test_isolation.py` |
| Re-ingestion owner filter, conversation delete owner filter | `test_repository_ownership.py` |
| Vector-search owner filter | `test_search_and_the_vector_query_are_scoped` |
| Conversation get / list owner filters | `test_conversations_history_and_answers_are_scoped` |
| Ownership re-check under the budget lock | `test_admission_rechecks_ownership_under_the_lock` |
| Per-user daily cap | `test_concurrent_admissions_respect_the_users_cap_and_the_global_budget` |
| Agent `list_documents` / `read_pages` owner filters | `test_agent_tools_cannot_reach_another_users_documents` |
| Extraction owner filter | `test_extraction_of_another_users_document_is_a_404_and_sends_nothing` |
| CSRF check | `test_state_changing_requests_need_the_sessions_csrf_token` |
| Router-level guard | `test_every_non_public_router_sits_behind_the_session_guard` |
| MCP external fixed user | `test_resources_read_the_real_library` |
| Session revocation / absolute expiry | `test_register_me_and_logout`, `test_the_absolute_lifetime_ends_…` |

### Reviewed and found sound

* **Authentication:**
  * expiry renews at most once a minute and never past the absolute limit, and a revoked
    session cannot be renewed (the update is filtered on `revoked_at IS NULL`);
  * fixation and revocation behave as designed;
  * validation errors never echo input (the raw `input` is dropped);
  * login is uniform for unknown, password-less, malformed and wrong (tested);
  * session tokens never appear in logs, the browser's JS, `localStorage`,
    `sessionStorage` or the web console (no such use in the code);
  * all routes are covered (route inventory plus the structural test).
* **Concurrency:** a request authorized just before a logout completes, and streams
  already running when the password changes, finish under the same user and owner
  scope; new requests are rejected. Accepted and documented.
* **Isolation:** content hashes (dedup per owner, also under a concurrent two-user race,
  `test_concurrent_identical_uploads_by_two_users_create_one_document_each`), chunks and
  page citations (snapshots only in the owner's conversation), search, background
  ingestion (ids only from owned rows), history, RAG and agent runs, traces,
  extraction, MCP and `/llm/status`.
  * `/llm/status` shows the instance's aggregate spend and active counts to every
    signed-in user. Accepted: aggregate only, needed for the shared-budget meter.
* **Frontend:**
  * authenticated pages are sent `Cache-Control: private, no-cache, no-store`;
  * no `"use cache"`, `unstable_cache` or `revalidate` anywhere, and every API fetch is
    `no-store`;
  * the back button after logout lands on sign-in with no content;
  * a different user in the same tab sees only their library, including after back
    navigation;
  * the cookies are HttpOnly, and the session cookie never reaches client components;
  * the CSRF token is held in page memory only (an XSS could read it, but an XSS could
    already act as the user);
  * streaming cancellation is unchanged (the proxy ties the upstream request to the
    browser request's abort signal).
* **Database and budgets:** migration 0007 (tested and rehearsed), NOT NULL and foreign
  keys, both budgets atomic under concurrency, settlement, cancellation (cost 0
  releases the reservation) and crash recovery (the reservation stays, with the user
  id) unchanged.
* **Product:** loading, empty and error states on every page; keyboard flows; reflow at
  320 px, at 640 px (200 % zoom) and with text spacing; axe on every page.

### Changed files (M5 against `5636415`, uncommitted)

136 files, +7,004 / −385 lines:

| Area | Files |
|---|---|
| `apps/web/src` | 49 |
| `apps/api/src` | 34 |
| `apps/api/tests` | 23 |
| `docs` | 12 |
| `apps/web/e2e` | 6 |
| Config, CI, lockfiles, migration | 12 |

### Proposed commit message

```
feat: add accounts, per-user isolation and an accessible product workspace

- API-owned sessions (opaque, hashed), CSRF tokens, fixation-safe login, throttling
- ownership enforced in services and SQL, per-owner dedup, per-user daily budget
- MCP: fixed user for external clients (fails closed), per-call owner when delegated
- migration 0007 moves existing data to a credential-less bootstrap owner
- workspace UI with sign-in, account page, states, responsive and WCAG 2.2 AA work
- Playwright + axe browser tests in CI; audit fixes with regression tests
```

## 10. Definition of done

- [x] Registration, login, logout, password change and session revocation work in the UI and API; sessions hashed at rest and expiring as configured
- [x] Every API route except the public allowlist requires a session (route inventory)
- [x] Two users cannot reach each other's documents, conversations, runs or usage through the API, the agent tools or MCP (isolation matrix, mutation-checked)
- [x] Dedup is per owner; per-user and global budgets hold together under concurrency
- [x] Existing data survives migration 0007 under a credential-less bootstrap owner, activated with the CLI
- [x] MCP: external mode requires and enforces `NEXUS_MCP_USER` (fails closed); delegated mode requires a per-call owner; schemas unchanged
- [x] Cohesive interface with loading, empty and error states on every route
- [x] Responsive from 320 px; automated WCAG checks pass; manual criteria listed (some not verified, §6)
- [x] Browser suite passes locally; CI job added (not yet run remotely); all M0–M4 tests pass; CI stays offline
- [x] No paid API calls; docs, ADRs 0031–0035, report, learning materials
- [x] Independent audit with mutation testing; all findings fixed with regression tests
- [ ] Final approval; commit
