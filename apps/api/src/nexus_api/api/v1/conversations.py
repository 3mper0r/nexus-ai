"""Conversations and grounded answers (SSE)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sse_starlette import EventSourceResponse, ServerSentEvent
from starlette.types import Receive, Scope, Send

from nexus_api.agent import repository as agent_repository
from nexus_api.api.deps import (
    AgentServiceDep,
    ChatServiceDep,
    CurrentUserDep,
    DbSessionDep,
    ExtractionServiceDep,
    SettingsDep,
    TracingDep,
)
from nexus_api.core.errors import ErrorResponse
from nexus_api.db.models import AgentRun, AgentStep, Conversation, Message
from nexus_api.rag import repository
from nexus_api.rag.errors import ConversationBusyAppError, ConversationNotFoundError

router = APIRouter(tags=["conversations"])

QuestionText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]
TitleText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ConversationCreate(BaseModel):
    title: TitleText | None = None


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    mode: str
    content: str
    status: str
    citations: list[dict[str, Any]]
    grounded: bool | None
    model: str | None
    input_tokens: int | None
    cache_creation_tokens: int | None
    cache_read_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    stop_reason: str | None
    stop_category: str | None
    error_code: str | None
    ttft_ms: int | None
    total_ms: int | None
    created_at: datetime
    agent: AgentRunOut | None = None


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class AskRequest(BaseModel):
    content: QuestionText
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)
    # "rag": one retrieval pass, one model call (M2). "agent": a bounded tool loop (M3);
    # the agent chooses its own searches, so a document scope is not accepted there.
    mode: Literal["rag", "agent"] = "rag"

    @model_validator(mode="after")
    def _agent_has_no_scope(self) -> AskRequest:
        if self.mode == "agent" and self.document_ids:
            raise ValueError("document_ids is not supported in agent mode")
        return self


class AgentStepOut(BaseModel):
    ordinal: int
    kind: str
    name: str
    status: str
    input: dict[str, Any]
    summary: dict[str, Any]
    cost_usd: float | None
    duration_ms: int | None


class AgentRunOut(BaseModel):
    id: uuid.UUID
    status: str
    stop_reason: str | None
    model_calls: int
    tool_calls: int
    cost_usd: float | None
    steps: list[AgentStepOut]


class LlmStatus(BaseModel):
    configured: bool
    ready: bool
    model: str
    effort: str
    max_output_tokens: int
    daily_budget_usd: float
    spent_today_usd: float | None  # None: database unavailable
    remaining_today_usd: float | None
    active_generations: int
    max_concurrent_generations: int
    user: dict[str, Any]  # the signed-in user's own spend against their daily cap (M5)
    agent: dict[str, Any]
    extraction: dict[str, Any]
    tracing: dict[str, Any]
    evaluation: dict[str, Any]


_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorResponse} for code in (404, 409, 422, 429, 503)
}


def _message_out(
    message: Message, run: tuple[AgentRun, list[AgentStep]] | None = None
) -> MessageOut:
    out = MessageOut.model_validate(message)
    out.cost_usd = float(message.cost_usd) if message.cost_usd is not None else None
    if run is not None:
        agent_run, steps = run
        out.agent = AgentRunOut(
            id=agent_run.id,
            status=agent_run.status,
            stop_reason=agent_run.stop_reason,
            model_calls=agent_run.model_calls,
            tool_calls=agent_run.tool_calls,
            cost_usd=float(agent_run.cost_usd) if agent_run.cost_usd is not None else None,
            steps=[
                AgentStepOut(
                    ordinal=s.ordinal,
                    kind=s.kind,
                    name=s.name,
                    status=s.status,
                    input=s.input,
                    summary=s.summary,
                    cost_usd=float(s.cost_usd) if s.cost_usd is not None else None,
                    duration_ms=s.duration_ms,
                )
                for s in steps
            ],
        )
    return out


async def _conversation(
    session: DbSessionDep, conversation_id: uuid.UUID, owner_id: uuid.UUID
) -> Conversation:
    """The owner's conversation, or 404 (also for another user's id, ADR 0032)."""
    conversation = await repository.get_conversation(session, conversation_id, owner_id=owner_id)
    if conversation is None:
        raise ConversationNotFoundError("Conversation not found.")
    return conversation


@router.post(
    "/conversations",
    status_code=status.HTTP_201_CREATED,
    summary="Start a conversation",
    responses=_ERRORS,
)
async def create_conversation(
    body: ConversationCreate, session: DbSessionDep, user: CurrentUserDep
) -> ConversationOut:
    conversation = await repository.create_conversation(session, body.title, owner_id=user.user_id)
    await session.commit()
    return ConversationOut.model_validate(conversation)


@router.get("/conversations", summary="List conversations (most recent first)")
async def list_conversations(
    session: DbSessionDep,
    user: CurrentUserDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ConversationOut]:
    return [
        ConversationOut.model_validate(c)
        for c in await repository.list_conversations(session, owner_id=user.user_id, limit=limit)
    ]


@router.get(
    "/conversations/{conversation_id}",
    summary="A conversation with its messages",
    responses=_ERRORS,
)
async def get_conversation(
    conversation_id: uuid.UUID, session: DbSessionDep, user: CurrentUserDep
) -> ConversationDetail:
    conversation = await _conversation(session, conversation_id, user.user_id)
    messages = await repository.list_messages(session, conversation_id)
    runs = await agent_repository.runs_for_messages(
        session, [m.id for m in messages if m.mode == "agent" and m.role == "assistant"]
    )
    return ConversationDetail(
        **ConversationOut.model_validate(conversation).model_dump(),
        messages=[_message_out(m, runs.get(m.id)) for m in messages],
    )


@router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a conversation and its messages",
    responses=_ERRORS,
)
async def delete_conversation(
    conversation_id: uuid.UUID, session: DbSessionDep, user: CurrentUserDep
) -> None:
    await _conversation(session, conversation_id, user.user_id)
    if await repository.has_streaming_message(session, conversation_id):
        raise ConversationBusyAppError("An answer is still being generated in this conversation.")
    await repository.delete_conversation(session, conversation_id, owner_id=user.user_id)
    await session.commit()


@router.post(
    "/conversations/{conversation_id}/messages",
    summary="Ask a question; the grounded answer streams as Server-Sent Events",
    response_class=EventSourceResponse,
    responses={
        200: {
            "description": "text/event-stream with events meta, delta, citation, done, error",
            "content": {"text/event-stream": {}},
        },
        **_ERRORS,
    },
)
async def ask(
    conversation_id: uuid.UUID,
    body: AskRequest,
    chat: ChatServiceDep,
    agent: AgentServiceDep,
    user: CurrentUserDep,
) -> EventSourceResponse:
    # Admission happens here, before the response starts: errors are plain JSON.
    # The owner is the session's user: it scopes history, retrieval, tools and budget.
    if body.mode == "agent":
        run = await agent.prepare(conversation_id, body.content, owner_id=user.user_id)
        return answer_response(agent, run)
    prepared = await chat.prepare(
        conversation_id, body.content, body.document_ids, owner_id=user.user_id
    )
    return answer_response(chat, prepared)


class _AnswerService[P](Protocol):
    """``ChatService`` (RAG mode) and ``AgentService`` (agent mode)."""

    def stream(self, prepared: P) -> AsyncGenerator[dict[str, Any], None]: ...

    async def abandon(self, prepared: P) -> None: ...


class _AnswerEventSourceResponse(EventSourceResponse):
    """Cleans up an admitted answer even if its stream never starts.

    The response, not the endpoint, runs the generator. If the client is gone before
    the first event (``http.response.start`` fails, or the disconnect listener wins),
    the generator is never started and so never runs its ``finally``.
    """

    def __init__(self, chat: _AnswerService[Any], prepared: Any, content: Any) -> None:
        super().__init__(
            content,
            ping=15,
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self._chat = chat
        self._prepared = prepared

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await asyncio.shield(self._chat.abandon(self._prepared))


def answer_response[P](chat: _AnswerService[P], prepared: P) -> EventSourceResponse:
    async def events() -> Any:
        # aclosing: sse-starlette closes this iterator (aclose) when a send fails;
        # the close must reach chat.stream so it records the outcome and frees the slot.
        async with aclosing(chat.stream(prepared)) as stream:
            async for event in stream:
                yield ServerSentEvent(
                    event=event["event"], data=json.dumps(event["data"], ensure_ascii=False)
                )

    return _AnswerEventSourceResponse(chat, prepared, events())


@router.get("/llm/status", summary="Answer model configuration, budget and usage today")
async def llm_status(
    chat: ChatServiceDep,
    agent: AgentServiceDep,
    extraction: ExtractionServiceDep,
    tracing: TracingDep,
    settings: SettingsDep,
    user: CurrentUserDep,
) -> LlmStatus:
    status = await chat.status(user.user_id)
    status["agent"] = {
        "configured": agent.configured,
        "effort": agent.effort,
        "limits": agent.limits.as_json(),
        "active_runs": agent.slots.active,
        "max_concurrent_runs": agent.slots.limit,
        "tool_backend": agent.tool_backend,
    }
    # Disclosed before anything is sent: how much of a document extraction may send.
    status["extraction"] = {
        "configured": extraction.configured,
        "char_budget": extraction.char_budget,
    }
    status["tracing"] = tracing.status()
    # Evaluation runs offline (`make eval-*`), never in the API; shown for transparency.
    status["evaluation"] = {"budget_usd": settings.eval_budget_usd}
    return LlmStatus.model_validate(status)
