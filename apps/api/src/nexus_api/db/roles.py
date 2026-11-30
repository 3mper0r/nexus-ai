"""Least-privilege database roles (M6 audit F13, ADR 0040).

Three responsibilities, three roles:

* **administrator**: the bootstrap superuser the PostgreSQL image creates
  (``POSTGRES_USER``). Used only inside the database container (backups, restores) and
  by the one-shot ``db-init`` service, which runs :func:`provision`. Never in the API or
  web containers.
* **owner** (``nexus_owner``): owns the application's schema objects and runs the
  migrations (``migrate`` service). No superuser, no role or database creation, no
  replication, no RLS bypass, no role memberships.
* **runtime** (``nexus_app``): what the API connects as. It may read and write rows
  (``SELECT, INSERT, UPDATE, DELETE``) and use sequences, nothing else: it owns
  nothing, cannot create, alter, drop or truncate anything, cannot change roles, and
  cannot read ``alembic_version``.

:func:`provision` is idempotent and runs before every migration. It creates or updates
both roles, takes away role memberships, and restricts the database and the ``public``
schema. It creates pgvector (not a trusted extension, so the administrator must), moves
every application object to the owner (after a restore, objects belong to the
administrator), grants the runtime role its rows, and sets default privileges so tables
that later migrations create are granted automatically.

:func:`runtime_role_problems` is the production startup check (fail closed): the API
refuses to start if its role is any more privileged than that.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

OWNER_ROLE = "nexus_owner"
RUNTIME_ROLE = "nexus_app"
RUNTIME_PRIVILEGES = "SELECT, INSERT, UPDATE, DELETE"
# Built-in roles that grant file, program or monitoring powers to their members.
PRIVILEGED_BUILTIN_ROLES = (
    "pg_execute_server_program",
    "pg_read_server_files",
    "pg_write_server_files",
    "pg_read_all_data",
    "pg_write_all_data",
    "pg_signal_backend",
    "pg_create_subscription",
    "pg_checkpoint",
    "pg_use_reserved_connections",
)
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_MIN_PASSWORD = 16


class RoleConfigurationError(ValueError):
    """Unsafe or invalid role configuration (names, passwords)."""


def _identifier(name: str) -> str:
    if not _IDENTIFIER.match(name):
        raise RoleConfigurationError(f"invalid role or database name: {name!r}")
    return f'"{name}"'


def _password_literal(password: str) -> str:
    if len(password) < _MIN_PASSWORD or "\x00" in password:
        raise RoleConfigurationError(f"role passwords need at least {_MIN_PASSWORD} characters")
    return "'" + password.replace("'", "''") + "'"  # standard_conforming_strings is on


async def provision(
    conn: AsyncConnection,
    *,
    database: str,
    owner_password: str,
    runtime_password: str,
    owner: str = OWNER_ROLE,
    runtime: str = RUNTIME_ROLE,
    restrict_maintenance_databases: bool = True,
) -> None:
    """Create or repair both roles and all grants. ``conn``: the administrator, connected
    to ``database``, in a transaction the caller commits.

    ``restrict_maintenance_databases`` also closes ``postgres`` and ``template1`` to
    PUBLIC (cluster-wide; tests on a shared cluster turn it off)."""
    if owner == runtime or owner_password == runtime_password:
        raise RoleConfigurationError("owner and runtime roles need distinct names and passwords")
    db, own, app = _identifier(database), _identifier(owner), _identifier(runtime)
    # Validate everything before the first statement.
    literals = {own: _password_literal(owner_password), app: _password_literal(runtime_password)}
    attributes = "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT"

    async def run(sql: str) -> None:
        await conn.execute(text(sql))

    for role, literal in literals.items():
        name = role.strip('"')
        exists = (
            await conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": name})
        ).scalar()
        verb = "ALTER" if exists else "CREATE"
        await run(f"{verb} ROLE {role} WITH {attributes} PASSWORD {literal}")
        # No inherited or assumable privileges: drop every membership the role has.
        granted = await conn.execute(
            text(
                "SELECT r.rolname FROM pg_auth_members m "
                "JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member "
                "WHERE u.rolname = :n"
            ),
            {"n": name},
        )
        for (parent,) in granted.all():
            await run(f'REVOKE "{parent}" FROM {role}')

    # Database: only these two roles may connect; nobody gets TEMP or CREATE.
    await run(f"REVOKE ALL ON DATABASE {db} FROM PUBLIC")
    if restrict_maintenance_databases:
        # PostgreSQL lets every role connect to these and create temporary tables in
        # "postgres" (audit R1). Only the administrator needs them.
        for other in ("postgres", "template1"):
            if other != database:
                await run(f'REVOKE ALL ON DATABASE "{other}" FROM PUBLIC')
    await run(f"REVOKE ALL ON DATABASE {db} FROM {app}")
    await run(f"GRANT CONNECT ON DATABASE {db} TO {own}, {app}")
    # Schema: the owner creates objects, the runtime role only uses them.
    await run("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    await run(f"REVOKE ALL ON SCHEMA public FROM {app}")
    await run(f"GRANT USAGE, CREATE ON SCHEMA public TO {own}")
    await run(f"GRANT USAGE ON SCHEMA public TO {app}")
    # pgvector is not a trusted extension: only the administrator can create it. The
    # first migration's CREATE EXTENSION IF NOT EXISTS is then a no-op.
    await run("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")

    # Ownership: every application object belongs to the owner (a restore or an earlier
    # superuser migration leaves them with the administrator). Extension members stay.
    not_extension = (
        "NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass "
        "AND d.objid = c.oid AND d.deptype = 'e')"
    )
    relations = await conn.execute(
        text(
            "SELECT c.relname, c.relkind FROM pg_class c "  # noqa: S608 - constant fragment
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
            f"AND pg_get_userbyid(c.relowner) <> :owner AND {not_extension}"
        ),
        {"owner": owner},
    )
    for relname, relkind in relations.all():
        kind = {"v": "VIEW", "m": "MATERIALIZED VIEW", "f": "FOREIGN TABLE"}.get(relkind, "TABLE")
        await run(f'ALTER {kind} public."{relname}" OWNER TO {own}')
    sequences = await conn.execute(  # sequences not owned by a column (those followed)
        text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "  # noqa: S608
            "WHERE n.nspname = 'public' AND c.relkind = 'S' "
            f"AND pg_get_userbyid(c.relowner) <> :owner AND {not_extension}"
        ),
        {"owner": owner},
    )
    for (relname,) in sequences.all():
        await run(f'ALTER SEQUENCE public."{relname}" OWNER TO {own}')
    functions = await conn.execute(
        text(
            "SELECT p.oid::regprocedure::text FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND pg_get_userbyid(p.proowner) <> :owner "
            "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass "
            "AND d.objid = p.oid AND d.deptype = 'e')"
        ),
        {"owner": owner},
    )
    for (signature,) in functions.all():
        await run(f"ALTER ROUTINE {signature} OWNER TO {own}")

    # Runtime: rows and sequences only; the same for tables future migrations create.
    await run(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {app}")
    await run(f"GRANT {RUNTIME_PRIVILEGES} ON ALL TABLES IN SCHEMA public TO {app}")
    await run(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {app}")
    await run(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {app}")
    await run(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {own} IN SCHEMA public "
        f"GRANT {RUNTIME_PRIVILEGES} ON TABLES TO {app}"
    )
    await run(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {own} IN SCHEMA public "
        f"GRANT USAGE, SELECT ON SEQUENCES TO {app}"
    )
    # Large objects: any role may create them by default, unbounded storage outside the
    # application's tables that the application never uses (audit R2).
    for function in ("lo_create(oid)", "lo_creat(integer)", "lo_from_bytea(oid, bytea)"):
        await run(f"REVOKE EXECUTE ON FUNCTION pg_catalog.{function} FROM PUBLIC")
    await revoke_migration_table(conn, runtime=runtime)


async def revoke_migration_table(conn: AsyncConnection, *, runtime: str = RUNTIME_ROLE) -> None:
    """The runtime role never needs Alembic's version table. Also run by the migration
    environment after migrating, because a fresh install creates the table then (and
    the default privileges would grant it)."""
    app = _identifier(runtime)
    exists = (
        await conn.execute(
            text(
                "SELECT to_regclass('public.alembic_version') IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :n)"
            ),
            {"n": runtime},
        )
    ).scalar()
    if exists:
        await conn.execute(text(f"REVOKE ALL ON TABLE public.alembic_version FROM {app}"))


async def runtime_role_problems(conn: AsyncConnection) -> list[str]:
    """Every way the connected role is more privileged than the runtime role must be.
    Empty: safe. Production startup refuses to run otherwise (fail closed)."""
    problems: list[str] = []
    row = (
        await conn.execute(
            text(
                "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, "
                "rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
        )
    ).one()
    name = row.rolname
    for flag, label in (
        (row.rolsuper, "is a superuser"),
        (row.rolcreaterole, "can create roles"),
        (row.rolcreatedb, "can create databases"),
        (row.rolreplication, "has the replication attribute"),
        (row.rolbypassrls, "bypasses row-level security"),
    ):
        if flag:
            problems.append(f"role {name} {label}")
    memberships = (
        await conn.execute(
            text(
                "SELECT r.rolname FROM pg_roles r WHERE r.rolname <> current_user "
                "AND pg_has_role(current_user, r.oid, 'MEMBER')"
            )
        )
    ).scalars()
    held = sorted(set(memberships))
    if held:
        problems.append(f"role {name} can use or assume other roles: {', '.join(held)}")
    owned = (
        await conn.execute(
            text(
                "SELECT (SELECT count(*) FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relowner = r.oid) "
                "+ (SELECT count(*) FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proowner = r.oid) "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
        )
    ).scalar_one()
    if owned:
        problems.append(f"role {name} owns {owned} application objects (it must own none)")
    privileges = (
        await conn.execute(
            text(
                "SELECT has_database_privilege(current_user, current_database(), 'CREATE'), "
                "has_database_privilege(current_user, current_database(), 'TEMPORARY'), "
                "has_schema_privilege(current_user, 'public', 'CREATE')"
            )
        )
    ).one()
    if privileges[0]:
        problems.append(f"role {name} can create schemas in the database")
    if privileges[1]:
        problems.append(f"role {name} can create temporary tables")
    if privileges[2]:
        problems.append(f"role {name} can create objects in schema public")
    return problems


def _url(user: str, password: str, database: str) -> URL:
    return URL.create(
        "postgresql+asyncpg",
        username=user,
        password=password,
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        database=database,
    )


async def _main() -> int:
    """``db-init``: provision with the administrator credentials from the environment
    (POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB, NEXUS_OWNER_PASSWORD,
    NEXUS_APP_PASSWORD). Prints nothing secret."""
    try:
        admin = os.environ["POSTGRES_USER"]
        admin_password = os.environ["POSTGRES_PASSWORD"]
        database = os.environ["POSTGRES_DB"]
        owner_password = os.environ["NEXUS_OWNER_PASSWORD"]
        runtime_password = os.environ["NEXUS_APP_PASSWORD"]
    except KeyError as missing:
        print(f"db-init: {missing.args[0]} is not set", file=sys.stderr)
        return 2
    if admin in (OWNER_ROLE, RUNTIME_ROLE):
        print(
            "db-init: POSTGRES_USER must be the administrator, not an application role",
            file=sys.stderr,
        )
        return 2
    engine = create_async_engine(_url(admin, admin_password, database))
    try:
        async with engine.begin() as conn:
            await provision(
                conn,
                database=database,
                owner_password=owner_password,
                runtime_password=runtime_password,
            )
    except RoleConfigurationError as exc:
        print(f"db-init: {exc}", file=sys.stderr)
        return 2
    finally:
        await engine.dispose()
    print(f"db-init: roles {OWNER_ROLE} (owner) and {RUNTIME_ROLE} (runtime) provisioned")
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
