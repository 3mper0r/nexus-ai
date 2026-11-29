"""ORM models for documents and their embedded chunks (migration ``0002``)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nexus_api.db.base import Base
from nexus_api.embeddings.base import EMBEDDING_DIMENSION


class DocumentStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class FailureCode(StrEnum):
    """Why a document ended in ``failed``. Stable values: the UI and API rely on them."""

    NO_EXTRACTABLE_TEXT = "no_extractable_text"  # e.g. a scanned PDF (OCR is out of scope)
    EXTRACTION_FAILED = "extraction_failed"
    EMBEDDING_FAILED = "embedding_failed"
    TEXT_LIMIT_EXCEEDED = "text_limit_exceeded"  # extracted text above the configured caps
    INTERRUPTED = "interrupted"  # process stopped or restarted mid-ingestion
    INTERNAL_ERROR = "internal_error"


# Stored as VARCHAR + CHECK rather than a PostgreSQL ENUM: adding or removing a value
# is a one-line constraint change, and downgrades stay simple.
_status_type = Enum(
    DocumentStatus,
    native_enum=False,
    create_constraint=False,
    length=16,
    values_callable=lambda enum: [member.value for member in enum],
    validate_strings=True,
)


# --- M5: accounts -----------------------------------------------------------------


class User(Base):
    """An account (ADR 0031). ``email`` is stored normalised (``auth.emails``).

    ``password_hash`` is NULL for an account that cannot sign in yet: the bootstrap
    owner of pre-M5 data, activated with ``nexus-admin set-password``.
    """

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSession(Base):
    """A server-side session. Only the SHA-256 of the token is stored."""

    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str | None] = mapped_column(String(200))

    __table_args__ = (Index("ix_user_sessions_user_id", "user_id"),)


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Ownership (M5): every document belongs to exactly one user.
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    filename: Mapped[str] = mapped_column(String(255))
    # Unique per owner, not globally: dedup must never return another user's document.
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    page_count: Mapped[int] = mapped_column(Integer)
    status: Mapped[DocumentStatus] = mapped_column(_status_type)
    error_code: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    embedding_model: Mapped[str | None] = mapped_column(String(255))
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'ready', 'failed')", name="status_valid"
        ),
        CheckConstraint("page_count >= 1", name="page_count_positive"),
        UniqueConstraint("owner_id", "sha256", name="uq_documents_owner_id_sha256"),
        Index("ix_documents_created_at_id", created_at.desc(), id.desc()),
        Index("ix_documents_owner_id_created_at", "owner_id", created_at.desc(), id.desc()),
    )


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # No separate index: uq_chunks_document_id_ordinal (document_id, ordinal)
    # already serves lookups, filters and the cascade delete by document_id.
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)
    page_start: Mapped[int] = mapped_column(Integer)
    page_end: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSION))

    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="uq_chunks_document_id_ordinal"),
        CheckConstraint("page_start >= 1 AND page_end >= page_start", name="page_range_valid"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


# --- M2: conversations ----------------------------------------------------------------


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class MessageStatus(StrEnum):
    """Lifecycle of a message. User messages are always ``complete``."""

    STREAMING = "streaming"  # generation in progress (holds a budget reservation)
    COMPLETE = "complete"
    NO_CONTEXT = "no_context"  # nothing retrieved: fixed answer, Claude not called
    TRUNCATED = "truncated"  # stop_reason max_tokens
    REFUSED = "refused"  # stop_reason refusal (no automatic fallback)
    FAILED = "failed"  # upstream or internal error; partial text kept
    CANCELLED = "cancelled"  # client disconnected; partial text kept
    INTERRUPTED = "interrupted"  # process stopped mid-generation; found at startup


_MESSAGE_STATUSES = ", ".join(f"'{s.value}'" for s in MessageStatus)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_conversations_updated_at", updated_at.desc()),
        Index("ix_conversations_owner_id_updated_at", "owner_id", updated_at.desc()),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(8), server_default="rag", default="rag")
    content: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16))
    # Snapshot of validated citations (filename, pages, passage text): history stays
    # readable after a document is deleted or re-ingested.
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    retrieved: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    grounded: Mapped[bool | None] = mapped_column(Boolean)
    model: Mapped[str | None] = mapped_column(String(100))
    input_tokens: Mapped[int | None] = mapped_column(Integer)  # uncached input only
    cache_creation_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    reserved_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    stop_category: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(64))
    ttft_ms: Mapped[int | None] = mapped_column(Integer)
    total_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="role_valid"),
        CheckConstraint("mode IN ('rag', 'agent')", name="mode_valid"),
        CheckConstraint(f"status IN ({_MESSAGE_STATUSES})", name="status_valid"),
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
        Index("ix_messages_created_at", "created_at"),
    )


class LlmUsage(Base):
    """One row per admitted generation: the budget ledger (ADR 0020).

    ``id`` is the assistant message id, deliberately without a foreign key, so that
    deleting a conversation never deletes spend. ``cost_usd`` is NULL until the actual
    cost is known; budget sums use ``COALESCE(cost_usd, reserved_cost_usd)``.
    """

    __tablename__ = "llm_usage"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    model: Mapped[str] = mapped_column(String(100))
    reserved_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    kind: Mapped[str] = mapped_column(String(16), server_default="answer", default="answer")
    run_id: Mapped[uuid.UUID | None] = mapped_column()
    # Whose spend this is (M5): NULL for evaluation runs, which count toward the global
    # budget only. SET NULL keeps the spend if an account is ever removed.
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('answer', 'agent', 'extract', 'eval')", name="kind_valid"),
        Index("ix_llm_usage_created_at", "created_at"),
        Index("ix_llm_usage_run_id", "run_id"),
        Index("ix_llm_usage_user_id_created_at", "user_id", "created_at"),
    )


class AgentRunStatus(StrEnum):
    RUNNING = "running"
    COMPLETE = "complete"
    LIMIT_REACHED = "limit_reached"  # a limit stopped tool use; an answer may still exist
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


_RUN_STATUSES = ", ".join(f"'{s.value}'" for s in AgentRunStatus)


class AgentRun(Base):
    """One agent-mode answer (ADR 0024). Counters and cost are updated per step."""

    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), unique=True
    )
    status: Mapped[str] = mapped_column(String(16))
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    model_calls: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    limits: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint(f"status IN ({_RUN_STATUSES})", name="status_valid"),)


class AgentStep(Base):
    """One model call or tool call of a run. Stores validated tool input and a result
    summary; never model reasoning (thinking) and never full passage text."""

    __tablename__ = "agent_steps"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    input: Mapped[dict[str, Any]] = mapped_column(JSONB)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_creation_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('model', 'tool')", name="kind_valid"),
        UniqueConstraint("run_id", "ordinal", name="uq_agent_steps_run_id_ordinal"),
    )
