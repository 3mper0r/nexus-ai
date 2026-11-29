"""Global daily budget and per-user daily cap, enforced together and atomically
(M5, ADR 0032), with real PostgreSQL and concurrent admissions."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.core.config import Settings
from nexus_api.db.engine import create_engine, create_sessionmaker
from nexus_api.rag import repository
from tests.integration.harness import clean_chat_tables, fetch_value

pytestmark = pytest.mark.integration


@pytest.fixture
async def sessionmaker(
    migrated_settings: Settings,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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
        f"{user_id.hex[:10]}@budget.test",
    )
    return user_id


async def _conversations(settings: Settings, owner: uuid.UUID, n: int) -> list[uuid.UUID]:
    ids = [uuid.uuid4() for _ in range(n)]
    for conversation_id in ids:
        await fetch_value(
            settings,
            "INSERT INTO conversations (id, owner_id, title) VALUES ($1, $2, 'b')",
            conversation_id,
            owner,
        )
    return ids


def _budget(user: uuid.UUID | None, *, day: str = "1.00", cap: str = "0.50") -> repository.Budget:
    return repository.Budget(
        daily_usd=Decimal(day),
        user_id=user,
        user_daily_usd=Decimal(cap) if user is not None else None,
    )


async def test_concurrent_admissions_respect_the_users_cap_and_the_global_budget(
    migrated_settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    alice, bob = await _user(migrated_settings), await _user(migrated_settings)
    alice_conversations = await _conversations(migrated_settings, alice, 6)
    bob_conversations = await _conversations(migrated_settings, bob, 6)

    async def admit(owner: uuid.UUID, conversation_id: uuid.UUID) -> str:
        try:
            await repository.admit_generation(
                sessionmaker,
                conversation_id=conversation_id,
                owner_id=owner,
                question="Q?",
                model="claude-sonnet-5-5",
                reservation_usd=Decimal("0.20"),
                budget=_budget(owner),
                retrieved=[],
            )
        except repository.BudgetExceededError as exc:
            return exc.scope
        return "admitted"

    outcomes = await asyncio.gather(
        *(admit(alice, c) for c in alice_conversations),
        *(admit(bob, c) for c in bob_conversations),
    )
    alice_out, bob_out = outcomes[:6], outcomes[6:]
    # $0.50 per user: two $0.20 reservations each. $1.00 global: four in total fit.
    assert alice_out.count("admitted") == 2
    assert bob_out.count("admitted") == 2
    assert set(alice_out) | set(bob_out) <= {"admitted", "user", "global"}
    spent = {
        who: await repository.spent_today_standalone(sessionmaker, who) for who in (alice, bob)
    }
    assert spent == {alice: Decimal("0.40"), bob: Decimal("0.40")}
    assert await repository.spent_today_standalone(sessionmaker) == Decimal("0.80")


async def test_the_global_budget_binds_before_any_users_cap(
    migrated_settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    users = [await _user(migrated_settings) for _ in range(3)]
    for user in users[:2]:
        await repository.reserve_usage(
            sessionmaker,
            kind="extract",
            model="claude-sonnet-5-5",
            reservation_usd=Decimal("0.45"),
            budget=_budget(user),
        )
    with pytest.raises(repository.BudgetExceededError) as caught:
        await repository.reserve_usage(
            sessionmaker,
            kind="extract",
            model="claude-sonnet-5-5",
            reservation_usd=Decimal("0.20"),
            budget=_budget(users[2]),
        )
    assert caught.value.scope == "global"
    assert "The daily API budget" in caught.value.message()


async def test_settlement_and_release_reopen_the_users_cap(
    migrated_settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(migrated_settings)
    held = await repository.reserve_usage(
        sessionmaker,
        kind="extract",
        model="claude-sonnet-5-5",
        reservation_usd=Decimal("0.40"),
        budget=_budget(user),
    )
    with pytest.raises(repository.BudgetExceededError) as caught:
        await repository.reserve_usage(
            sessionmaker,
            kind="extract",
            model="claude-sonnet-5-5",
            reservation_usd=Decimal("0.20"),
            budget=_budget(user),
        )
    assert caught.value.scope == "user"
    assert "Your daily API budget ($0.50)" in caught.value.message()
    await repository.settle_usage(sessionmaker, held, Decimal("0.05"))  # actual cost
    await repository.reserve_usage(
        sessionmaker,
        kind="extract",
        model="claude-sonnet-5-5",
        reservation_usd=Decimal("0.20"),
        budget=_budget(user),
    )
    assert await repository.spent_today_standalone(sessionmaker, user) == Decimal("0.25")


async def test_evaluation_spend_counts_globally_but_toward_no_user(
    migrated_settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    user = await _user(migrated_settings)
    await repository.reserve_usage(
        sessionmaker,
        kind="eval",
        model="claude-sonnet-5-5",
        reservation_usd=Decimal("0.60"),
        budget=_budget(None),
    )
    assert await repository.spent_today_standalone(sessionmaker, user) == Decimal(0)
    assert await repository.spent_today_standalone(sessionmaker) == Decimal("0.60")
    # The user's cap is untouched, but the shared day is not.
    with pytest.raises(repository.BudgetExceededError) as caught:
        await repository.reserve_usage(
            sessionmaker,
            kind="extract",
            model="claude-sonnet-5-5",
            reservation_usd=Decimal("0.45"),
            budget=_budget(user),
        )
    assert caught.value.scope == "global"
    eval_owner = await fetch_value(
        migrated_settings, "SELECT user_id FROM llm_usage WHERE kind = 'eval'"
    )
    assert eval_owner is None


async def test_admission_rechecks_ownership_under_the_lock(
    migrated_settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    owner, intruder = await _user(migrated_settings), await _user(migrated_settings)
    [conversation] = await _conversations(migrated_settings, owner, 1)
    with pytest.raises(repository.ConversationNotOwnedError):
        await repository.admit_generation(
            sessionmaker,
            conversation_id=conversation,
            owner_id=intruder,
            question="Q?",
            model="claude-sonnet-5-5",
            reservation_usd=Decimal("0.01"),
            budget=_budget(intruder),
            retrieved=[],
        )
    messages = await fetch_value(migrated_settings, "SELECT count(*) FROM messages")
    assert messages == 0
