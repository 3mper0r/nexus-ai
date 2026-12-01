"""The bounded agent loop as an explicit LangGraph ``StateGraph`` (ADR 0022, 0023).

    START -> agent --(tool calls, not final)--> tools -> agent ... --> END

Termination is guaranteed by code, not by the prompt:

* **Model calls:** the last allowed call is always made with ``tool_choice: none``, so a
  run makes at most ``max_model_calls`` calls and ends with an answer attempt.
* **Tool calls:** at most ``max_tool_calls`` per run. Calls beyond the limit get a
  "not executed" ``tool_result`` (the API requires one per ``tool_use``) and the next
  call is the final one. Identical repeated calls are answered from the run's memory and
  are not executed again.
* **Money:** before every call, actual spend so far plus the call's worst-case
  reservation must fit the run cap (``run_budget_usd``). Every call also reserves against
  the daily budget in the shared ledger (under the advisory lock). When the next tool
  step would leave no room for a final answer, the next call is the final one.
* **Time:** a soft deadline forces the final answer early; ``asyncio.timeout`` is the
  hard stop. LangGraph's ``recursion_limit`` is a backstop for a routing bug.

Events reach the SSE stream through LangGraph's custom stream writer, in the same task,
so cancelling the consumer cancels the in-flight model call or tool (and closes the HTTP
response to Anthropic).
"""

from __future__ import annotations

import asyncio
import json
import operator
import time
import uuid
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, Protocol, TypedDict, cast

import structlog
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolCall, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from nexus_api.agent.model import AgentModel, ModelTurn
from nexus_api.agent.prompt import FINAL_ANSWER_NOTICE
from nexus_api.agent.tools import (
    TOOL_SCHEMAS,
    ToolExecutor,
    ToolOutcome,
    _Input,
    error_outcome,
    parse_input,
)
from nexus_api.core.background import BackgroundWork
from nexus_api.core.config import Settings
from nexus_api.llm.generator import CitationRef, GenerationError, TextDelta
from nexus_api.llm.pricing import PRICES, TokenUsage, cost_usd, reservation_usd
from nexus_api.observability import NOOP, Observation
from nexus_api.rag.citations import CitationResolver, CitationStream
from nexus_api.rag.context import ContextDocument

logger = structlog.stdlib.get_logger(__name__)

TOOL_SCHEMA_CHARS = len(json.dumps(TOOL_SCHEMAS))
FINAL_ANSWER_RESERVE_SECONDS = 25.0  # soft deadline: leave time for the final answer
MAX_STEP_TEXT_CHARS = 2_000  # visible text kept per intermediate step in the trace

Event = tuple[str, dict[str, Any]]


@dataclass(frozen=True, slots=True)
class AgentLimits:
    max_model_calls: int
    max_tool_calls: int
    max_parallel_tools: int
    timeout_seconds: float
    run_budget_usd: Decimal
    max_tool_result_chars: int
    tool_timeout_seconds: float
    max_output_tokens: int

    @classmethod
    def from_settings(cls, settings: Settings) -> AgentLimits:
        return cls(
            max_model_calls=settings.agent_max_model_calls,
            max_tool_calls=settings.agent_max_tool_calls,
            max_parallel_tools=settings.agent_max_parallel_tools,
            timeout_seconds=settings.agent_timeout_seconds,
            run_budget_usd=Decimal(str(settings.agent_run_budget_usd)),
            max_tool_result_chars=settings.agent_max_tool_result_chars,
            tool_timeout_seconds=settings.agent_tool_timeout_seconds,
            max_output_tokens=settings.agent_max_output_tokens,
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "max_model_calls": self.max_model_calls,
            "max_tool_calls": self.max_tool_calls,
            "max_parallel_tools": self.max_parallel_tools,
            "timeout_seconds": self.timeout_seconds,
            "run_budget_usd": float(self.run_budget_usd),
            "max_tool_result_chars": self.max_tool_result_chars,
        }


@dataclass(slots=True)
class StepRecord:
    """One persisted step. Never contains model reasoning or full passage text."""

    ordinal: int
    kind: str  # "model" | "tool"
    name: str
    status: str  # ok | error | refused | repeated | failed | cancelled
    input: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    usage: TokenUsage | None = None
    cost_usd: Decimal | None = None
    duration_ms: int | None = None


class DailyBudgetExceededError(Exception):
    """The shared daily budget cannot fit the next model call."""


class RunAccounting(Protocol):
    """Ledger and persistence for one run; implemented over PostgreSQL in the service."""

    async def reserve_call(self, reservation: Decimal) -> uuid.UUID:
        """Reserve a model call against the daily budget, or raise
        ``DailyBudgetExceededError``. One short transaction."""
        ...

    async def settle_call(self, usage_id: uuid.UUID, cost: Decimal | None) -> None:
        """Replace the reservation with the actual cost (``None``: keep the reservation)."""
        ...

    async def record_step(self, step: StepRecord, *, model_calls: int, tool_calls: int) -> None: ...


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], operator.add]
    model_calls: int
    tool_calls: int
    final: bool  # the next model call must not use tools
    done: bool
    stop_reason: str | None  # why tool use stopped early (a limit), or None


@dataclass(slots=True)
class RunResult:
    answer: str = ""
    model_stop_reason: str | None = None
    stop_category: str | None = None
    stop_reason: str | None = None  # limit that ended tool use
    grounded: bool | None = None
    model_calls: int = 0
    tool_calls: int = 0
    usage: TokenUsage = field(default_factory=TokenUsage)
    cost_usd: Decimal = Decimal(0)
    model: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)


def _add(a: TokenUsage, b: TokenUsage) -> TokenUsage:
    return TokenUsage(
        input_uncached=a.input_uncached + b.input_uncached,
        cache_creation=a.cache_creation + b.cache_creation,
        cache_read=a.cache_read + b.cache_read,
        output=a.output + b.output,
    )


def _message_chars(messages: Sequence[BaseMessage]) -> int:
    total = 0
    for message in messages:
        content = message.content
        total += len(content) if isinstance(content, str) else len(json.dumps(content))
    return total


def _call_key(name: str, call: _Input) -> str:
    return f"{name}:{json.dumps(call.model_dump(mode='json'), sort_keys=True)}"


class AgentRunner:
    """Executes one run. Create one per question; not reusable."""

    def __init__(
        self,
        *,
        model: AgentModel,
        executor: ToolExecutor,
        owner_id: uuid.UUID,
        accounting: RunAccounting,
        limits: AgentLimits,
        first_usage_id: uuid.UUID,
        trace: Observation = NOOP,
        background: BackgroundWork | None = None,
    ) -> None:
        self._model = model
        # Tracks the graph task while its cancellation cleanup (which records the
        # cancelled steps) runs on, so the run is not reported over before it lands.
        self._background = background
        self._trace = trace  # parent of one generation per model call, one span per tool
        self._executor = executor
        # The run's owner, from the validated session: every tool call is scoped to it.
        # It is never taken from the model's tool arguments (the schemas have no such
        # field, and unknown fields are rejected).
        self._owner_id = owner_id
        self._accounting = accounting
        self._limits = limits
        self._first_usage_id: uuid.UUID | None = first_usage_id
        self._price_model = model.model_name if model.model_name in PRICES else next(iter(PRICES))
        # Every search_result sent in this run, in request order: citation indices
        # refer to this list (verified against the live API in the M3 spike).
        self.evidence: list[ContextDocument] = []
        self.resolver = CitationResolver(self.evidence)
        self.result = RunResult(model=model.model_name)
        self._started = time.monotonic()
        self._ordinal = 0
        self._tool_result_chars = 0
        self._seen: dict[str, int] = {}  # call key -> step ordinal of the first call
        self.inflight_usage_id: uuid.UUID | None = None
        self._current: CitationStream | None = None  # the model turn being streamed
        self._tool_calls_done = 0  # executed tool calls (refused ones excluded)
        self._claimed = 0  # retrieved-text budget granted to tools still running

    @property
    def partial_answer(self) -> str:
        """The final answer if there is one, else the text of the turn in progress."""
        if self.result.answer:
            return self.result.answer
        return self._current.text if self._current is not None else ""

    # --- graph ---------------------------------------------------------------------

    def build(self) -> Any:
        graph = StateGraph(AgentState)
        graph.add_node("agent", self._agent_node)
        graph.add_node("tools", self._tools_node)
        graph.add_edge(START, "agent")
        graph.add_conditional_edges("agent", self._after_agent, {"tools": "tools", END: END})
        graph.add_edge("tools", "agent")
        return graph.compile()

    @staticmethod
    def _after_agent(state: AgentState) -> str:
        if state["done"]:
            return END
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls and not state["final"]:
            return "tools"
        return END

    async def run(self, messages: list[BaseMessage]) -> AsyncGenerator[Event, None]:
        """Yield SSE-ready events. Raises ``TimeoutError`` at the hard deadline and
        ``GenerationError`` on upstream failure. Closing or cancelling the consumer
        cancels the run."""
        initial: AgentState = {
            "messages": messages,
            "model_calls": 0,
            "tool_calls": 0,
            "final": False,
            "done": False,
            "stop_reason": None,
        }
        compiled = self.build()
        recursion_limit = 2 * self._limits.max_model_calls + 4
        queue: asyncio.Queue[Event | BaseException | None] = asyncio.Queue()

        async def drive() -> None:
            stream = compiled.astream(
                initial,
                stream_mode=["custom", "values"],
                config={"recursion_limit": recursion_limit},
            )
            try:
                async with asyncio.timeout(self._limits.timeout_seconds), aclosing(stream):
                    async for mode, payload in stream:
                        if mode == "custom":
                            queue.put_nowait(payload)
                        else:
                            self.result.stop_reason = payload.get("stop_reason")
            except Exception as exc:  # TimeoutError, GenerationError, bugs: re-raised below
                queue.put_nowait(exc)
                return
            queue.put_nowait(None)

        # The graph runs in its own task. The SSE response cancels us through an anyio
        # cancel scope, which re-delivers cancellation at every await; LangGraph's own
        # cleanup (cancelling the running node, which closes the model's HTTP
        # response) would be cut short and the node would leak. Cancelling a separate
        # task lets that cleanup run to completion with plain asyncio semantics.
        task = asyncio.create_task(drive(), name="agent-run")
        try:
            while (item := await queue.get()) is not None:
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            if not task.done():
                task.cancel()
                if self._background is not None:
                    self._background.track(task)

    # --- nodes -----------------------------------------------------------------------

    def _elapsed(self) -> float:
        return time.monotonic() - self._started

    def _next_reservation(self, messages: Sequence[BaseMessage]) -> Decimal:
        return Decimal(
            str(
                reservation_usd(
                    self._price_model,
                    prompt_chars=_message_chars(messages) + TOOL_SCHEMA_CHARS,
                    max_output_tokens=self._limits.max_output_tokens,
                )
            )
        )

    async def _agent_node(self, state: AgentState) -> dict[str, Any]:
        write = get_stream_writer()
        limits = self._limits
        messages = state["messages"]
        calls = state["model_calls"]
        final = state["final"] or calls + 1 >= limits.max_model_calls
        stop_reason = state["stop_reason"]
        if final and stop_reason is None and calls + 1 >= limits.max_model_calls and calls:
            stop_reason = "max_model_calls"

        notice: list[BaseMessage] = []
        if final and not state["final"] and calls:
            # Forced final call (model-call limit): tell the model why tools are gone.
            notice = [HumanMessage(content=FINAL_ANSWER_NOTICE)]
            messages = [*messages, *notice]

        reservation = self._next_reservation(messages)
        if self.result.cost_usd + reservation > limits.run_budget_usd:
            if self._first_usage_id is not None:
                # The call reserved at admission is never made: release it (cost 0).
                await self._accounting.settle_call(self._first_usage_id, Decimal(0))
                self._first_usage_id = None
            return {"done": True, "stop_reason": stop_reason or "run_budget"}
        if self._first_usage_id is not None:  # reserved at admission
            usage_id, self._first_usage_id = self._first_usage_id, None
        else:
            try:
                usage_id = await self._accounting.reserve_call(reservation)
            except DailyBudgetExceededError:
                return {"done": True, "stop_reason": stop_reason or "daily_budget"}

        self._ordinal += 1
        step = self._ordinal
        write(("step", {"step": step, "model_call": calls + 1, "final": final}))
        answer = CitationStream(self.resolver)
        self._current = answer
        turn: ModelTurn | None = None
        started = time.monotonic()
        self.inflight_usage_id = usage_id
        generation = self._trace.generation(
            "claude", model=self._model.model_name, step=step, model_call=calls + 1, final=final
        )
        try:
            async for item in self._model.stream(messages, tool_choice="none" if final else "auto"):
                if isinstance(item, ModelTurn):
                    turn = item
                    continue
                if isinstance(item, TextDelta | CitationRef):
                    for name, data in answer.feed(item):
                        write((name, {**data, "step": step}))
            for name, data in answer.close():
                write((name, {**data, "step": step}))
        except asyncio.CancelledError:
            # Stopped during the call: record it so the trace matches the ledger (the
            # reservation stays, since the usage of a closed stream is unknown).
            self.inflight_usage_id = None
            self.result.model_calls = calls + 1
            generation.content(output=answer.text)
            generation.end("cancelled")
            await asyncio.shield(
                self._accounting.record_step(
                    StepRecord(
                        ordinal=step,
                        kind="model",
                        name="claude",
                        status="cancelled",
                        summary={"final": final, "text": answer.text[:MAX_STEP_TEXT_CHARS]},
                        duration_ms=int((time.monotonic() - started) * 1000),
                    ),
                    model_calls=calls + 1,
                    tool_calls=state["tool_calls"],
                )
            )
            raise
        except GenerationError as exc:
            # A request rejected before streaming is not billed: release its reservation.
            await self._accounting.settle_call(usage_id, None if exc.billed else Decimal(0))
            self.inflight_usage_id = None
            generation.end("failed", error=exc.code)
            await self._accounting.record_step(
                StepRecord(
                    ordinal=step,
                    kind="model",
                    name="claude",
                    status="failed",
                    summary={"error": exc.code, "text": answer.text[:MAX_STEP_TEXT_CHARS]},
                    duration_ms=int((time.monotonic() - started) * 1000),
                ),
                model_calls=calls + 1,
                tool_calls=state["tool_calls"],
            )
            self.result.model_calls = calls + 1
            self.result.answer = answer.text
            raise
        self.inflight_usage_id = None
        if turn is None:  # pragma: no cover - AgentModel contract
            raise GenerationError("llm_unavailable", "The model returned no response.", True)

        cost = Decimal(str(cost_usd(self._price_model, turn.usage)))
        await self._accounting.settle_call(usage_id, cost)
        result = self.result
        result.cost_usd += cost
        result.usage = _add(result.usage, turn.usage)
        result.model_calls = calls + 1
        result.model = turn.model
        tool_calls = [] if final else list(turn.message.tool_calls)
        generation.usage(turn.usage, cost)
        generation.update(
            stop_reason=turn.stop_reason,
            stop_category=turn.stop_category,
            tool_calls=len(tool_calls),
            tools=[str(c["name"])[:64] for c in tool_calls],
        )
        generation.content(output=answer.text)
        generation.end("ok")
        await self._accounting.record_step(
            StepRecord(
                ordinal=step,
                kind="model",
                name="claude",
                status="ok",
                summary={
                    "stop_reason": turn.stop_reason,
                    "tool_calls": len(tool_calls),
                    "final": final,
                    # Visible text only (never thinking): a short note before tool calls.
                    "text": answer.text[:MAX_STEP_TEXT_CHARS] if tool_calls else "",
                },
                usage=turn.usage,
                cost_usd=cost,
                duration_ms=int((time.monotonic() - started) * 1000),
            ),
            model_calls=calls + 1,
            tool_calls=state["tool_calls"],
        )
        if not tool_calls:
            result.answer = answer.text
            result.model_stop_reason = turn.stop_reason
            result.stop_category = turn.stop_category
            result.grounded = bool(answer.cited)
        return {
            "messages": [*notice, turn.message],
            "model_calls": calls + 1,
            "final": final,
            "done": not tool_calls,
            "stop_reason": stop_reason,
        }

    async def _tools_node(self, state: AgentState) -> dict[str, Any]:
        write = get_stream_writer()
        limits = self._limits
        last = state["messages"][-1]
        assert isinstance(last, AIMessage)  # noqa: S101 - guaranteed by _after_agent
        calls = list(last.tool_calls)
        executed_before = state["tool_calls"]
        stop_reason = state["stop_reason"]
        final = False

        allowed = max(0, limits.max_tool_calls - executed_before)
        soft_deadline = self._soft_deadline()
        if self._elapsed() + limits.tool_timeout_seconds > soft_deadline:
            allowed, stop_reason = 0, stop_reason or "time_limit"
        if len(calls) > allowed:
            final = True
            stop_reason = stop_reason or "max_tool_calls"

        plans: list[tuple[int, ToolCall, _Input | ToolOutcome | None]] = []
        for position, call in enumerate(calls):
            self._ordinal += 1
            if position >= allowed:
                plans.append((self._ordinal, call, None))
            else:
                plans.append((self._ordinal, call, parse_input(call["name"], call["args"])))

        semaphore = asyncio.Semaphore(limits.max_parallel_tools)

        async def run_one(
            ordinal: int, call: ToolCall, parsed: _Input | ToolOutcome | None
        ) -> tuple[ToolOutcome, StepRecord]:
            name = str(call["name"])
            # Only validated input is shown (live and in the stored trace); raw model
            # arguments are untrusted and unbounded (audit A5).
            shown = parsed.model_dump(mode="json") if isinstance(parsed, _Input) else {}
            write(("tool_call", {"step": ordinal, "id": call["id"], "name": name, "input": shown}))
            started = time.monotonic()
            # Model-chosen names of invalid calls are untrusted text: not a span name.
            span = self._trace.child(
                f"tool.{name}" if isinstance(parsed, _Input) else "tool.invalid",
                kind="tool",
                step=ordinal,
            )
            span.content(input=shown)
            if parsed is None:
                outcome = error_outcome(
                    "not executed: the tool-call limit for this question has been reached",
                    "limit_reached",
                )
                status = "refused"
                validated: dict[str, Any] = {}
            elif isinstance(parsed, ToolOutcome):
                outcome, status, validated = parsed, "error", {}
            else:
                validated = parsed.model_dump(mode="json")
                key = _call_key(name, parsed)
                if key in self._seen:
                    outcome = ToolOutcome(
                        content=(
                            f"Already called with the same arguments (step {self._seen[key]}); "
                            "the result is unchanged and shown above."
                        ),
                        summary={"repeated_step": self._seen[key]},
                    )
                    status = "repeated"
                else:
                    self._seen[key] = ordinal
                    try:
                        outcome = await self._execute(parsed, semaphore)
                    except asyncio.CancelledError:
                        # Stopped mid-tool: keep a trace of it, then propagate.
                        cancelled = StepRecord(
                            ordinal=ordinal,
                            kind="tool",
                            name=name[:64],
                            status="cancelled",
                            input=validated,
                            duration_ms=int((time.monotonic() - started) * 1000),
                        )
                        span.end("cancelled")
                        await asyncio.shield(self._record_tool_step(cancelled, state))
                        raise
                    status = "error" if outcome.is_error else "ok"
            record = StepRecord(
                ordinal=ordinal,
                kind="tool",
                name=name[:64],
                status=status,
                input=validated,
                summary=outcome.summary,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            write(
                (
                    "tool_result",
                    {
                        "step": ordinal,
                        "id": call["id"],
                        "name": name,
                        "status": status,
                        "summary": outcome.summary,
                    },
                )
            )
            # Summaries hold counts, ids and pages, never passage text (ToolOutcome).
            span.update(**outcome.summary, result_chars=outcome.chars)
            span.end(status)
            # Persisted as each tool finishes (not after the batch), so a run that is
            # stopped mid-batch keeps the steps that completed.
            if status != "refused":
                self._tool_calls_done += 1
            await self._record_tool_step(record, state)
            return outcome, record

        results = await asyncio.gather(*(run_one(*plan) for plan in plans))

        tool_messages: list[BaseMessage] = []
        executed = 0
        for (_, call, _), (outcome, record) in zip(plans, results, strict=True):
            # Evidence order == order of search_result blocks in the next request.
            self.evidence.extend(outcome.evidence)
            if record.status != "refused":
                executed += 1
            tool_messages.append(
                ToolMessage(
                    tool_call_id=call["id"],
                    content=cast("Any", outcome.content),
                    status="error" if outcome.is_error else "success",
                )
            )
        tool_calls = executed_before + executed
        self.result.tool_calls = tool_calls

        messages = [*state["messages"], *tool_messages]
        if self._tool_result_chars >= limits.max_tool_result_chars:
            final, stop_reason = True, stop_reason or "tool_result_budget"
        if tool_calls >= limits.max_tool_calls:
            final, stop_reason = True, stop_reason or "max_tool_calls"
        if self._elapsed() > soft_deadline:
            final, stop_reason = True, stop_reason or "time_limit"
        # Leave money for the final answer: if a further tool step plus a final call
        # might not fit the run cap, make the next call the final one.
        if self.result.cost_usd + 2 * self._next_reservation(messages) > limits.run_budget_usd:
            final, stop_reason = True, stop_reason or "run_budget"
        if final:
            tool_messages.append(HumanMessage(content=FINAL_ANSWER_NOTICE))
        return {
            "messages": tool_messages,
            "tool_calls": tool_calls,
            "final": final,
            "stop_reason": stop_reason,
        }

    def _soft_deadline(self) -> float:
        """When to stop using tools so the final answer fits in the time limit. The
        reserve scales down for short limits, which would otherwise disable tools
        altogether (audit A6)."""
        timeout = self._limits.timeout_seconds
        return timeout - min(FINAL_ANSWER_RESERVE_SECONDS, timeout * 0.25)

    async def _record_tool_step(self, record: StepRecord, state: AgentState) -> None:
        await self._accounting.record_step(
            record, model_calls=state["model_calls"], tool_calls=self._tool_calls_done
        )

    async def _execute(self, call: _Input, semaphore: asyncio.Semaphore) -> ToolOutcome:
        limits = self._limits
        async with semaphore:
            # Claim a share of the retrieved-text budget before running: parallel calls
            # each saw the full remainder and together could exceed it (audit A1).
            remaining = limits.max_tool_result_chars - self._tool_result_chars - self._claimed
            if remaining <= 0:
                return error_outcome(
                    "the tool result budget for this question is used up", "tool_result_budget"
                )
            grant = min(
                remaining, max(1, limits.max_tool_result_chars // limits.max_parallel_tools)
            )
            self._claimed += grant
            try:
                async with asyncio.timeout(limits.tool_timeout_seconds):
                    outcome = await self._executor.execute(
                        call, char_budget=grant, owner_id=self._owner_id
                    )
            except TimeoutError:
                return error_outcome("the tool timed out", "tool_timeout")
            except Exception as exc:  # a broken tool must not end the run
                logger.warning("agent_tool_failed", error_type=type(exc).__name__)
                return error_outcome("the tool failed", "tool_failed")
            finally:
                self._claimed -= grant
            self._tool_result_chars += outcome.chars
        return outcome
