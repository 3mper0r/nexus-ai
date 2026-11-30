# ADR 0038: Nonce-based CSP with dynamic rendering; Partial Prerendering given up

* Status: Accepted (M6, 2026-11-30; D6 as amended by A.1)

## Context
The plan's fallback was a CSP with `script-src 'unsafe-inline'`, because nonces conflict
with Partial Prerendering (PPR, `cacheComponents`). Amendment A.1 required evaluating
nonce and hash CSP first and not prioritising PPR over XSS protection.

## Evidence (spike, Next.js 16.4.6)
* **Hashes:** infeasible. The inline RSC payload scripts differ per request (2 of 9
  inline scripts on `/login` changed between two loads), so no fixed hash list exists.
* **Nonce with PPR on:** the prerendered shell carries no nonce: 9 of 20 scripts nonced,
  11 CSP violations, the page never hydrated.
* **Nonce with PPR off** (every page dynamic): 18 of 18 scripts nonced, no violations,
  all browser tests pass.

## Decision
* `cacheComponents` (and partial prefetching) are disabled; every page renders
  dynamically.
* `src/proxy.ts` creates a fresh nonce per request (18 random bytes) and sets the policy
  on the request (so Next.js nonces its scripts) and the response:
  `default-src 'self'; script-src 'self' 'nonce-…' 'strict-dynamic';
  style-src-elem 'self' 'nonce-…'; style-src-attr 'unsafe-inline'; img-src 'self'
  data: blob:; font-src 'self'; connect-src 'self'; object-src 'none';
  base-uri 'none'; form-action 'self'; frame-ancestors 'none'`
  (development adds `'unsafe-eval'` for React's tooling).
* Other headers: `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`,
  `Permissions-Policy` (camera, microphone, geolocation, payment, USB off),
  `Cross-Origin-Opener-Policy: same-origin`; Caddy adds HSTS, CORP and removes `Server`;
  `poweredByHeader: false`.

## Consequences
* No inline script runs without the nonce; injected markup cannot execute scripts.
* `style-src-attr 'unsafe-inline'` remains: React renders `style` attributes. Style
  attributes cannot run scripts; the residual risk is CSS-based UI redressing or data
  exfiltration through attribute selectors, which `img-src`/`connect-src 'self'` limit.
* Pages lose the prerendered shell: measured time to first byte stays at about 15 ms
  through Caddy on the test host; the loading skeletons still stream.
* The deployed browser suite asserts a fresh nonce per response and zero CSP violations
  on every page. One accessibility test that injects a user stylesheet runs with
  `bypassCSP` (it simulates a user agent stylesheet, which CSP does not govern).

## Alternatives
* `'unsafe-inline'` scripts with PPR (the original D6): faster shell, no XSS mitigation.
* Hash-based CSP: impossible with per-request inline payloads.

## Amendments (M6 audit, 2026-11-30)
* **The 404 page was still prerendered** (F2): `/_not-found` was static. Its 12 scripts had
  no nonce, so the CSP blocked all of them on every unknown URL and on `notFound()` for
  a missing or foreign document, and the page never hydrated. The root layout now calls
  `await connection()`, so every route, including the 404 page, renders per request. A
  deployed browser test checks that every server-rendered script carries the
  response's nonce on these paths, that there are no violations, and that the page
  hydrates.
* **Verified through the whole chain with the scripted models:**
  * RAG and agent answers stream incrementally;
  * Markdown tables and citations render with zero CSP violations;
  * model-supplied `<script>` stays inert text.
