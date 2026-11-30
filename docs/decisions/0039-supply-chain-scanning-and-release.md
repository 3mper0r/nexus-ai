# ADR 0039: Dependency, image and secret scanning in CI; release gated on audit and green CI

* Status: Accepted (M6, 2026-11-30; D7, D8, D13, amendments A.5, A.8, A.9)

## Decision
* **CI job `audit`:** `pip-audit` on the locked production dependencies (exported with
  `uv export --locked --no-dev`), `npm audit --audit-level=high`, gitleaks over the full
  history (redacted output). pip-audit cannot look up torch's CPU build (`+cpu`, from the
  PyTorch index); the Trivy image scan covers it.
* **CI job `images`:** build both images, Trivy on each (fail on HIGH or CRITICAL with an
  available fix), the backup and restore drill, and the deployed-stack acceptance
  (`deploy/acceptance.sh`: exposure, egress, offline model, fail-closed checks and the
  browser suite through Caddy). No API key, no paid calls.
* **Findings without a fix** (Debian packages) are assessed for applicability in
  `docs/security/image-findings.md` with a review date; `.trivyignore` lists fixable
  findings that do not apply (none at v1.0.0).
* **Pinning:** every GitHub Action by commit SHA; scanner images by digest; Dependabot
  weekly for Actions, uv, npm and Docker base images.
* **No registry push** for v1.0: images are built locally with `make deploy-build`.
* **Release v1.0.0:** versions in `pyproject.toml`, `package.json` and the API; an
  annotated tag only after the independent audit, the commit, the push and green remote
  CI on that commit. A live smoke test with Claude needs separate approval and a fresh
  key.

## Consequences
* A new fixable vulnerability in a base image fails CI until the image is rebuilt or the
  finding is assessed, which is the intended pressure.
* Unfixed OS findings stay visible in the assessment rather than silently ignored.

## Amendments (M6 audit, 2026-11-30)
* **All four deployed images are scanned** (F11). The public Caddy 2.10.2 image had 106
  fixable HIGH/CRITICAL findings and was never scanned. It is now Caddy 2.11.9 with two
  exceptions in `deploy/caddy.trivyignore`, each with a reason and an expiry date (CI
  fails again afterwards). PostgreSQL is `nexus-postgres` (Debian updates, no gosu).
* **Coverage verified rather than assumed:**
  * pip-audit covers every installed package (diff of the image's `dist-info` against
    the export);
  * Trivy matches torch's `+cpu` versions (a decoy `2.0.0+cpu` reports the same 12
    CVEs as `2.0.0`).

  Trivy does not cover the CPython and Node.js binaries themselves; both are pinned to
  the newest patch release and tracked by Dependabot.
* **Reachability is argued from evidence** (libraries mapped by the running processes,
  CVE code paths) in `docs/security/image-findings.md`. The libxml2 findings in
  PostgreSQL are a conditional residual risk for anyone who can run SQL.
* Dependabot also watches `deploy/compose.yaml` (Caddy) and the literal `FROM` lines.
