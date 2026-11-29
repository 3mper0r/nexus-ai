"""The agent's three read-only tools (ADR 0023).

Defence in depth for arguments, which are untrusted model output:
1. **Strict JSON schemas** (``strict: true``): Claude's tool arguments match the schema.
2. **Pydantic validation** in the executor (``extra="forbid"``, lengths, ranges): the
   API ignores ``maxLength``/``minimum`` in strict schemas, so bounds are enforced
   here, and anything invalid becomes an error ``tool_result``, never an exception.
3. **No capability beyond reading**: every tool is a ``SELECT`` (plus a local query
   embedding). There is no write, shell, filesystem or network access.

Tool **results** are untrusted too: document text goes back to the model only inside
``search_result`` blocks (data, with citations enabled), never as instructions.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.core.config import Settings
from nexus_api.db.models import Chunk, Document, DocumentStatus
from nexus_api.documents.repository import search_chunks
from nexus_api.embeddings.provider import EmbedderProvider
from nexus_api.llm.claude import search_result_block
from nexus_api.rag.context import ContextDocument, Passage, assemble_context

logger = structlog.stdlib.get_logger(__name__)

MAX_SEARCH_TOP_K = 8
MAX_PAGES_PER_READ = 3
MAX_LISTED_DOCUMENTS = 50
SEARCH_RESULT_CHARS = 12_000  # per search call, also bounded by the run's remaining budget


# --- inputs (validated) --------------------------------------------------------------


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SearchDocumentsInput(_Input):
    query: str = Field(min_length=1, max_length=500)
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)
    top_k: int | None = Field(default=None, ge=1, le=MAX_SEARCH_TOP_K)


class ListDocumentsInput(_Input):
    filename_contains: str | None = Field(default=None, max_length=100)


class ReadPagesInput(_Input):
    document_id: uuid.UUID
    page_start: int = Field(ge=1, le=100_000)
    page_end: int = Field(ge=1, le=100_000)

    @model_validator(mode="after")
    def _range(self) -> ReadPagesInput:
        if self.page_end < self.page_start:
            raise ValueError("page_end must be >= page_start")
        if self.page_end - self.page_start >= MAX_PAGES_PER_READ:
            raise ValueError(f"at most {MAX_PAGES_PER_READ} pages per call")
        return self


INPUT_MODELS: dict[str, type[_Input]] = {
    "search_documents": SearchDocumentsInput,
    "list_documents": ListDocumentsInput,
    "read_pages": ReadPagesInput,
}


# --- schemas sent to Claude (strict) ----------------------------------------------------


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


_UUID = {"type": "string", "format": "uuid"}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "search_documents",
        "description": (
            "Semantic search over the user's uploaded documents (any language). Returns the "
            "most relevant passages as search results with document and page. Use a focused "
            "query per topic; restrict to specific documents with document_ids when known. "
            f"top_k is 1-{MAX_SEARCH_TOP_K} (null: default)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for (max 500 chars)."},
                "document_ids": _nullable({"type": "array", "items": _UUID}),
                "top_k": _nullable({"type": "integer"}),
            },
            "required": ["query", "document_ids", "top_k"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "list_documents",
        "description": (
            "List the user's ready documents with their ids, filenames and page counts. "
            "Optionally filter by a case-insensitive filename fragment (null: all)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"filename_contains": _nullable({"type": "string"})},
            "required": ["filename_contains"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "read_pages",
        "description": (
            "Read consecutive pages of one document (by id from list_documents or a search "
            f"result), at most {MAX_PAGES_PER_READ} pages per call. Returns the page text "
            "as a search result."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "document_id": _UUID,
                "page_start": {"type": "integer", "description": "First page (1-based)."},
                "page_end": {"type": "integer", "description": "Last page, inclusive."},
            },
            "required": ["document_id", "page_start", "page_end"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


# --- outcomes ----------------------------------------------------------------------------


@dataclass(slots=True)
class ToolOutcome:
    """What a tool call produced.

    ``content`` goes back to Claude in the ``tool_result``. ``summary`` goes to the trace
    and the UI (counts, document ids, pages, never passage text). ``evidence`` lists the
    documents sent as ``search_result`` blocks, in order: citations are validated
    against it.
    """

    content: str | list[dict[str, Any]]
    summary: dict[str, Any]
    is_error: bool = False
    evidence: list[ContextDocument] = field(default_factory=list)
    chars: int = 0


def error_outcome(message: str, code: str) -> ToolOutcome:
    return ToolOutcome(content=f"Error: {message}", summary={"error": code}, is_error=True)


def parse_input(name: str, arguments: object) -> _Input | ToolOutcome:
    """Validate a tool call; an ``error_outcome`` for unknown tools or bad arguments."""
    model = INPUT_MODELS.get(name)
    if model is None:
        return error_outcome(f"unknown tool {name!r}", "unknown_tool")
    try:
        return model.model_validate(arguments)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}" for e in exc.errors()
        )
        return error_outcome(f"invalid arguments ({problems[:300]})", "invalid_arguments")


class ToolExecutor(Protocol):
    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        """Run a validated call for ``owner_id`` (from the run, never from the model).
        Must only see that owner's documents. Must not raise for expected failures."""
        ...


def _evidence_summary(documents: Sequence[ContextDocument]) -> list[dict[str, Any]]:
    return [
        {
            "document_id": str(d.document_id),
            "filename": d.filename,
            "pages": sorted({p.page for p in d.passages}),
        }
        for d in documents
    ]


def evidence_outcome(documents: list[ContextDocument], *, empty_message: str) -> ToolOutcome:
    if not documents:
        return ToolOutcome(content=empty_message, summary={"hits": 0, "documents": []})
    blocks = [search_result_block(d.as_source()) for d in documents]
    return ToolOutcome(
        content=blocks,
        summary={
            "hits": sum(len(d.passages) for d in documents),
            "documents": _evidence_summary(documents),
        },
        evidence=documents,
        chars=sum(len(p.text) for d in documents for p in d.passages),
    )


# --- PostgreSQL implementation -------------------------------------------------------


class DatabaseToolExecutor:
    """Each call opens its own short read-only session; none is held across calls."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        embedder_provider: EmbedderProvider,
        settings: Settings,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._embedder_provider = embedder_provider
        self._settings = settings

    async def execute(self, call: _Input, *, char_budget: int, owner_id: uuid.UUID) -> ToolOutcome:
        if isinstance(call, SearchDocumentsInput):
            return await self._search(call, char_budget, owner_id)
        if isinstance(call, ListDocumentsInput):
            return await self._list(call, owner_id)
        if isinstance(call, ReadPagesInput):
            return await self._read(call, char_budget, owner_id)
        return error_outcome("unsupported tool", "unknown_tool")  # pragma: no cover

    async def _search(
        self, call: SearchDocumentsInput, char_budget: int, owner_id: uuid.UUID
    ) -> ToolOutcome:
        embedder = self._embedder_provider.get()
        vector = await asyncio.to_thread(embedder.embed_query, call.query)
        async with self._sessionmaker() as session:
            hits = await search_chunks(
                session,
                vector,
                owner_id=owner_id,
                top_k=call.top_k or min(self._settings.rag_top_k, MAX_SEARCH_TOP_K),
                ef_search=self._settings.search_ef_search,
                embedding_model=embedder.model_id,
                document_ids=call.document_ids,
            )
        documents = assemble_context(hits, char_budget=min(SEARCH_RESULT_CHARS, char_budget))
        return evidence_outcome(documents, empty_message="No matching passages found.")

    async def _list(self, call: ListDocumentsInput, owner_id: uuid.UUID) -> ToolOutcome:
        statement = (
            select(Document.id, Document.filename, Document.page_count)
            .where(Document.status == DocumentStatus.READY, Document.owner_id == owner_id)
            .order_by(Document.created_at.desc())
            .limit(MAX_LISTED_DOCUMENTS)
        )
        if call.filename_contains:
            pattern = call.filename_contains.replace("\\", "\\\\")
            pattern = pattern.replace("%", "\\%").replace("_", "\\_")
            statement = statement.where(Document.filename.ilike(f"%{pattern}%", escape="\\"))
        async with self._sessionmaker() as session:
            rows = (await session.execute(statement)).all()
        documents = [
            {"document_id": str(r.id), "filename": r.filename, "pages": r.page_count} for r in rows
        ]
        return ToolOutcome(
            content=json.dumps({"documents": documents}, ensure_ascii=False),
            summary={"documents": documents[:20], "count": len(documents)},
        )

    async def _read(
        self, call: ReadPagesInput, char_budget: int, owner_id: uuid.UUID
    ) -> ToolOutcome:
        async with self._sessionmaker() as session:
            document = (
                await session.execute(
                    select(Document).where(
                        Document.id == call.document_id, Document.owner_id == owner_id
                    )
                )
            ).scalar_one_or_none()
            # Another user's id answers exactly like a missing one.
            if document is None or document.status != DocumentStatus.READY:
                return error_outcome("no ready document with this id", "document_not_found")
            if call.page_start > document.page_count:
                return error_outcome(
                    f"the document has {document.page_count} pages", "page_out_of_range"
                )
            page_end = min(call.page_end, document.page_count)
            rows = (
                await session.execute(
                    select(Chunk.id, Chunk.ordinal, Chunk.page_start, Chunk.text)
                    .where(
                        Chunk.document_id == document.id,
                        Chunk.page_start <= page_end,
                        Chunk.page_end >= call.page_start,
                    )
                    .order_by(Chunk.ordinal)
                )
            ).all()
            filename = document.filename
        passages: list[Passage] = []
        used = 0
        for row in rows:
            remaining = char_budget - used
            if remaining <= 0:
                break
            text = row.text[:remaining]
            passages.append(
                Passage(
                    chunk_id=row.id,
                    document_id=call.document_id,
                    filename=filename,
                    ordinal=row.ordinal,
                    page=row.page_start,
                    text=text,
                    score=1.0,
                )
            )
            used += len(text)
        documents = (
            [ContextDocument(document_id=call.document_id, filename=filename, passages=passages)]
            if passages
            else []
        )
        return evidence_outcome(documents, empty_message="These pages contain no text.")
