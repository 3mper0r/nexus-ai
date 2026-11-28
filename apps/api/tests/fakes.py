"""Deterministic test doubles: an embedder and a minimal PDF generator.

``HashEmbedder`` satisfies the ``Embedder`` protocol without PyTorch: each word
is hashed into one of 384 dimensions (feature hashing), so texts sharing words
are close in cosine space. That is enough to test ranking, filtering and
persistence deterministically; semantic and multilingual quality is tested
against the real model separately (``-m model``).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import threading
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from langchain_core.messages import AIMessage, BaseMessage
from pypdf import PdfReader, PdfWriter

from nexus_api.agent.model import ModelTurn
from nexus_api.embeddings.base import EMBEDDING_DIMENSION, FloatMatrix, TokenSpan
from nexus_api.llm.generator import (
    CitationRef,
    Completed,
    GenerationEvent,
    GenerationRequest,
    TextDelta,
)
from nexus_api.llm.pricing import TokenUsage

_TOKEN = re.compile(r"\w+|[^\w\s]")


class HashEmbedder:
    model_id = "test/hash-embedder@0"
    dimension = EMBEDDING_DIMENSION

    def __init__(self) -> None:
        self.passage_calls = 0
        self.passages_embedded = 0

    def token_spans(self, text: str) -> list[TokenSpan]:
        return [match.span() for match in _TOKEN.finditer(text)]

    def embed_passages(self, texts: Sequence[str]) -> FloatMatrix:
        self.passage_calls += 1
        self.passages_embedded += len(texts)
        return np.stack([self._vector(text) for text in texts])

    def embed_query(self, text: str) -> FloatMatrix:
        return self._vector(text)

    @staticmethod
    def _vector(text: str) -> FloatMatrix:
        vector = np.zeros(EMBEDDING_DIMENSION, dtype=np.float32)
        for word in re.findall(r"\w+", text.lower()):
            digest = hashlib.blake2b(word.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % EMBEDDING_DIMENSION
            vector[index] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = float(np.linalg.norm(vector))
        if norm == 0.0:
            vector[0] = 1.0
            return vector
        result: FloatMatrix = vector / norm
        return result


class FailingEmbedder(HashEmbedder):
    """Fails while embedding passages (simulates an inference error)."""

    def embed_passages(self, texts: Sequence[str]) -> FloatMatrix:
        raise RuntimeError("simulated inference failure")


class BlockingEmbedder(HashEmbedder):
    """Blocks inside ``embed_passages`` until released (simulates slow inference)."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def embed_passages(self, texts: Sequence[str]) -> FloatMatrix:
        self.entered.set()
        self.release.wait(timeout=10)
        return super().embed_passages(texts)


# --- PDF generation ----------------------------------------------------------------


def _pdf_string(text: str) -> bytes:
    # WinAnsiEncoding covers Latin-1, including German umlauts and ß.
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return b"(" + escaped.encode("cp1252") + b")"


def make_pdf(pages: Sequence[Sequence[str]]) -> bytes:
    """Build a valid PDF; each page is a list of text lines (empty list = no text)."""
    objects: list[bytes] = []
    page_count = len(pages)
    font_id = 3 + 2 * page_count
    page_ids = [3 + 2 * i for i in range(page_count)]

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = b" ".join(f"{pid} 0 R".encode() for pid in page_ids)
    objects.append(b"<< /Type /Pages /Kids [" + kids + f"] /Count {page_count} >>".encode())
    for index, lines in enumerate(pages):
        content_id = page_ids[index] + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        ops = [b"BT /F1 11 Tf 14 TL 56 760 Td"]
        ops.extend(_pdf_string(line) + b" Tj T*" for line in lines)
        ops.append(b"ET")
        stream = b"\n".join(ops)
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )

    output = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_offset = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode()
    output += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return bytes(output)


def make_encrypted_pdf(user_password: str = "secret") -> bytes:  # noqa: S107 - test fixture
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf([["Confidential"]]))))
    writer.encrypt(user_password=user_password, owner_password="owner", algorithm="RC4-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_owner_only_encrypted_pdf() -> bytes:
    """Encrypted with an empty user password: opens without a password."""
    return make_encrypted_pdf(user_password="")


def paragraph(words: int, seed: str = "lorem") -> str:
    """Deterministic filler text of ``words`` words with sentence punctuation."""
    vocabulary = [f"{seed}{i % 37}" for i in range(words)]
    sentences = [" ".join(vocabulary[i : i + 12]) + "." for i in range(0, words, 12)]
    return " ".join(sentences)


# --- Answer generators (M2) -------------------------------------------------------------


@dataclass
class ScriptedGenerator:
    """An ``AnswerGenerator`` that replays scripted events.

    ``script(request)`` returns the events for one request. ``hold`` (optional) is
    awaited after the first event, to keep a stream open for cancellation tests.
    Records every request and whether its stream was closed early.
    """

    script: Callable[[GenerationRequest], list[GenerationEvent | Exception]]
    hold: asyncio.Event | None = None
    requests: list[GenerationRequest] = field(default_factory=list)
    closed_early: int = 0
    started: asyncio.Event = field(default_factory=asyncio.Event)

    async def stream(self, request: GenerationRequest) -> AsyncIterator[GenerationEvent]:
        self.requests.append(request)
        finished = False
        try:
            for position, item in enumerate(self.script(request)):
                if isinstance(item, Exception):
                    raise item
                yield item
                if position == 0:
                    self.started.set()
                    if self.hold is not None:
                        await self.hold.wait()
            finished = True
        finally:
            if not finished:
                self.closed_early += 1


def cited_answer(request: GenerationRequest) -> list[GenerationEvent | Exception]:
    """Text in two blocks; the second cites passage 0 of search result 0."""
    events: list[GenerationEvent | Exception] = [TextDelta(text="Here is the answer. ", block=0)]
    if request.sources:
        events.append(
            CitationRef(block=1, search_result_index=0, start_block_index=0, end_block_index=1)
        )
    events += [
        TextDelta(text="It is stated in the document.", block=1),
        Completed(
            stop_reason="end_turn",
            usage=TokenUsage(input_uncached=1000, cache_creation=0, cache_read=700, output=120),
            model="claude-sonnet-5-5",
        ),
    ]
    return events


# --- agent mode (M3) ---------------------------------------------------------------------

AgentScript = Callable[
    [int, list[BaseMessage], str], list["TextDelta | CitationRef | ModelTurn | Exception"]
]


def agent_turn(
    text: str = "",
    *,
    tool_calls: list[tuple[str, dict[str, object]]] | None = None,
    citations: list[CitationRef] | None = None,
    stop_reason: str | None = None,
    usage: TokenUsage | None = None,
) -> list[TextDelta | CitationRef | ModelTurn | Exception]:
    """One scripted model turn: text (block 0), then citations, then the ``ModelTurn``."""
    calls = [
        {"name": name, "args": args, "id": f"toolu_{uuid.uuid4().hex[:12]}", "type": "tool_call"}
        for name, args in (tool_calls or [])
    ]
    events: list[TextDelta | CitationRef | ModelTurn | Exception] = []
    if text:
        events.append(TextDelta(text=text, block=0))
    events.extend(citations or [])
    content: list[str | dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    content += [
        {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]} for c in calls
    ]
    events.append(
        ModelTurn(
            message=AIMessage(content=content, tool_calls=calls),
            usage=usage or TokenUsage(input_uncached=1000, cache_read=500, output=100),
            stop_reason=stop_reason or ("tool_use" if calls else "end_turn"),
            model="claude-sonnet-5-5",
        )
    )
    return events


@dataclass
class ScriptedAgentModel:
    """An ``AgentModel`` replaying ``script(call_index, messages, tool_choice)``.

    Records every call (messages and tool_choice). ``hold`` (optional) is awaited after
    the first event of call ``hold_on_call``, to keep a run open for cancellation tests.
    """

    script: AgentScript
    hold: asyncio.Event | None = None
    hold_on_call: int = 0
    calls: list[tuple[list[BaseMessage], str]] = field(default_factory=list)
    closed_early: int = 0
    started: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def model_name(self) -> str:
        return "claude-sonnet-5-5"

    async def stream(
        self, messages: Sequence[BaseMessage], *, tool_choice: str
    ) -> AsyncIterator[TextDelta | CitationRef | ModelTurn]:
        index = len(self.calls)
        self.calls.append((list(messages), tool_choice))
        finished = False
        try:
            for position, item in enumerate(self.script(index, list(messages), tool_choice)):
                if isinstance(item, Exception):
                    raise item
                yield item
                if position == 0 and index == self.hold_on_call:
                    self.started.set()
                    if self.hold is not None:
                        await self.hold.wait()
            finished = True
        finally:
            if not finished:
                self.closed_early += 1


@dataclass
class ScriptedExtractor:
    """An ``Extractor`` returning a fixed reply (or raising), recording its inputs."""

    reply: Any  # ExtractorReply | Exception
    documents: list[str] = field(default_factory=list)

    @property
    def model_name(self) -> str:
        return "claude-sonnet-5-5"

    async def extract(self, system: str, document: str) -> Any:
        self.documents.append(document)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply
