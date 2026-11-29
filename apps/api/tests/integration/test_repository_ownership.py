"""Ownership at the query layer, independent of the services (M5 audit).

Every owner-scoped repository function is called directly with another user's id: it
must return nothing, change nothing and never touch the owner's rows. This covers
defence-in-depth filters the API cannot reach on its own (for example
``reset_for_reingestion``, which the service calls only after an owner-scoped dedup
lookup), so a removed filter is caught even where the service would mask it.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import numpy as np
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.core.config import Settings
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.db.models import DocumentStatus
from nexus_api.documents import repository as documents
from nexus_api.rag import repository as conversations
from tests.integration.harness import clean_chat_tables, fetch_value

pytestmark = pytest.mark.integration

SHA = "d" * 64


@pytest.fixture
async def sm(migrated_settings: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    await clean_chat_tables(migrated_settings)
    engine = create_engine(migrated_settings)
    try:
        yield create_sessionmaker(engine)
    finally:
        await engine.dispose()
        await clean_chat_tables(migrated_settings)


async def _user(settings: Settings) -> uuid.UUID:
    user_id = uuid.uuid4()
    await fetch_value(
        settings,
        "INSERT INTO users (id, email) VALUES ($1, $2)",
        user_id,
        f"{user_id.hex[:8]}@r.test",
    )
    return user_id


async def _ready_document(settings: Settings, owner: uuid.UUID) -> uuid.UUID:
    document_id = uuid.uuid4()
    await fetch_value(
        settings,
        "INSERT INTO documents (id, owner_id, filename, sha256, size_bytes, page_count, status,"
        " attempts, embedding_model, chunk_count) VALUES ($1, $2, 'a.pdf', $3, 1, 1, 'ready',"
        " 1, 'm', 1)",
        document_id,
        owner,
        SHA,
    )
    vector = "[" + ",".join(["0.05"] * 384) + "]"
    await fetch_value(
        settings,
        "INSERT INTO chunks (id, document_id, ordinal, page_start, page_end, text, token_count,"
        " embedding) VALUES ($1, $2, 0, 1, 1, 'owner text', 2, $3::vector)",
        uuid.uuid4(),
        document_id,
        vector,
    )
    return document_id


async def test_document_queries_never_cross_owners(
    migrated_settings: Settings, sm: async_sessionmaker[AsyncSession]
) -> None:
    owner, intruder = await _user(migrated_settings), await _user(migrated_settings)
    document_id = await _ready_document(migrated_settings, owner)
    async with sm() as session:
        assert await documents.get_document(session, document_id, owner_id=intruder) is None
        assert await documents.get_document_by_sha256(session, SHA, owner_id=intruder) is None
        listed = await documents.list_documents(session, owner_id=intruder, limit=10, cursor=None)
        assert listed.items == []
        reset = await documents.reset_for_reingestion(
            session,
            document_id,
            owner_id=intruder,
            filename="x.pdf",
            from_status=DocumentStatus.READY,
        )
        assert reset is None
        assert await documents.delete_document(session, document_id, owner_id=intruder) is False
        await session.commit()
    async with sm() as session:
        hits = await documents.search_chunks(
            session,
            np.full(384, 0.05, dtype=np.float32),
            owner_id=intruder,
            top_k=5,
            ef_search=40,
            embedding_model="m",
            document_ids=[document_id],
        )
    assert hits == []
    status = await fetch_value(
        migrated_settings, "SELECT status FROM documents WHERE id = $1", document_id
    )
    chunks = await fetch_value(
        migrated_settings, "SELECT count(*) FROM chunks WHERE document_id = $1", document_id
    )
    assert (status, chunks) == ("ready", 1), "the owner's document is untouched"
    async with sm() as session:
        mine = await documents.search_chunks(
            session,
            np.full(384, 0.05, dtype=np.float32),
            owner_id=owner,
            top_k=5,
            ef_search=40,
            embedding_model="m",
        )
    assert [h.document_id for h in mine] == [document_id], "the owner still finds it"


async def test_conversation_queries_never_cross_owners(
    migrated_settings: Settings, sm: async_sessionmaker[AsyncSession]
) -> None:
    owner, intruder = await _user(migrated_settings), await _user(migrated_settings)
    async with sm() as session:
        created = await conversations.create_conversation(session, "mine", owner_id=owner)
        await session.commit()
    async with sm() as session:
        assert await conversations.get_conversation(session, created.id, owner_id=intruder) is None
        assert await conversations.list_conversations(session, owner_id=intruder, limit=10) == []
        assert await conversations.owns_conversation(session, created.id, intruder) is False
        assert await conversations.owns_conversation(session, created.id, owner) is True
        assert (
            await conversations.delete_conversation(session, created.id, owner_id=intruder) is False
        )
        await session.commit()
    remaining = await fetch_value(
        migrated_settings, "SELECT count(*) FROM conversations WHERE id = $1", created.id
    )
    assert remaining == 1
