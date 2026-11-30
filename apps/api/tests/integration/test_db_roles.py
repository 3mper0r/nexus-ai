"""Least-privilege database roles (M6 audit F13, ADR 0040).

The roles are provisioned in this session's test database with unique names (roles
are cluster-wide), then dropped. Positive: every application flow works as the runtime
role. Negative: the runtime role cannot change the schema, manage roles or databases,
reach server files or programs, or assume another role. Fail closed: the production
API refuses an over-privileged role.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import asyncpg
import pytest
from pydantic import SecretStr
from sqlalchemy import text

from nexus_api import admin
from nexus_api.core.config import Settings
from nexus_api.core.single_process import ProcessLock
from nexus_api.db.engine import create_engine
from nexus_api.db.roles import provision, runtime_role_problems
from nexus_api.extraction import ExtractedFact, ExtractionOutput, ExtractorReply
from nexus_api.llm.generator import CitationRef
from nexus_api.llm.pricing import TokenUsage
from nexus_api.main import UnsafeDatabaseRoleError, create_app
from tests.conftest import PRODUCTION, ClientFactory
from tests.fakes import (
    HashEmbedder,
    ScriptedAgentModel,
    ScriptedExtractor,
    ScriptedGenerator,
    agent_turn,
    cited_answer,
)
from tests.integration.harness import ask_sse, ingest_pdf, make_serve, new_conversation

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class Roles:
    admin: Settings  # the test cluster's superuser, on the test database
    owner: Settings
    runtime: Settings
    owner_name: str
    runtime_name: str


async def _as(settings: Settings) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
    )


async def _provision(settings: Settings, owner: str, runtime: str, pw_o: str, pw_r: str) -> None:
    engine = create_engine(settings)
    try:
        async with engine.begin() as conn:
            await provision(
                conn,
                database=settings.postgres_db,
                owner=owner,
                runtime=runtime,
                owner_password=pw_o,
                runtime_password=pw_r,
                # Cluster-wide: not on the shared development cluster (verified in the
                # deployed acceptance instead).
                restrict_maintenance_databases=False,
            )
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def roles(migrated_settings: Settings) -> Iterator[Roles]:
    import asyncio

    tag = uuid.uuid4().hex[:8]
    owner, runtime = f"nexus_owner_t{tag}", f"nexus_app_t{tag}"
    pw_owner, pw_runtime = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    # Migrations ran as the superuser: objects belong to it, as after a restore.
    asyncio.run(_provision(migrated_settings, owner, runtime, pw_owner, pw_runtime))
    yield Roles(
        admin=migrated_settings,
        owner=migrated_settings.model_copy(
            update={"postgres_user": owner, "postgres_password": SecretStr(pw_owner)}
        ),
        runtime=migrated_settings.model_copy(
            update={"postgres_user": runtime, "postgres_password": SecretStr(pw_runtime)}
        ),
        owner_name=owner,
        runtime_name=runtime,
    )

    async def drop() -> None:
        conn = await _as(migrated_settings)
        try:
            # Objects go back to the superuser that owned them before this module.
            await conn.execute(f'REASSIGN OWNED BY "{owner}" TO CURRENT_USER')
            for role in (owner, runtime):
                await conn.execute(f'DROP OWNED BY "{role}"')
                await conn.execute(f'DROP ROLE "{role}"')
        finally:
            await conn.close()

    asyncio.run(drop())


async def _scalar(settings: Settings, sql: str, *args: object) -> Any:
    conn = await _as(settings)
    try:
        return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


# --- provisioning -------------------------------------------------------------------------


async def test_provisioning_is_idempotent_and_moves_ownership(roles: Roles) -> None:
    await _provision(
        roles.admin,
        roles.owner_name,
        roles.runtime_name,
        roles.owner.postgres_password.get_secret_value(),
        roles.runtime.postgres_password.get_secret_value(),
    )
    foreign = await _scalar(
        roles.admin,
        "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tableowner <> $1",
        roles.owner_name,
    )
    assert foreign == 0, "every application table belongs to the owner role"
    attrs = await _scalar(
        roles.admin,
        "SELECT bool_or(rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication "
        "OR rolbypassrls) FROM pg_roles WHERE rolname = ANY($1::text[])",
        [roles.owner_name, roles.runtime_name],
    )
    assert attrs is False


async def test_the_runtime_role_passes_the_production_check(roles: Roles) -> None:
    engine = create_engine(roles.runtime)
    try:
        async with engine.connect() as conn:
            assert await runtime_role_problems(conn) == []
    finally:
        await engine.dispose()


# --- positive: everything the application does --------------------------------------------


async def test_every_application_flow_works_as_the_runtime_role(roles: Roles) -> None:
    holder: dict[str, str] = {}

    def agent_script(index: int, messages: list[Any], choice: str) -> list[Any]:
        if index == 0:
            return agent_turn(
                "Searching.",
                tool_calls=[
                    ("search_documents", {"query": "records", "document_ids": None, "top_k": None})
                ],
            )
        return agent_turn(
            "Kept three years.",
            citations=[
                CitationRef(
                    block=0,
                    search_result_index=0,
                    start_block_index=0,
                    end_block_index=1,
                    source=f"nexus://documents/{holder['doc']}",
                )
            ],
        )

    extractor = ScriptedExtractor(
        ExtractorReply(
            output=ExtractionOutput(facts=[ExtractedFact(fact="Three years.", page=1)]),
            usage=TokenUsage(input_uncached=100, output=10),
            stop_reason="end_turn",
            model="claude-sonnet-5-5",
        )
    )
    serve = make_serve(roles.runtime)
    async with serve(
        ScriptedGenerator(cited_answer),
        agent_model=ScriptedAgentModel(agent_script),
        extractor=extractor,
    ) as (_, client):
        # Upload, ingestion with embeddings (vectors), listing.
        doc = holder["doc"] = await ingest_pdf(client, "Customer records are kept three years.")
        assert (await client.get("/api/v1/documents")).status_code == 200
        # Search (pgvector operators and functions).
        hits = await client.post("/api/v1/search", json={"query": "records", "top_k": 3})
        assert hits.status_code == 200
        assert hits.json()["results"]
        # RAG answer: conversation, messages, budget reservation and settlement.
        conversation = await new_conversation(client)
        status, events, _ = await ask_sse(client, conversation, "How long?")
        assert status == 200
        assert events[-1][0] == "done"
        # Agent: run, steps, tool calls through the database executor.
        status, events, _ = await ask_sse(client, conversation, "Research it.", mode="agent")
        assert status == 200
        assert events[-1][0] == "done"
        # Extraction.
        extracted = await client.post(f"/api/v1/documents/{doc}/extract", json={})
        assert extracted.status_code == 200
        # Spend summary, conversations, deletion.
        assert (await client.get(f"/api/v1/conversations/{conversation}")).status_code == 200
        assert (await client.delete(f"/api/v1/conversations/{conversation}")).status_code == 204
        assert (await client.delete(f"/api/v1/documents/{doc}")).status_code == 204
    ledger = await _scalar(roles.admin, "SELECT count(*) FROM llm_usage")
    assert ledger >= 3, "answer, agent and extraction spend recorded by the runtime role"


async def test_authentication_flows_work_as_the_runtime_role(
    roles: Roles, client_for: ClientFactory
) -> None:
    app = create_app(
        roles.runtime.model_copy(update={"registration_enabled": True}), embedder=HashEmbedder()
    )
    email = f"role-{uuid.uuid4().hex[:8]}@example.com"
    async with client_for(app, auth=False) as client:
        registered = await client.post(
            "/api/v1/auth/register", json={"email": email, "password": "runtime role passphrase 1"}
        )
        assert registered.status_code == 201
        session = registered.json()
        headers = {
            "Authorization": f"Bearer {session['session_token']}",
            "X-CSRF-Token": session["csrf_token"],
        }
        assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200
        changed = await client.post(
            "/api/v1/auth/password",
            headers=headers,
            json={
                "current_password": "runtime role passphrase 1",
                "new_password": "another passphrase 22",
            },
        )
        assert changed.status_code in (200, 204)
        login = await client.post(
            "/api/v1/auth/login", json={"email": email, "password": "another passphrase 22"}
        )
        assert login.status_code == 200
        token = login.json()
        headers = {
            "Authorization": f"Bearer {token['session_token']}",
            "X-CSRF-Token": token["csrf_token"],
        }
        assert (await client.get("/api/v1/auth/sessions", headers=headers)).status_code == 200
        assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 204


async def test_admin_cli_and_single_process_lock_work_as_the_runtime_role(
    roles: Roles, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"cli-{uuid.uuid4().hex[:8]}@example.com"
    monkeypatch.setattr("sys.stdin.readline", lambda: "admin cli passphrase 33\n")
    import argparse

    for args in (
        argparse.Namespace(
            command="create-user", email=email, no_password=False, password_stdin=True
        ),
        argparse.Namespace(command="set-password", email=email, password_stdin=True),
        argparse.Namespace(command="list-users"),
    ):
        assert await admin._run(args, roles.runtime) == 0
    assert email in capsys.readouterr().out

    engine = create_engine(roles.runtime)
    try:
        lock = ProcessLock(engine, on_lost=lambda: None)
        await lock.acquire()  # advisory locks need no privileges
        assert lock.held
        await lock.release()
    finally:
        await engine.dispose()


async def test_production_startup_accepts_the_runtime_role(
    roles: Roles, client_for: ClientFactory
) -> None:
    settings = Settings(
        **{
            **PRODUCTION,
            "postgres_db": roles.runtime.postgres_db,
            "postgres_user": roles.runtime.postgres_user,
            "postgres_password": roles.runtime.postgres_password,
        }
    )
    app = create_app(settings, embedder=HashEmbedder())
    async with client_for(app) as client:
        ready = await client.get("/api/v1/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"]["single_process_lock"]["status"] == "up"


# --- negative: what the runtime role must not be able to do -------------------------------

FORBIDDEN = [
    ("create a table", "CREATE TABLE intruder (id int)"),
    ("alter a table", "ALTER TABLE documents ADD COLUMN intruder int"),
    ("drop a table", "DROP TABLE messages"),
    ("truncate a table", "TRUNCATE documents"),
    ("create an index", "CREATE INDEX intruder ON documents (filename)"),
    ("create a temporary table", "CREATE TEMP TABLE intruder (id int)"),
    ("create a schema", "CREATE SCHEMA intruder"),
    (
        "create a function",
        "CREATE FUNCTION public.intruder() RETURNS int LANGUAGE sql AS 'SELECT 1'",
    ),
    ("create an extension", "CREATE EXTENSION IF NOT EXISTS pg_trgm"),
    ("create a role", "CREATE ROLE intruder"),
    ("create a database", "CREATE DATABASE intruder"),
    ("become a superuser", "ALTER ROLE CURRENT_USER SUPERUSER"),
    ("gain role creation", "ALTER ROLE CURRENT_USER CREATEROLE"),
    ("run a program", "COPY documents TO PROGRAM 'id'"),
    ("read a server file", "COPY documents FROM '/etc/passwd'"),
    ("read a file by function", "SELECT pg_read_file('/etc/passwd')"),
    ("import a server file", "SELECT lo_import('/etc/passwd')"),
    ("list a server directory", "SELECT pg_ls_dir('.')"),
    ("change server settings", "ALTER SYSTEM SET log_statement = 'none'"),
    ("load a library", "LOAD 'plpgsql'"),
    ("read the migration table", "SELECT * FROM alembic_version"),
    ("create a large object", "SELECT lo_create(0)"),
    ("create a large object (legacy)", "SELECT lo_creat(-1)"),
    ("write the migration table", "UPDATE alembic_version SET version_num = '0001'"),
]


@pytest.mark.parametrize(("label", "sql"), FORBIDDEN, ids=[f[0] for f in FORBIDDEN])
async def test_the_runtime_role_cannot(roles: Roles, label: str, sql: str) -> None:
    conn = await _as(roles.runtime)
    try:
        with pytest.raises(asyncpg.PostgresError) as caught:
            await conn.execute(sql)
    finally:
        await conn.close()
    # A privilege refusal, not a syntax or missing-object error that would hide one.
    assert (
        caught.value.sqlstate in {"42501", "0LP01"}
        or "permission denied" in str(caught.value)
        or "must be" in str(caught.value)
    ), f"{label}: {caught.value!r}"


@pytest.mark.parametrize("target", ["owner", "admin"])
async def test_the_runtime_role_cannot_assume_a_privileged_role(roles: Roles, target: str) -> None:
    name = roles.owner_name if target == "owner" else roles.admin.postgres_user
    conn = await _as(roles.runtime)
    try:
        for sql in (
            f'SET ROLE "{name}"',
            f'SET SESSION AUTHORIZATION "{name}"',
            f'GRANT "{name}" TO CURRENT_USER',
        ):
            with pytest.raises(asyncpg.PostgresError) as caught:
                await conn.execute(sql)
            assert caught.value.sqlstate == "42501", f"{sql}: {caught.value!r}"
    finally:
        await conn.close()


async def test_the_owner_role_manages_the_schema_but_nothing_else(roles: Roles) -> None:
    conn = await _as(roles.owner)
    try:
        for sql in (
            "CREATE ROLE intruder",
            "CREATE DATABASE intruder",
            "COPY documents TO PROGRAM 'id'",
            "SELECT pg_read_file('/etc/passwd')",
            f'SET ROLE "{roles.admin.postgres_user}"',
            "CREATE EXTENSION IF NOT EXISTS pg_trgm",
        ):
            with pytest.raises(asyncpg.PostgresError) as caught:
                await conn.execute(sql)
            assert caught.value.sqlstate == "42501", f"{sql}: {caught.value!r}"
    finally:
        await conn.close()


# --- future migrations ---------------------------------------------------------------------


async def test_tables_a_later_migration_creates_are_granted_but_not_alterable(roles: Roles) -> None:
    owner = await _as(roles.owner)
    try:
        await owner.execute("CREATE TABLE future_feature (id serial PRIMARY KEY, note text)")
        runtime = await _as(roles.runtime)
        try:
            await runtime.execute("INSERT INTO future_feature (note) VALUES ('ok')")
            assert await runtime.fetchval("SELECT count(*) FROM future_feature") == 1
            with pytest.raises(asyncpg.PostgresError) as caught:
                await runtime.execute("ALTER TABLE future_feature ADD COLUMN x int")
            assert caught.value.sqlstate == "42501"
        finally:
            await runtime.close()
    finally:
        await owner.execute("DROP TABLE future_feature")
        await owner.close()


# --- fail closed ---------------------------------------------------------------------------


async def _problems(settings: Settings) -> list[str]:
    engine = create_engine(settings)
    try:
        async with engine.connect() as conn:
            return await runtime_role_problems(conn)
    finally:
        await engine.dispose()


async def test_over_privileged_roles_are_reported(roles: Roles) -> None:
    assert any("superuser" in p for p in await _problems(roles.admin))
    owner = await _problems(roles.owner)
    assert any("owns" in p for p in owner)
    assert any("create objects in schema public" in p for p in owner)

    admin = await _as(roles.admin)
    try:
        await admin.execute(f'GRANT pg_read_server_files TO "{roles.runtime_name}"')
        await admin.execute(f'GRANT CREATE ON SCHEMA public TO "{roles.runtime_name}"')
        problems = await _problems(roles.runtime)
        assert any("pg_read_server_files" in p for p in problems)
        assert any("create objects in schema public" in p for p in problems)
    finally:
        await admin.execute(f'REVOKE pg_read_server_files FROM "{roles.runtime_name}"')
        await admin.execute(f'REVOKE CREATE ON SCHEMA public FROM "{roles.runtime_name}"')
        await admin.close()
    assert await _problems(roles.runtime) == []


@pytest.mark.parametrize("who", ["owner", "admin"])
async def test_production_refuses_to_start_with_a_privileged_role(
    roles: Roles, who: str, client_for: ClientFactory
) -> None:
    chosen = roles.owner if who == "owner" else roles.admin
    # Only the production switch: the role check runs first in the lifespan.
    app = create_app(chosen.model_copy(update={"app_env": "production"}), embedder=HashEmbedder())
    with pytest.raises(UnsafeDatabaseRoleError, match="unsafe database role"):
        async with client_for(app):
            pass


async def test_runtime_settings_hold_no_admin_or_owner_secret(roles: Roles) -> None:
    """The runtime role's settings carry only its own credential."""
    secrets_held = {roles.runtime.postgres_password.get_secret_value()}
    assert roles.owner.postgres_password.get_secret_value() not in secrets_held
    assert roles.admin.postgres_password.get_secret_value() not in secrets_held
    engine = create_engine(roles.runtime)
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT current_user"))).scalar() == roles.runtime_name
    finally:
        await engine.dispose()
