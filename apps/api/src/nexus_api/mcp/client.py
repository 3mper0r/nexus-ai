"""The agent's optional MCP tool backend (M4, ADR 0027).

``McpToolExecutor`` implements the same ``ToolExecutor`` protocol as the direct
executor, so the agent's graph, limits, repeat cache, trace and citation validation do
not change (``AGENT_TOOL_BACKEND=mcp``; the default stays ``direct``).

Safety:
* **Discovery with an allowlist.** At connect time the server's tools are listed; only
  allowlisted names are used, and each one's input-schema hash must equal the pinned
  value. A server that changes a schema ("rug pull") is refused and the backend reports
  itself unavailable.
* **Arguments** were already validated by the agent (``parse_input``). The server
  validates them again with the same models.
* **Results are untrusted:** structured content is validated with Pydantic; passages
  are trimmed to the run's retrieved-text grant; ``search_result`` blocks are rebuilt
  locally, so citations keep working.
* **stdio child process:** our own server (``python -m nexus_api.mcp``) with an explicit
  environment allowlist (no Anthropic or Langfuse keys) and ``keep_alive=False``. The
  values the child needs (database, embedding model, limits) are taken from the
  parent's ``Settings``, not from the raw environment, so both always use the same
  database (audit finding: a parent built with explicit settings, as in tests, would
  otherwise have searched another database). The
  FastMCP default would leave the subprocess running after the client closes.
* **Cancellation:** cancelling the agent cancels the in-flight call (MCP cancellation
  notification).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import uuid
from contextlib import AsyncExitStack
from typing import Any

import structlog
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StdioTransport
from pydantic import ValidationError

from nexus_api.agent.tools import (
    ListDocumentsInput,
    ReadPagesInput,
    SearchDocumentsInput,
    ToolOutcome,
    _Input,
    error_outcome,
    evidence_outcome,
)
from nexus_api.core.config import Settings
from nexus_api.mcp.server import OWNER_META_KEY, McpEvidence, McpListing
from nexus_api.rag.context import ContextDocument, Passage

logger = structlog.stdlib.get_logger(__name__)

TOOL_NAMES: dict[type[_Input], str] = {
    SearchDocumentsInput: "search_documents",
    ListDocumentsInput: "list_documents",
    ReadPagesInput: "read_pages",
}

# Input-schema hashes of our server's tools. A deliberate server change must update these
# (a unit test compares them with the schemas the server publishes).
PINNED_SCHEMA_HASHES: dict[str, str] = {
    "search_documents": "de6b732adfe7a9a94d5ac7f087c753d3095e09d44dad040822b1ab5ad4e61cae",
    "list_documents": "ad6033b09d334c384035b1d52b6904a7e5e20229b0e83924650d7f493312596d",
    "read_pages": "c2753a8a6103c3b732fe420c3ebc2a1c0daeb4a3ef45d8faaf9997e1f0549b25",
}

# Only these variables reach the stdio child: database, embedding model, limits, logging.
_CHILD_ENV_PREFIXES = (
    "POSTGRES_",
    "EMBEDDING_",
    "SEARCH_",
    "RAG_",
    "AGENT_",
    "MCP_",
    "HF_",
    "LOG_",
)
_CHILD_ENV_NAMES = ("PATH", "HOME", "LANG", "APP_ENV", "TZ")


def schema_hash(schema: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()


# Taken from the parent's Settings (they win over the inherited environment).
_CHILD_SETTINGS = (
    "app_env",
    "log_level",
    "postgres_host",
    "postgres_port",
    "postgres_user",
    "postgres_password",
    "postgres_db",
    "db_connect_timeout_seconds",
    "embedding_model_name",
    "embedding_model_revision",
    "embedding_cache_dir",
    "embedding_threads",
    "search_top_k_max",
    "search_ef_search",
    "mcp_max_result_chars",
)


def child_environment(
    environ: dict[str, str] | None = None, settings: Settings | None = None
) -> dict[str, str]:
    source = os.environ if environ is None else environ
    env = {
        key: value
        for key, value in source.items()
        if key in _CHILD_ENV_NAMES or key.startswith(_CHILD_ENV_PREFIXES)
    }
    if settings is not None:
        for name in _CHILD_SETTINGS:
            value = getattr(settings, name)
            if value is None:
                env.pop(name.upper(), None)
                continue
            if hasattr(value, "get_secret_value"):
                value = value.get_secret_value()
            env[name.upper()] = str(value)
    return env


class McpToolExecutor:
    def __init__(
        self,
        client: Client[Any],
        *,
        call_timeout_seconds: float,
        pinned: dict[str, str] | None = None,
    ) -> None:
        self._client = client
        self._timeout = call_timeout_seconds
        self._pinned = PINNED_SCHEMA_HASHES if pinned is None else pinned
        self._usable: set[str] = set()
        self._connected = False
        self._lock = asyncio.Lock()
        self.problem: str | None = "not connected"
        self._stack = AsyncExitStack()

    @classmethod
    def stdio(cls, settings: Settings) -> McpToolExecutor:
        transport = StdioTransport(
            command=sys.executable,
            args=["-m", "nexus_api.mcp"],
            # Delegated: the child takes the owner per call from _meta (ADR 0033).
            env=child_environment(settings=settings) | {"NEXUS_MCP_MODE": "delegated"},
            keep_alive=False,
        )
        return cls(Client(transport), call_timeout_seconds=settings.mcp_call_timeout_seconds)

    @classmethod
    def in_memory(
        cls, server: FastMCP, *, call_timeout_seconds: float = 15.0, **kwargs: Any
    ) -> McpToolExecutor:
        return cls(Client(server), call_timeout_seconds=call_timeout_seconds, **kwargs)

    @property
    def available(self) -> bool:
        return self._connected and bool(self._usable)

    async def start(self) -> None:
        """Connect and verify the tool list. Never raises: problems leave the backend
        unavailable (tool calls then return errors), they do not stop the API."""
        async with self._lock:
            if self._connected:
                return
            try:
                self._stack = AsyncExitStack()
                await self._stack.enter_async_context(self._client)
                self._connected = True
                tools = {tool.name: tool for tool in await self._client.list_tools()}
            except Exception as exc:
                self.problem = f"connect failed: {type(exc).__name__}"
                logger.warning("mcp_connect_failed", error_type=type(exc).__name__)
                await self._close_quietly()
                return
            usable: set[str] = set()
            problems: list[str] = []
            for name, expected in self._pinned.items():
                tool = tools.get(name)
                if tool is None:
                    problems.append(f"{name}: missing")
                elif schema_hash(tool.input_schema) != expected:
                    problems.append(f"{name}: schema changed")
                else:
                    usable.add(name)
            ignored = sorted(set(tools) - set(self._pinned))
            if ignored:
                logger.info("mcp_tools_not_allowlisted", tools=ignored)
            self._usable = usable
            self.problem = "; ".join(problems) or None
            if problems:
                logger.warning("mcp_tools_refused", problems=problems)

    async def aclose(self) -> None:
        async with self._lock:
            await self._close_quietly()

    async def _close_quietly(self) -> None:
        if self._connected:
            self._connected = False
            try:
                await self._stack.aclose()
            except Exception as exc:  # closing must never fail the caller
                logger.warning("mcp_close_failed", error_type=type(exc).__name__)

    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        name = TOOL_NAMES[type(call)]
        if name not in self._usable:
            return error_outcome("this tool is unavailable", "tool_unavailable")
        # The owner travels as request metadata from the run's validated session, never
        # as a tool argument the model could set (ADR 0033).
        result = await self._client.call_tool(
            name,
            call.model_dump(mode="json"),
            raise_on_error=False,
            timeout=self._timeout,
            meta={OWNER_META_KEY: str(owner_id)},
        )
        if result.is_error:
            text = " ".join(getattr(c, "text", "") for c in result.content).strip()
            return error_outcome(text[:300] or "the tool failed", "tool_error")
        try:
            if isinstance(call, ListDocumentsInput):
                listing = McpListing.model_validate(result.structured_content)
                listed = [d.model_dump() for d in listing.documents]
                return ToolOutcome(
                    content=json.dumps({"documents": listed}, ensure_ascii=False),
                    summary={"documents": listed[:20], "count": listing.count},
                )
            evidence = McpEvidence.model_validate(result.structured_content)
        except ValidationError:
            logger.warning("mcp_invalid_tool_output", tool=name)
            return error_outcome("the tool returned an invalid result", "invalid_tool_output")
        documents = _trimmed_documents(evidence, char_budget)
        return evidence_outcome(
            documents,
            empty_message="No matching passages found."
            if name == "search_documents"
            else "These pages contain no text.",
        )


def _trimmed_documents(evidence: McpEvidence, char_budget: int) -> list[ContextDocument]:
    """Rebuild context documents, never exceeding the run's grant for this call."""
    documents: list[ContextDocument] = []
    used = 0
    for doc in evidence.documents:
        try:
            document_id = uuid.UUID(doc.document_id)
        except ValueError:
            continue  # not one of ours: never cite it
        passages: list[Passage] = []
        for p in doc.passages:
            remaining = char_budget - used
            if remaining <= 0:
                break
            text = p.text[:remaining]
            try:
                chunk_id = uuid.UUID(p.chunk_id)
            except ValueError:
                continue
            passages.append(
                Passage(chunk_id, document_id, doc.filename, p.ordinal, p.page, text, 1.0)
            )
            used += len(text)
        if passages:
            documents.append(ContextDocument(document_id, doc.filename, passages))
    return documents
