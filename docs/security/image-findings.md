# Image scan findings: assessment (M6, amendment A.5; revised by the M6 audit)

* Scanner: Trivy 0.69.1 (digest-pinned), HIGH and CRITICAL, 2026-11-30.
* **All four images the deployment runs are scanned in CI** (audit F11: before the audit
  only `nexus-api` and `nexus-web` were): `nexus-api`, `nexus-web`, `nexus-postgres`
  (pgvector 0.8.7 / PostgreSQL 17 plus Debian security updates, no gosu) and
  `nexus-caddy` (Caddy 2.11.9 plus Alpine security updates, since 2026-12-01). CI fails on any HIGH/CRITICAL finding with a fix that is not listed with a
  reason and an expiry date in `.trivyignore` (ours: empty) or
  `deploy/caddy.trivyignore` (2 entries, below).

## Summary

| Image | Fixable HIGH/CRITICAL | Unfixed HIGH/CRITICAL | Notes |
|---|---|---|---|
| nexus-api | **0** | 96 (2 CRITICAL) | Debian 12 packages without a fix |
| nexus-web | **0** | 33 (1 CRITICAL) | Debian 12 packages without a fix |
| nexus-postgres | **0** | 112 (3 CRITICAL) | Debian 12 packages without a fix |
| caddy 2.11.9 | 1, accepted with expiry | 1 | 2.10.2 had **106 fixable** (6 CRITICAL), audit F11 |

How the fixable findings went to zero:
* **Debian security updates:** PAM CVE-2025-6020, zlib CVE-2026-85091 and zstd
  CVE-2026-124851, applied in all three of our images.
* **npm, npx, corepack and yarn removed** from the web runtime (undici and
  brace-expansion inside npm).
* **gosu removed** from the database image, which now starts as the `postgres` user
  (26 Go standard-library findings).
* **Caddy upgraded** from 2.10.2 to 2.11.9.

**Application dependencies:** 0 findings at **any** severity (Trivy lang-pkgs in
`nexus-api` and `nexus-web`).
* **pip-audit:** 0 known vulnerabilities. It covers every installed Python package except
  `nexus-api` itself, checked by comparing the image's `dist-info` against the export.
* **torch `2.15.0+cpu`:** Trivy matches CVEs against the `+cpu` local version. A decoy
  with torch `2.0.0+cpu` reports the same 12 CVEs as `2.0.0`.
* **npm audit:** 0.

## Method

Absence of a patch is not a reason to accept a finding. Each group is judged on whether
its vulnerable code runs in this deployment, with evidence:
* **Mapped libraries:** the shared libraries in `/proc/<pid>/maps` of the running API,
  web and PostgreSQL processes.
* **CVE code paths:** what each CVE needs: a server component, a parser, local
  privileges.
* **Who can reach that path:** only Caddy is public; PostgreSQL accepts connections only
  from the API and `migrate` on an internal network.

**Mitigations that apply to every row:**
* no published ports except Caddy;
* PostgreSQL on an internal network without egress;
* non-root processes with **no Linux capabilities** (Caddy: `NET_BIND_SERVICE` only);
* **no setuid/setgid programs** in our images (audit F8);
* read-only root filesystems (except PostgreSQL's data volume);
* resource limits.

## nexus-api and nexus-web

Mapped in the running API: from the affected packages only `libz` and `libuuid`. The
web process maps none of them (Node.js bundles its own zlib, OpenSSL and ICU).

| Package | CVEs | Images | Assessment |
|---|---|---|---|
| zlib | CVE-2023-45853 (CRITICAL) | both | The overflow is in minizip's `zipOpenNewFileInZip4_64`. The symbol is absent from the image's `libz.so.1`, and no minizip library is present. **Not present** |
| sqlite3 | 6 (1 CRITICAL) | api | Crafted SQL, FTS5 data or session changesets. `_sqlite3` is never imported (not mapped); the API never opens SQLite. **Not reachable** |
| krb5 | 14 HIGH | api | All are in the KDC and `kadmind` servers. Only libraries are installed (linked by the unused `nis` module), and they are not mapped. **Not reachable** |
| util-linux | 3 HIGH | both | `mount` TOCTOU, DOS partition parser, bind-mount options. The setuid bit is removed from `mount`/`umount` (F8), there are no capabilities, and nothing mounts or parses partitions. `libuuid` is mapped but shares only the source package's CVE IDs. **Not reachable** |
| systemd | 1 HIGH | both | systemd-homed privilege escalation. No systemd runs. **Not present at runtime** |
| ncurses | 1 HIGH | both | Crafted terminfo. Not mapped, no terminal UI. **Not reachable** |
| gzip, acl, perl-base | 1 HIGH each | both | Binaries never executed by the application; read-only filesystem. **Not reachable** |

## nexus-postgres

PostgreSQL itself maps `libgssapi_krb5`/`libkrb5`, `libldap`/`liblber`, `libxml2`,
`libsystemd` and `libz`, so being "not loaded" is not the argument here.

| Package | CVEs | Assessment |
|---|---|---|
| krb5 | 14 HIGH | All 14 are KDC and `kadmind` server bugs. PostgreSQL uses the GSSAPI acceptor library only for `gss` authentication or encryption, which is not configured (`scram-sha-256`; `trust` for the local socket). No KDC or kadmind runs. **Not reachable** |
| openldap | CVE-2023-2953 | `ber_memalloc_x` NULL dereference. Used only for `ldap` authentication, which is not configured. **Not reachable** |
| **libxml2** | 7 (1 CRITICAL, several code execution) | **Reachable for anyone who can run SQL, including the least-privilege runtime role.** Re-assessed after role separation (ADR 0040), by test: as `nexus_app`, `'<a/>'::xml`, `xmlparse(...)` and `xpath(...)` all reach libxml2. The `xml` type's input function is not subject to `EXECUTE` privileges, so no grant closes this path. **Least privilege does not contain it either:** memory corruption inside a backend controls the whole database whatever the SQL role. What role separation removed is the *trivial* escalation (`COPY … TO PROGRAM`, server files, DDL, roles), so an attacker now needs **both** an SQL injection (none known; all queries parameterised; ownership mutation-tested) **and** a working libxml2 memory-corruption exploit. Further containment: the database runs as `postgres` with no capabilities, no setuid programs, no egress and only internal connections. **Accepted residual risk**; review with each pgvector/Debian update |
| systemd | 1 HIGH | `libsystemd` is linked for notifications only; the CVE is in systemd-homed, which doesn't run. **Not reachable** |
| sqlite, perl, util-linux, ncurses, zlib, gzip, acl | as above | Same reasoning as for our images. Perl and `Archive::Tar` are never invoked; `libfdisk` is not used. **Not reachable** |

## Caddy 2.11.9 (`deploy/caddy.trivyignore`, expiry 2027-02-28)

Since 2026-12-01 the deployment runs `nexus-caddy`, built from
`deploy/caddy.Dockerfile`: the same digest-pinned base plus `apk upgrade`. That fixed
CVE-2026-124709 (OpenSSL 3.5.9-r0 → 3.5.9-r2, a QUIC memory-leak denial of service; QUIC
was not reachable anyway, since only `443/tcp` is published) before upstream rebuilt
the image. The two exceptions below are in the Caddy binary and are unchanged.

| CVE | Package | Fix | Assessment |
|---|---|---|---|
| CVE-2026-78661 | golang.org/x/net/html (DoS on crafted HTML) | x/net 0.62.0, no Caddy release yet | Only the `templates` and `markdown` handlers parse HTML; neither is configured. **Not reachable** |
| CVE-2026-116587 | go-jose v3 (DoS on crafted RSA JWKs) | none for v3 | Only Caddy's ACME *server* (`acme_server`) parses client-supplied JWKs; it is not configured. **Not reachable** |

## Coverage limits (known uncertainty)

* Trivy does not identify vulnerabilities in the **CPython interpreter** (built from
  source in `python:3.12.16-slim-bookworm`) or the **Node.js binary** (24.22.3). Both
  are the newest patch releases of their lines as of 2026-11-30, checked by hand.
  Dependabot proposes newer base images weekly.
* Reachability is argued from the configuration and the code paths, not from exploit
  attempts. A future configuration change (enabling `gss` or `ldap` authentication,
  Caddy `templates`, using XML in SQL) invalidates the corresponding row.

**Review:** on every base-image update (Dependabot), on Debian point releases, and at
the latest on **2027-02-28** (the Caddy exceptions expire then and fail CI).
