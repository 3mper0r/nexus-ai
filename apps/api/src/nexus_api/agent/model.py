"""The agent's model boundary (ADR 0022).

The graph depends on ``AgentModel`` and these events, so tests drive it with scripted
fakes. ``ClaudeAgentModel`` binds the three tool schemas with ``strict: true``.
``tool_choice`` is ``auto``, or ``none`` for the forced final answer: Sonnet 5.5 rejects
forced tool use (``any``/``tool``). The call uses adaptive thinking at the agent effort
level.

Unlike M2's ``AnswerGenerator``, the conversation here is a list of LangChain messages:
the tool loop must send Claude's own assistant turns back **unchanged** (including
thinking blocks and their signatures). Re-encoding them would break that contract, so the
messages stay LangChain's.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

import anthropic
import httpx2
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage

from nexus_api.core.config import Settings
from nexus_api.llm.claude import _content_events, _token_usage, map_upstream_error
from nexus_api.llm.generator import CitationRef, GenerationError, TextDelta
from nexus_api.llm.pricing import TokenUsage

ToolChoice = Literal["auto", "none"]


@dataclass(frozen=True, slots=True)
class ModelTurn:
    """The complete assistant turn, to be appended to the conversation as is."""

    message: AIMessage
    usage: TokenUsage
    stop_reason: str | None
    model: str
    stop_category: str | None = None


AgentModelEvent = TextDelta | CitationRef | ModelTurn


class AgentModel(Protocol):
    @property
    def model_name(self) -> str: ...

    def stream(
        self, messages: Sequence[BaseMessage], *, tool_choice: ToolChoice
    ) -> AsyncIterator[AgentModelEvent]:
        """Yield text and citation events while streaming, then exactly one ``ModelTurn``."""
        ...


class ClaudeAgentModel:
    def __init__(
        self,
        settings: Settings,
        tools: Sequence[dict[str, Any]],
        *,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        if not settings.llm_configured or settings.anthropic_api_key is None:
            raise ValueError("ANTHROPIC_API_KEY is not configured")
        self._model_name = settings.llm_model
        self._owns_client = http_client is None
        self._http_client = (
            anthropic.DefaultAsyncHttpxClient() if http_client is None else http_client
        )
        base = ChatAnthropic(
            model=settings.llm_model,
            anthropic_api_key=settings.anthropic_api_key,
            max_tokens=settings.agent_max_output_tokens,
            reasoning_effort=settings.agent_effort,
            thinking={"type": "adaptive"},
            max_retries=settings.llm_max_retries,
            default_request_timeout=settings.llm_timeout_seconds,
            http_async_client=self._http_client,
        )
        # Tool schemas carry "strict": true themselves (see agent/tools.py). tool_choice
        # is passed as a dict: LangChain reads the *string* "none" as a forced call to a
        # tool named "none" and, with thinking on, silently drops it (M3 spike finding).
        self._bound = {
            choice: base.bind_tools(list(tools), tool_choice={"type": choice})
            for choice in ("auto", "none")
        }

    @property
    def model_name(self) -> str:
        return self._model_name

    async def aclose(self) -> None:
        if self._owns_client and not self._http_client.is_closed:
            await self._http_client.aclose()

    async def stream(
        self, messages: Sequence[BaseMessage], *, tool_choice: ToolChoice
    ) -> AsyncIterator[AgentModelEvent]:
        accumulated: AIMessageChunk | None = None  # also: whether any event arrived
        stream = cast(
            "AsyncGenerator[AIMessageChunk, None]",
            self._bound[tool_choice].astream(list(messages)),
        )
        try:
            # aclosing: a cancelled run closes the HTTP response at once (no more tokens).
            async with aclosing(stream):
                async for chunk in stream:
                    for event in _content_events(chunk):
                        if isinstance(event, TextDelta | CitationRef):
                            yield event
                    accumulated = chunk if accumulated is None else accumulated + chunk
        except anthropic.APIError as exc:
            raise map_upstream_error(exc, received=accumulated is not None) from exc
        if accumulated is None:
            raise GenerationError("llm_unavailable", "The model returned no response.", True)
        metadata = accumulated.response_metadata
        details = metadata.get("stop_details")
        yield ModelTurn(
            message=AIMessage(
                content=accumulated.content,
                tool_calls=accumulated.tool_calls,
                response_metadata=metadata,
                usage_metadata=accumulated.usage_metadata,
            ),
            usage=_token_usage(accumulated.usage_metadata or {}),
            stop_reason=str(metadata["stop_reason"]) if metadata.get("stop_reason") else None,
            model=str(metadata.get("model_name") or self._model_name),
            stop_category=str(details["category"])
            if isinstance(details, dict) and details.get("category")
            else None,
        )
