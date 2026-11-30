# ADR 0040: Least-privilege database roles: administrator, schema owner, runtime

* Status: Accepted (M6 audit F13, 2026-11-30; implemented before v1.0.0 by decision)

## Context
Until the audit the API connected as the PostgreSQL superuser the image creates. An SQL
injection (none is known; all queries are parameterised) would then have allowed:
* code execution in the database container (`COPY … TO PROGRAM`);
* reading and writing server files;
* creating roles;
* changing the schema.

The audit also found that the API container received every database credential through
its env file.

## Decision
Three responsibilities, three roles, three credentials:

| Role | Who uses it | May | May not |
|---|---|---|---|
| Administrator (`POSTGRES_USER`, superuser) | the `postgres` container (backups, restores via `exec`) and the one-shot `db-init` service | everything | – |
| `nexus_owner` | the `migrate` service | own and change the application schema (`CREATE` on schema `public`) | superuser, create roles or databases, replication, bypass RLS, be a member of any role |
| `nexus_app` | the API (and `nexus-admin` inside it) | `SELECT, INSERT, UPDATE, DELETE` on application tables; `USAGE, SELECT` on sequences; `CONNECT` to the application database; advisory locks | all of the above, plus own anything, create anything (tables, indexes, temporary tables, schemas, functions, extensions, large objects), `TRUNCATE`, read `alembic_version`, connect to `postgres` or `template1`, use server files or programs, assume another role |

* **`db-init`** runs `python -m nexus_api.db.roles` as the administrator before every
  migration. It is idempotent: it creates or repairs both roles (attributes, passwords,
  no memberships), restricts the database (`CONNECT` only for the two roles; no `TEMP`)
  and the maintenance databases, and restricts schema `public`. It also creates
  pgvector (not a trusted extension) and hands every application object to
  `nexus_owner`; after a restore, objects belong to the administrator. Finally it
  grants `nexus_app` its rows and sets **default privileges** so tables that later
  migrations create are granted automatically, and revokes `alembic_version` (the
  migration environment repeats that revoke after migrating, because a fresh install
  creates the table then).
* **Fail closed:** in production the API checks its own role at startup and refuses to
  run if it is a superuser; can create roles or databases; has replication or bypasses
  RLS; can use or assume another role; owns any application object; or may create
  schemas, temporary tables or objects in `public`.
* **Credentials:** `deploy/.env` holds settings only (it is the env file of `migrate`
  and `api`, and `make deploy-up` refuses it if it contains a database credential).
  `deploy/.env.db` (mode 600) holds the three passwords and is read by Compose for
  interpolation only, so each container gets exactly one credential (web and Caddy
  none). The acceptance checks every container's environment by value.
* **Backups and restores** stay with the administrator. Restore uses
  `pg_restore --no-owner --no-privileges`; `db-init` re-establishes ownership and grants
  before migrating.
* **Development is unchanged:** locally the superuser runs everything; the role check
  runs only in production.

## Consequences
* An SQL injection would be limited to rows the application can already read and write.
  No DDL, files, programs, roles or other databases.
* **Not eliminated:** PostgreSQL's XML functions (and the `xml` type's input
  function, which no privilege controls) still parse SQL-supplied input with libxml2,
  whose unfixed CVEs include memory corruption. Code running inside a backend controls
  the whole database regardless of the SQL role. So role separation removes the
  *trivial* escalation, but an XML-parser exploit after an SQL injection remains a
  residual risk (docs/security/image-findings.md).
* **Accepted:** a role can always change its own password in PostgreSQL. An attacker
  with SQL as `nexus_app` could lock the API out (denial of service); `db-init` resets
  the password on the next `make deploy-up`.
* Future migrations that need superuser rights (a new extension) must be done in
  `db-init`, not in a migration.

## Alternatives
* **Keep the superuser:** rejected (F13).
* **One role for migrations and runtime (owner = app):** the runtime role could then
  change the schema.
* **Row-level security on top:** ownership is already enforced in services and SQL
  (ADR 0032); RLS would add a second policy system for one application role.
