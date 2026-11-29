# ADR 0035: One workspace, a small component set, WCAG 2.2 AA with automated and manual checks

* Status: Accepted (M5, 2026-11-29; D9, D11, requirement A6)

## Decision
* **Structure:** route groups `(auth)` (sign-in, sign-up; centred card) and `(app)` (the
  workspace).
  * The `(app)` layout resolves the user once (`/auth/me`, React `cache`) inside
    `<Suspense>`, provides the email and the CSRF token to client components
    (`SessionProvider`), and renders one shell.
  * The shell has a header with the primary navigation and an account menu (account,
    status, sign out), the main region and a footer.
  * Pages: overview (counts, spend against the user's cap, recent items, next steps),
    documents, search, chat, account (sessions, password), status.
* **Components:** Tailwind v4 plus a few of our own: button styles, `Field` (label, hint
  and error wired with `aria-describedby`), `Alert` (role alert or status, request id),
  `EmptyState`, `Skeleton`/`PageSkeleton`, `PageHeader`, and `Disclosure` (a real
  `<button aria-expanded>`: Escape closes and returns focus, outside click and
  navigation close). No UI library and no new runtime dependency.
* **States:**
  * every route has a loading skeleton (`loading.tsx` or `<Suspense>`), an error
    boundary (`error.tsx`, focus moved to its heading, retry), a not-found page that does
    not reveal other accounts' content, and explicit empty states;
  * submit buttons show pending states.
* **Accessibility, WCAG 2.2 AA:**
  * **Automated:** axe (WCAG 2.0/2.1/2.2 A and AA rules) on every page in Playwright;
    keyboard flows (skip link, account menu, keyboard-only sign-in); a mobile viewport
    without horizontal scrolling.
  * **Manual:** the criteria axe cannot decide, listed with their result in the M5
    report.
* **Browser tests:** Playwright and `@axe-core/playwright` (dev dependencies only)
  against the scripted demo backend and a throwaway `<db>_e2e` database. They run
  locally (`make e2e`) and in a CI job; no API key, no paid calls.

## Consequences
* \+ One look and one behaviour across pages; accessibility regressions in the
  automated subset fail CI.
* − axe covers only part of WCAG; the manual list must be repeated for significant UI
  changes.

## Audit amendments (2026-11-29)
* Under `@media (forced-colors: active)`, buttons get a system-colour border, the current
  page is underlined, the selected answer mode is outlined, and meters keep a visible bar
  (A6). Forced-colours contrast is the user's theme and is not judged by axe.
* Automated additionally: 200 % zoom (640 px viewport), WCAG 1.4.12 text spacing, and a
  file chosen before hydration (fixed with a stable ref callback, A4).
