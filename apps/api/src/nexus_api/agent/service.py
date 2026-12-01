"""Agent mode: admission, the bounded run, persistence (ADR 0022-0024).

Same two phases as M2's ``ChatService``:

``prepare`` (before the first byte): configuration, readiness, a generation slot
(shared with RAG mode) **and** an agent slot (max concurrent agent runs), the
conversation and its history, and admission. Admission is one transaction under the
budget lock: busy check, daily budget for the first call, user and assistant rows, the
first ledger reservation, and the ``agent_runs`` row. Failures are plain JSON errors.

``stream`` (inside the SSE response): runs the graph **without a database connection
during model calls**; steps, ledger settlements and counters are written in short
transactions between steps. The outcome is recorded at the end, also when the client
disconnects (``cancelled``), the upstream fails (``failed``) or the deadline passes.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import structlog
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.agent import repository as agent_repository
from nexus_api.agent.graph import (
    TOOL_SCHEMA_CHARS,
    AgentLimits,
    AgentRunner,
    RunResult,
    StepRecord,
)
from nexus_api.agent.model import AgentModel
from nexus_api.agent.prompt import AGENT_SYSTEM_PROMPT
from nexus_api.agent.tools import ToolExecutor
from nexus_api.core.background import BackgroundWork
from nexus_api.core.config import Settings
from nexus_api.db.models import AgentRunStatus, MessageStatus
from nexus_api.llm.generator import GenerationError
from nexus_api.llm.pricing import reservation_usd
from nexus_api.observability import DISABLED, NOOP, Observation, Tracing
from nexus_api.rag import repository
from nexus_api.rag.errors import (
    AgentBusyError,
    ChatNotReadyError,
    ConversationBusyAppError,
    ConversationNotFoundError,
    LlmBudgetExceededError,
    LlmBusyError,
    LlmNotConfiguredError,
)
from nexus_api.rag.prompt import history_turns, prompt_chars
from nexus_api.rag.service import GenerationSlots, SseEvent, _seconds_until_utc_midnight

logger = structlog.stdlib.get_logger(__name__)

_CACHE = {"type": "ephemeral"}

# Stop reasons that mean "no money left for an answer" when no answer was produced.
_BUDGET_STOPS = {"run_budget", "daily_budget"}


@dataclass(slots=True)
class PreparedRun:
    conversation_id: uuid.UUID
    owner_id: uuid.UUID  # from the validated session; scopes every tool call (M5)
    user_message_id: uuid.UUID
    message_id: uuid.UUID
    run_id: uuid.UUID
    first_usage_id: uuid.UUID
    messages: list[BaseMessage]
    model: str
    started: bool = False
    released: bool = False
    _slots: list[GenerationSlots] = field(default_factory=list)
    trace: Observation = field(default=NOOP)  # root observation of this run
    # Writes of this run that outlive a cancelled request (a group of the service's).
    work: BackgroundWork = field(default_factory=BackgroundWork)


def build_messages(question: str, history: list[tuple[str, str]]) -> list[BaseMessage]:
    """System prompt (cache breakpoint: tools + system are a stable prefix), earlier
    turns as plain text without tool results, then the question."""
    messages: list[BaseMessage] = [
        SystemMessage(
            content=[{"type": "text", "text": AGENT_SYSTEM_PROMPT, "cache_control": _CACHE}]
        )
    ]
    for q, a in history:
        messages.append(HumanMessage(content=q))
        messages.append(AIMessage(content=a))
    messages.append(HumanMessage(content=question))
    return messages


class AgentService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
        model: AgentModel | None,
        executor: ToolExecutor,
        *,
        generation_slots: GenerationSlots,
        background: BackgroundWork,
        ready: Callable[[], bool],
        tracing: Tracing = DISABLED,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._background = background
        self._tracing = tracing
        self._settings = settings
        self._model = model
        self._executor = executor
        self._generation_slots = generation_slots
        self.slots = GenerationSlots(settings.agent_max_concurrent_runs)
        self._ready = ready
        self.limits = AgentLimits.from_settings(settings)

    @property
    def configured(self) -> bool:
        return self._model is not None

    @property
    def effort(self) -> str:
        return self._settings.agent_effort

    @property
    def tool_backend(self) -> dict[str, object]:
        """Which tool backend runs the agent's tools, and whether it is usable."""
        available = getattr(self._executor, "available", True)
        return {
            "kind": self._settings.agent_tool_backend,
            "available": bool(available),
            "problem": getattr(self._executor, "problem", None) if not available else None,
        }

    # --- phase 1: admission ---------------------------------------------------------

    async def prepare(
        self, conversation_id: uuid.UUID, question: str, *, owner_id: uuid.UUID
    ) -> PreparedRun:
        if self._model is None:
            raise LlmNotConfiguredError(
                "Agent mode needs an Anthropic API key (ANTHROPIC_API_KEY)."
            )
        if not self._ready():
            raise ChatNotReadyError("Chat is starting up.", headers={"Retry-After": "5"})
        if not self.slots.try_acquire():
            raise AgentBusyError(
                f"At most {self.slots.limit} agent runs can run at once. Try again shortly.",
                headers={"Retry-After": "10"},
            )
        if not self._generation_slots.try_acquire():
            self.slots.release()
            raise LlmBusyError(
                "Too many answers are being generated. Try again shortly.",
                headers={"Retry-After": "5"},
            )
        trace = self._tracing.start(
            "agent.answer",
            kind="agent",
            mode="agent",
            conversation_id=str(conversation_id),
            question_chars=len(question),
            tool_backend=self._settings.agent_tool_backend,
            **{f"limit_{k}": v for k, v in self.limits.as_json().items()},
        )
        trace.content(input=question)
        try:
            prepared = await self._prepare(conversation_id, question, owner_id=owner_id)
        except BaseException as exc:
            self.slots.release()
            self._generation_slots.release()
            trace.end_for(exc)
            raise
        prepared._slots = [self.slots, self._generation_slots]
        prepared.trace = trace
        trace.update(run_id=str(prepared.run_id), message_id=str(prepared.message_id))
        return prepared

    async def _prepare(
        self, conversation_id: uuid.UUID, question: str, *, owner_id: uuid.UUID
    ) -> PreparedRun:
        settings = self._settings
        assert self._model is not None  # noqa: S101 - checked in prepare()
        async with self._sessionmaker() as session:
            if (
                await repository.get_conversation(session, conversation_id, owner_id=owner_id)
                is None
            ):
                raise ConversationNotFoundError("Conversation not found.")
            pairs = await repository.completed_pairs(
                session, conversation_id, limit=settings.rag_history_turns
            )
        history = history_turns(pairs, max_turns=settings.rag_history_turns)
        messages = build_messages(question, [(t.question, t.answer) for t in history])
        reservation = Decimal(
            str(
                reservation_usd(
                    self._model.model_name,
                    prompt_chars=prompt_chars(AGENT_SYSTEM_PROMPT, history, question)
                    + TOOL_SCHEMA_CHARS,
                    max_output_tokens=settings.agent_max_output_tokens,
                )
            )
        )
        run_id, first_usage_id = uuid.uuid4(), uuid.uuid4()
        try:
            admitted = await agent_repository.admit_run(
                self._sessionmaker,
                conversation_id=conversation_id,
                owner_id=owner_id,
                question=question,
                model=self._model.model_name,
                run_id=run_id,
                first_usage_id=first_usage_id,
                reservation_usd=reservation,
                budget=repository.Budget.for_user(settings, owner_id),
                limits=self.limits.as_json(),
            )
        except repository.ConversationNotOwnedError as exc:
            raise ConversationNotFoundError("Conversation not found.") from exc
        except repository.ConversationBusyError as exc:
            raise ConversationBusyAppError(
                "An answer is already being generated in this conversation."
            ) from exc
        except repository.BudgetExceededError as exc:
            raise LlmBudgetExceededError(
                exc.message(), headers={"Retry-After": str(_seconds_until_utc_midnight())}
            ) from exc
        return PreparedRun(
            conversation_id=conversation_id,
            owner_id=owner_id,
            user_message_id=admitted.user_message_id,
            message_id=admitted.assistant_message_id,
            run_id=run_id,
            first_usage_id=first_usage_id,
            messages=messages,
            model=self._model.model_name,
            work=self._background.group(),
        )

    def _release(self, prepared: PreparedRun) -> None:
        # Slots are given back once the run's writes have landed, including those that
        # run on after a cancellation: a free slot means the run's rows are final.
        if not prepared.released:
            prepared.released = True
            for slots in prepared._slots:
                prepared.work.after_pending(slots.release)

    async def abandon(self, prepared: PreparedRun) -> None:
        """The stream never started (client gone before the first byte): the first
        call was never made, so its reservation is released (cost 0)."""
        if prepared.started:
            return
        prepared.started = True
        try:
            logger.info("agent_run_abandoned", run_id=str(prepared.run_id))
            await prepared.work.shielded(self._abandon(prepared))
        except Exception:
            logger.exception("agent_abandon_failed", run_id=str(prepared.run_id))
        finally:
            prepared.trace.end("abandoned")
            self._release(prepared)

    async def _abandon(self, prepared: PreparedRun) -> None:
        await repository.settle_usage(self._sessionmaker, prepared.first_usage_id, Decimal(0))
        await repository.finalize_generation(
            self._sessionmaker,
            prepared.message_id,
            repository.GenerationOutcome.cancelled_before_start(prepared.model),
        )
        await agent_repository.finish_run(
            self._sessionmaker, prepared.run_id, status=AgentRunStatus.CANCELLED, stop_reason=None
        )

    # --- phase 2: the run ---------------------------------------------------------------

    async def stream(self, prepared: PreparedRun) -> AsyncGenerator[SseEvent, None]:
        if prepared.started:
            raise RuntimeError("stream() may only be consumed once")
        prepared.started = True
        try:
            yield _event(
                "meta",
                {
                    "mode": "agent",
                    "conversation_id": str(prepared.conversation_id),
                    "user_message_id": str(prepared.user_message_id),
                    "message_id": str(prepared.message_id),
                    "run_id": str(prepared.run_id),
                    "model": prepared.model,
                    "sources": [],
                    "limits": self.limits.as_json(),
                },
            )
            async with aclosing(self._run(prepared)) as events:
                async for event in events:
                    yield event
        finally:
            prepared.trace.end("closed")  # no-op once _finish ended it
            self._release(prepared)

    def _accounting(self, prepared: PreparedRun, runner_ref: list[AgentRunner]) -> Any:
        service = self

        class _Accounting:
            async def reserve_call(self, reservation: Decimal) -> uuid.UUID:
                return await agent_repository.reserve_call(
                    service._sessionmaker,
                    run_id=prepared.run_id,
                    model=prepared.model,
                    reservation_usd=reservation,
                    budget=repository.Budget.for_user(service._settings, prepared.owner_id),
                )

            async def settle_call(self, usage_id: uuid.UUID, cost: Decimal | None) -> None:
                if cost is not None:  # None: unknown usage, the reservation keeps counting
                    await repository.settle_usage(service._sessionmaker, usage_id, cost)

            async def record_step(
                self, step: StepRecord, *, model_calls: int, tool_calls: int
            ) -> None:
                await agent_repository.record_step(
                    service._sessionmaker,
                    prepared.run_id,
                    step,
                    model_calls=model_calls,
                    tool_calls=tool_calls,
                    run_cost=runner_ref[0].result.cost_usd,
                )

        return _Accounting()

    async def _run(self, prepared: PreparedRun) -> AsyncGenerator[SseEvent, None]:
        assert self._model is not None  # noqa: S101 - checked in prepare()
        log = logger.bind(run_id=str(prepared.run_id), message_id=str(prepared.message_id))
        runner_ref: list[AgentRunner] = []
        runner = AgentRunner(
            model=self._model,
            executor=self._executor,
            owner_id=prepared.owner_id,
            accounting=self._accounting(prepared, runner_ref),
            limits=self.limits,
            first_usage_id=prepared.first_usage_id,
            trace=prepared.trace,
            background=prepared.work,
        )
        runner_ref.append(runner)
        started = time.perf_counter()
        try:
            async with aclosing(runner.run(prepared.messages)) as events:
                async for name, data in events:
                    yield _event(name, data)
        except (asyncio.CancelledError, GeneratorExit):
            log.info("agent_run_cancelled", model_calls=runner.result.model_calls)
            await self._finish(
                prepared, runner, MessageStatus.CANCELLED, AgentRunStatus.CANCELLED, started
            )
            raise
        except GenerationError as exc:
            log.warning("agent_run_failed", code=exc.code, detail=exc.detail)
            await self._finish(
                prepared,
                runner,
                MessageStatus.FAILED,
                AgentRunStatus.FAILED,
                started,
                error_code=exc.code,
            )
            yield _error(prepared, exc.code, exc.message, exc.retryable, exc.retry_after)
            return
        except TimeoutError:
            log.warning("agent_run_timeout", model_calls=runner.result.model_calls)
            await self._finish(
                prepared,
                runner,
                MessageStatus.FAILED,
                AgentRunStatus.LIMIT_REACHED,
                started,
                error_code="agent_timeout",
                stop_reason="timeout",
            )
            yield _error(
                prepared, "agent_timeout", "The research took too long and was stopped.", True, None
            )
            return
        except Exception:
            log.exception("agent_run_crashed")
            await self._finish(
                prepared,
                runner,
                MessageStatus.FAILED,
                AgentRunStatus.FAILED,
                started,
                error_code="internal_error",
            )
            yield _error(
                prepared, "internal_error", "The answer could not be generated.", False, None
            )
            return

        result = runner.result
        if not result.answer and result.stop_reason in _BUDGET_STOPS:
            code = (
                "llm_budget_exceeded"
                if result.stop_reason == "daily_budget"
                else "agent_budget_exhausted"
            )
            await self._finish(
                prepared,
                runner,
                MessageStatus.FAILED,
                AgentRunStatus.LIMIT_REACHED,
                started,
                error_code=code,
            )
            yield _error(
                prepared,
                code,
                "The cost limit was reached before an answer could be written.",
                False,
                None,
            )
            return
        status = {
            "max_tokens": MessageStatus.TRUNCATED,
            "refusal": MessageStatus.REFUSED,
        }.get(result.model_stop_reason or "", MessageStatus.COMPLETE)
        run_status = AgentRunStatus.LIMIT_REACHED if result.stop_reason else AgentRunStatus.COMPLETE
        outcome = await self._finish(prepared, runner, status, run_status, started)
        log.info(
            "agent_run_completed",
            status=status,
            stop_reason=result.stop_reason,
            model_calls=result.model_calls,
            tool_calls=result.tool_calls,
            citations=len(runner.resolver.citations),
            dropped_citations=runner.resolver.dropped,
            cost_usd=str(result.cost_usd),
        )
        yield _event(
            "done",
            {
                "message_id": str(prepared.message_id),
                "status": status,
                "grounded": outcome.grounded,
                "stop_reason": result.model_stop_reason,
                "stop_category": result.stop_category,
                "model": result.model,
                "usage": _usage_json(result),
                "cost_usd": float(result.cost_usd),
                "ttft_ms": None,
                "total_ms": outcome.total_ms,
                "agent": {
                    "status": run_status,
                    "stop_reason": result.stop_reason,
                    "model_calls": result.model_calls,
                    "tool_calls": result.tool_calls,
                },
            },
        )

    async def _finish(
        self,
        prepared: PreparedRun,
        runner: AgentRunner,
        status: MessageStatus,
        run_status: AgentRunStatus,
        started: float,
        *,
        error_code: str | None = None,
        stop_reason: str | None = None,
    ) -> repository.GenerationOutcome:
        result = runner.result
        usage = result.usage
        grounded = (
            result.grounded if status in (MessageStatus.COMPLETE, MessageStatus.TRUNCATED) else None
        )
        outcome = repository.GenerationOutcome(
            status=status,
            content=runner.partial_answer,
            citations=[c.as_json() for c in runner.resolver.citations],
            grounded=grounded,
            model=result.model,
            input_tokens=usage.input_uncached,
            cache_creation_tokens=usage.cache_creation,
            cache_read_tokens=usage.cache_read,
            output_tokens=usage.output,
            # Display only: the ledger (one row per call) is authoritative for budgets.
            cost_usd=result.cost_usd,
            stop_reason=result.model_stop_reason,
            stop_category=result.stop_category,
            error_code=error_code,
            ttft_ms=None,
            total_ms=int((time.perf_counter() - started) * 1000),
        )
        trace = prepared.trace
        trace.update(
            run_status=str(run_status),
            stop_reason=stop_reason or result.stop_reason,
            model_stop_reason=result.model_stop_reason,
            model_calls=result.model_calls,
            tool_calls=result.tool_calls,
            grounded=grounded,
            citations=len(outcome.citations),
            dropped_citations=runner.resolver.dropped,
            cost_usd=result.cost_usd,
            total_ms=outcome.total_ms,
            answer_chars=len(outcome.content),
        )
        trace.content(output=outcome.content)
        trace.end(str(status), error=error_code)
        try:
            # Shielded: a second cancellation must not abort the final writes. Under
            # anyio's cancel scope the code after this await may not run; the writes do,
            # tracked so the slots wait for them.
            await prepared.work.shielded(
                self._persist(prepared, outcome, run_status, stop_reason, result)
            )
        except Exception:
            logger.exception("agent_finalize_failed", run_id=str(prepared.run_id))
        return outcome

    async def _persist(
        self,
        prepared: PreparedRun,
        outcome: repository.GenerationOutcome,
        run_status: AgentRunStatus,
        stop_reason: str | None,
        result: RunResult,
    ) -> None:
        await repository.finalize_generation(self._sessionmaker, prepared.message_id, outcome)
        await agent_repository.finish_run(
            self._sessionmaker,
            prepared.run_id,
            status=run_status,
            stop_reason=stop_reason or result.stop_reason,
        )


def _usage_json(result: RunResult) -> dict[str, int]:
    return {
        "input_tokens": result.usage.input_uncached,
        "cache_creation_tokens": result.usage.cache_creation,
        "cache_read_tokens": result.usage.cache_read,
        "output_tokens": result.usage.output,
    }


def _event(name: str, data: dict[str, Any]) -> SseEvent:
    return {"event": name, "data": data}


def _error(
    prepared: PreparedRun, code: str, message: str, retryable: bool, retry_after: int | None
) -> SseEvent:
    return _event(
        "error",
        {
            "message_id": str(prepared.message_id),
            "code": code,
            "message": message,
            "retryable": retryable,
            "retry_after": retry_after,
        },
    )
