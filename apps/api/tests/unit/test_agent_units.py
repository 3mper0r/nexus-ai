"""Agent mode, offline: tool schemas and validation, the prompt, and the Claude adapter
against Claude's documented SSE wire format (``httpx2.MockTransport``; no key, no network)."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

import httpx2
import pytest
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage

from nexus_api.agent.model import ClaudeAgentModel, ModelTurn
from nexus_api.agent.prompt import AGENT_SYSTEM_PROMPT, FINAL_ANSWER_NOTICE
from nexus_api.agent.service import build_messages
from nexus_api.agent.tools import (
    INPUT_MODELS,
    TOOL_SCHEMAS,
    ReadPagesInput,
    SearchDocumentsInput,
    ToolOutcome,
    parse_input,
)
from nexus_api.llm.generator import CitationRef, GenerationError, TextDelta
from tests.conftest import SettingsFactory

KEY = "sk-ant-unit-agent-key-0123456789"

# --- tool schemas ----------------------------------------------------------------------------


def _objects(schema: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            found.append(schema)
        for value in schema.values():
            found.extend(_objects(value))
    elif isinstance(schema, list):
        for value in schema:
            found.extend(_objects(value))
    return found


def test_tool_schemas_are_strict_and_match_the_validation_models() -> None:
    assert [t["name"] for t in TOOL_SCHEMAS] == list(INPUT_MODELS)
    for tool in TOOL_SCHEMAS:
        assert tool["strict"] is True
        schema = tool["input_schema"]
        # Strict mode: every object closed, every property required (null for "unset").
        for obj in _objects(schema):
            assert obj["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        assert set(schema["properties"]) == set(INPUT_MODELS[tool["name"]].model_fields)
        # Constraints the API does not support in strict schemas are enforced in code.
        text = json.dumps(schema)
        for unsupported in ("minLength", "maxLength", "minimum", "maximum", "maxItems"):
            assert unsupported not in text


@pytest.mark.parametrize(
    ("name", "arguments", "error"),
    [
        ("search_documents", {"query": "", "document_ids": None, "top_k": None}, "invalid"),
        ("search_documents", {"query": "x" * 501, "document_ids": None, "top_k": None}, "invalid"),
        ("search_documents", {"query": "x", "document_ids": None, "top_k": 9}, "invalid"),
        ("search_documents", {"query": "x", "document_ids": ["nope"], "top_k": None}, "invalid"),
        ("search_documents", {"query": "x", "secret": True}, "invalid"),
        ("search_documents", "not an object", "invalid"),
        (
            "read_pages",
            {"document_id": str(uuid.uuid4()), "page_start": 3, "page_end": 2},
            "invalid",
        ),
        (
            "read_pages",
            {"document_id": str(uuid.uuid4()), "page_start": 1, "page_end": 4},
            "invalid",
        ),
        (
            "read_pages",
            {"document_id": str(uuid.uuid4()), "page_start": 0, "page_end": 1},
            "invalid",
        ),
        ("list_documents", {"filename_contains": "x" * 101}, "invalid"),
        ("run_shell", {"command": "rm -rf /"}, "unknown_tool"),
    ],
)
def test_invalid_tool_calls_become_error_outcomes(name: str, arguments: Any, error: str) -> None:
    result = parse_input(name, arguments)

    assert isinstance(result, ToolOutcome)
    assert result.is_error
    assert result.summary["error"] == (
        "unknown_tool" if error == "unknown_tool" else "invalid_arguments"
    )
    assert str(result.content).startswith("Error:")


def test_valid_tool_calls_are_parsed() -> None:
    doc = str(uuid.uuid4())
    search = parse_input(
        "search_documents", {"query": "  leave  ", "document_ids": [doc], "top_k": 3}
    )
    pages = parse_input("read_pages", {"document_id": doc, "page_start": 2, "page_end": 4})

    assert isinstance(search, SearchDocumentsInput)
    assert (search.query, search.top_k) == ("leave", 3)
    assert isinstance(pages, ReadPagesInput)
    assert (pages.page_start, pages.page_end) == (2, 4)


# --- prompt ------------------------------------------------------------------------------------


def test_agent_system_prompt_is_a_pinned_constant() -> None:
    """Any edit changes the cache prefix; update the hash deliberately."""
    digest = hashlib.sha256(AGENT_SYSTEM_PROMPT.encode()).hexdigest()
    assert digest == "fab9c5969f8e710f15cdf37f756205ecdab1710363095811990cf9f575746055"


def test_messages_put_a_cache_breakpoint_on_the_system_prompt() -> None:
    messages = build_messages("Now?", [("Before?", "Earlier answer.")])

    system = messages[0]
    assert isinstance(system, SystemMessage)
    assert system.content[0]["cache_control"] == {"type": "ephemeral"}  # type: ignore[index]
    assert [m.content for m in messages[1:]] == ["Before?", "Earlier answer.", "Now?"]


# --- the Claude adapter, against the wire format -----------------------------------------


def _sse(events: list[dict[str, Any]]) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def _usage(**extra: int) -> dict[str, int]:
    return {
        "input_tokens": 900,
        "output_tokens": 40,
        "cache_read_input_tokens": 1500,
        "cache_creation_input_tokens": 0,
        **extra,
    }


def _tool_use_stream() -> bytes:
    return _sse(
        [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-sonnet-5-5",
                    "content": [],
                    "stop_reason": None,
                    "usage": _usage(output_tokens=1),
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "private plan"},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "SIG"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "Searching."},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "search_documents",
                    "input": {},
                },
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {
                    "type": "input_json_delta",
                    "partial_json": json.dumps(
                        {"query": "leave", "document_ids": None, "top_k": None}
                    ),
                },
            },
            {"type": "content_block_stop", "index": 2},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": _usage()},
            {"type": "message_stop"},
        ]
    )


def _answer_stream() -> bytes:
    citation = {
        "type": "search_result_location",
        "source": "nexus://documents/d",
        "title": "h.pdf",
        "cited_text": "28 days",
        "search_result_index": 0,
        "start_block_index": 0,
        "end_block_index": 1,
    }
    return _sse(
        [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_2",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-sonnet-5-5",
                    "content": [],
                    "stop_reason": None,
                    "usage": _usage(output_tokens=1),
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": "", "citations": []},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "citations_delta", "citation": citation},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "28 days."},
            },
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": _usage()},
            {"type": "message_stop"},
        ]
    )


def _model(
    make_settings: SettingsFactory, responses: list[bytes], requests: list[dict[str, Any]]
) -> ClaudeAgentModel:
    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=responses[len(requests) - 1]
        )

    client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), base_url="https://api.anthropic.com"
    )
    return ClaudeAgentModel(make_settings(anthropic_api_key=KEY), TOOL_SCHEMAS, http_client=client)


async def _collect(model: ClaudeAgentModel, messages: list[BaseMessage], choice: str) -> list[Any]:
    return [event async for event in model.stream(messages, tool_choice=choice)]  # type: ignore[arg-type]


async def test_tool_loop_request_shape_and_translation(make_settings: SettingsFactory) -> None:
    requests: list[dict[str, Any]] = []
    model = _model(make_settings, [_tool_use_stream(), _answer_stream()], requests)
    messages = build_messages("How many leave days?", [])

    first = await _collect(model, messages, "auto")
    turn = first[-1]
    assert isinstance(turn, ModelTurn)
    assert [e for e in first if isinstance(e, TextDelta)] == [TextDelta(text="Searching.", block=1)]
    assert turn.stop_reason == "tool_use"
    assert turn.message.tool_calls[0]["args"] == {
        "query": "leave",
        "document_ids": None,
        "top_k": None,
    }
    assert (turn.usage.input_uncached, turn.usage.cache_read, turn.usage.output) == (900, 1500, 40)

    search_result = {
        "type": "search_result",
        "source": "nexus://documents/d",
        "title": "h.pdf",
        "content": [{"type": "text", "text": "28 days"}],
        "citations": {"enabled": True},
    }
    followup = [
        *messages,
        turn.message,
        ToolMessage(tool_call_id="toolu_1", content=[search_result]),
        HumanMessage(content=FINAL_ANSWER_NOTICE),
    ]
    second = await _collect(model, followup, "none")
    await model.aclose()

    body = requests[0]
    assert body["model"] == "claude-sonnet-5-5"
    assert body["tool_choice"] == {"type": "auto"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["thinking"] == {"type": "adaptive"}
    assert all(tool["strict"] is True for tool in body["tools"])
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    for unsupported in ("temperature", "top_p", "top_k"):
        assert unsupported not in body

    replay = requests[1]
    assert replay["tool_choice"] == {"type": "none"}
    assistant = replay["messages"][1]
    assert assistant["role"] == "assistant"
    # The thinking block (with its signature) goes back unchanged, as the API requires.
    assert assistant["content"][0] == {
        "type": "thinking",
        "thinking": "private plan",
        "signature": "SIG",
    }
    user = replay["messages"][2]
    assert user["role"] == "user"
    assert user["content"][0]["type"] == "tool_result"
    assert user["content"][0]["content"] == [search_result]
    assert user["content"][-1] == {"type": "text", "text": FINAL_ANSWER_NOTICE}, (
        "the notice is merged into the same user turn, after the tool result"
    )
    assert len(replay["messages"]) == 3

    citations = [e for e in second if isinstance(e, CitationRef)]
    assert citations == [
        CitationRef(
            block=0,
            search_result_index=0,
            start_block_index=0,
            end_block_index=1,
            source="nexus://documents/d",
        )
    ]


async def test_errors_map_to_stable_codes(make_settings: SettingsFactory) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
        )

    client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), base_url="https://api.anthropic.com"
    )
    model = ClaudeAgentModel(
        make_settings(anthropic_api_key=KEY, llm_max_retries=0), TOOL_SCHEMAS, http_client=client
    )

    with pytest.raises(GenerationError) as caught:
        await _collect(model, build_messages("Q?", []), "auto")

    assert (caught.value.code, caught.value.retryable) == ("llm_unavailable", True)


def test_requires_an_api_key(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        ClaudeAgentModel(make_settings(), TOOL_SCHEMAS)
