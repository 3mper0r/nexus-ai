"""Migration 0007 on a database with pre-M5 data (M5, ADR 0034).

A scratch database is migrated to 0006, filled with every kind of row, then upgraded:
nothing may be lost, everything belongs to one bootstrap owner without credentials,
evaluation spend stays unowned, ownership is enforced afterwards, and dedup becomes
unique per owner. The downgrade restores the 0006 schema with the data.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator

import asyncpg
import pytest
from alembic import command

from nexus_api.core.config import Settings
from tests.integration.conftest import _admin_execute, alembic_config

pytestmark = pytest.mark.integration

COUNTED = (
    "documents",
    "chunks",
    "conversations",
    "messages",
    "agent_runs",
    "agent_steps",
    "llm_usage",
)


@pytest.fixture
def scratch(test_settings: Settings, base_settings: Settings) -> Iterator[Settings]:
    # A disposable suffix: test runs may only migrate *_test databases (migration_guard).
    name = f"{test_settings.postgres_db}_m7_test"
    asyncio.run(
        _admin_execute(
            base_settings,
            f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)',
            f'CREATE DATABASE "{name}"',
        )
    )
    settings = base_settings.model_copy(
        update={"postgres_db": name, "bootstrap_owner_email": "  Owner@LOCALHOST "}
    )
    try:
        yield settings
    finally:
        asyncio.run(_admin_execute(base_settings, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


async def _connect(settings: Settings) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
    )


async def _seed(settings: Settings) -> dict[str, uuid.UUID]:
    ids = {k: uuid.uuid4() for k in ("doc", "conv", "user_msg", "msg", "run", "eval")}
    vector = "[" + ",".join(["0.01"] * 384) + "]"
    conn = await _connect(settings)
    try:
        await conn.execute(
            "INSERT INTO documents (id, filename, sha256, size_bytes, page_count, status, attempts,"
            " embedding_model, chunk_count) VALUES ($1, 'old.pdf', $2, 10, 1, 'ready', 1, 'm', 1)",
            ids["doc"],
            "c" * 64,
        )
        await conn.execute(
            "INSERT INTO chunks (id, document_id, ordinal, page_start, page_end, text, token_count,"
            " embedding) VALUES ($1, $2, 0, 1, 1, 'old text', 2, $3::vector)",
            uuid.uuid4(),
            ids["doc"],
            vector,
        )
        await conn.execute("INSERT INTO conversations (id, title) VALUES ($1, 'old')", ids["conv"])
        for mid, role in ((ids["user_msg"], "user"), (ids["msg"], "assistant")):
            await conn.execute(
                "INSERT INTO messages (id, conversation_id, role, mode, content, status, citations,"
                " retrieved) VALUES ($1, $2, $3, 'agent', 'x', 'complete', '[]', '[]')",
                mid,
                ids["conv"],
                role,
            )
        await conn.execute(
            "INSERT INTO agent_runs (id, conversation_id, message_id, status, limits)"
            " VALUES ($1, $2, $3, 'complete', '{}')",
            ids["run"],
            ids["conv"],
            ids["msg"],
        )
        await conn.execute(
            "INSERT INTO agent_steps (id, run_id, ordinal, kind, name, status, input, summary)"
            " VALUES ($1, $2, 1, 'tool', 'search_documents', 'ok', '{}', '{}')",
            uuid.uuid4(),
            ids["run"],
        )
        await conn.execute(
            "INSERT INTO llm_usage (id, model, reserved_cost_usd, cost_usd, kind)"
            " VALUES ($1, 'm', 0.02, 0.01, 'answer'), ($2, 'm', 0.05, 0.04, 'eval')",
            ids["msg"],
            ids["eval"],
        )
    finally:
        await conn.close()
    return ids


async def _counts(settings: Settings) -> dict[str, int]:
    conn = await _connect(settings)
    try:
        return {t: await conn.fetchval(f"SELECT count(*) FROM {t}") for t in COUNTED}  # noqa: S608
    finally:
        await conn.close()


def test_existing_data_is_kept_and_owned_by_a_credential_less_bootstrap_owner(
    scratch: Settings,
) -> None:
    config = alembic_config(scratch)
    command.upgrade(config, "0006")
    ids = asyncio.run(_seed(scratch))
    before = asyncio.run(_counts(scratch))

    command.upgrade(config, "0007")

    async def check() -> None:
        assert await _counts(scratch) == before, "no row may be lost"
        conn = await _connect(scratch)
        try:
            owners = await conn.fetch("SELECT id, email, password_hash FROM users")
            assert len(owners) == 1
            owner = owners[0]
            assert owner["email"] == "owner@localhost"  # normalised from the setting
            assert owner["password_hash"] is None, "no default credentials"
            assert (
                await conn.fetchval("SELECT owner_id FROM documents WHERE id = $1", ids["doc"])
                == owner["id"]
            )
            assert (
                await conn.fetchval("SELECT owner_id FROM conversations WHERE id = $1", ids["conv"])
                == owner["id"]
            )
            assert (
                await conn.fetchval("SELECT user_id FROM llm_usage WHERE id = $1", ids["msg"])
                == owner["id"]
            )
            assert (
                await conn.fetchval("SELECT user_id FROM llm_usage WHERE id = $1", ids["eval"])
                is None
            ), "evaluation spend belongs to no user"

            # Ownership is enforced from now on.
            with pytest.raises(asyncpg.NotNullViolationError):
                await conn.execute(
                    "INSERT INTO conversations (id, title) VALUES ($1, 'x')", uuid.uuid4()
                )
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                await conn.execute(
                    "INSERT INTO conversations (id, owner_id, title) VALUES ($1, $2, 'x')",
                    uuid.uuid4(),
                    uuid.uuid4(),
                )
            # Dedup per owner: the same bytes for another owner are allowed, for the
            # same owner they are not.
            other = uuid.uuid4()
            await conn.execute("INSERT INTO users (id, email) VALUES ($1, 'b@example.com')", other)
            insert = (
                "INSERT INTO documents (id, owner_id, filename, sha256, size_bytes, page_count,"
                " status, attempts) VALUES ($1, $2, 'dup.pdf', $3, 10, 1, 'failed', 1)"
            )
            await conn.execute(insert, uuid.uuid4(), other, "c" * 64)
            with pytest.raises(asyncpg.UniqueViolationError):
                await conn.execute(insert, uuid.uuid4(), owner["id"], "c" * 64)
            await conn.execute("DELETE FROM documents WHERE owner_id = $1", other)
            await conn.execute("DELETE FROM users WHERE id = $1", other)
        finally:
            await conn.close()

    asyncio.run(check())
    command.downgrade(config, "0006")
    assert asyncio.run(_counts(scratch)) == before, "the downgrade keeps the data"


def test_an_empty_database_gets_no_bootstrap_owner(scratch: Settings) -> None:
    command.upgrade(alembic_config(scratch), "head")

    async def users() -> int:
        conn = await _connect(scratch)
        try:
            return int(await conn.fetchval("SELECT count(*) FROM users"))
        finally:
            await conn.close()

    assert asyncio.run(users()) == 0
