"""SQL for agent runs (ADR 0024). Every function is one short transaction.

Budget: the same ledger and advisory lock as M2 (``rag/repository.py``). Admission
reserves the run's first model call; every later call reserves its own worst case
(``reserve_call``) before it starts, and its row is settled with the actual cost.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import func

from nexus_api.agent.graph import DailyBudgetExceededError, StepRecord
from nexus_api.db.models import (
    AgentRun,
    AgentRunStatus,
    AgentStep,
    LlmUsage,
    Message,
    MessageRole,
    MessageStatus,
)
from nexus_api.rag.repository import (
    BUDGET_LOCK_KEY,
    Budget,
    BudgetExceededError,
    ConversationBusyError,
    ConversationNotOwnedError,
    check_budget,
    has_streaming_message,
    insert_turn,
    owns_conversation,
    reserve_usage,
)


@dataclass(frozen=True, slots=True)
class AdmittedRun:
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID


async def _lock(session: AsyncSession) -> None:
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": BUDGET_LOCK_KEY})


async def admit_run(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    conversation_id: uuid.UUID,
    owner_id: uuid.UUID,
    question: str,
    model: str,
    run_id: uuid.UUID,
    first_usage_id: uuid.UUID,
    reservation_usd: Decimal,
    budget: Budget,
    limits: dict[str, Any],
) -> AdmittedRun:
    async with sessionmaker() as session, session.begin():
        await _lock(session)
        if not await owns_conversation(session, conversation_id, owner_id):
            raise ConversationNotOwnedError
        if await has_streaming_message(session, conversation_id):
            raise ConversationBusyError
        await check_budget(session, budget, reservation_usd)
        user_id, assistant_id = await insert_turn(session, conversation_id, question, mode="agent")
        session.add(
            Message(
                id=assistant_id,
                conversation_id=conversation_id,
                role=MessageRole.ASSISTANT,
                mode="agent",
                content="",
                status=MessageStatus.STREAMING,
                citations=[],
                retrieved=[],
                model=model,
            )
        )
        session.add(
            LlmUsage(
                id=first_usage_id,
                model=model,
                kind="agent",
                run_id=run_id,
                reserved_cost_usd=reservation_usd,
                user_id=budget.user_id,
            )
        )
        await session.flush()
        session.add(
            AgentRun(
                id=run_id,
                conversation_id=conversation_id,
                message_id=assistant_id,
                status=AgentRunStatus.RUNNING,
                limits=limits,
            )
        )
        return AdmittedRun(user_id, assistant_id)


async def reserve_call(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    run_id: uuid.UUID,
    model: str,
    reservation_usd: Decimal,
    budget: Budget,
) -> uuid.UUID:
    try:
        return await reserve_usage(
            sessionmaker,
            kind="agent",
            model=model,
            reservation_usd=reservation_usd,
            budget=budget,
            run_id=run_id,
        )
    except BudgetExceededError as exc:
        raise DailyBudgetExceededError from exc


async def record_step(
    sessionmaker: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    step: StepRecord,
    *,
    model_calls: int,
    tool_calls: int,
    run_cost: Decimal,
) -> None:
    usage = step.usage
    async with sessionmaker() as session, session.begin():
        session.add(
            AgentStep(
                run_id=run_id,
                ordinal=step.ordinal,
                kind=step.kind,
                name=step.name,
                status=step.status,
                input=step.input,
                summary=step.summary,
                input_tokens=usage.input_uncached if usage else None,
                cache_creation_tokens=usage.cache_creation if usage else None,
                cache_read_tokens=usage.cache_read if usage else None,
                output_tokens=usage.output if usage else None,
                cost_usd=step.cost_usd,
                duration_ms=step.duration_ms,
            )
        )
        await session.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id)
            # Parallel tool steps commit in any order: counters and cost only move up.
            .values(
                model_calls=func.greatest(AgentRun.model_calls, model_calls),
                tool_calls=func.greatest(AgentRun.tool_calls, tool_calls),
                cost_usd=func.greatest(func.coalesce(AgentRun.cost_usd, 0), run_cost),
            )
        )


async def finish_run(
    sessionmaker: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    status: AgentRunStatus,
    stop_reason: str | None,
) -> None:
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.status == AgentRunStatus.RUNNING)
            .values(status=status, stop_reason=stop_reason, completed_at=func.now())
        )


async def runs_for_messages(
    session: AsyncSession, message_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[AgentRun, list[AgentStep]]]:
    if not message_ids:
        return {}
    runs = (
        (await session.execute(select(AgentRun).where(AgentRun.message_id.in_(message_ids))))
        .scalars()
        .all()
    )
    if not runs:
        return {}
    steps = (
        (
            await session.execute(
                select(AgentStep)
                .where(AgentStep.run_id.in_([r.id for r in runs]))
                .order_by(AgentStep.run_id, AgentStep.ordinal)
            )
        )
        .scalars()
        .all()
    )
    by_run: dict[uuid.UUID, list[AgentStep]] = {r.id: [] for r in runs}
    for step in steps:
        by_run[step.run_id].append(step)
    return {r.message_id: (r, by_run[r.id]) for r in runs}
