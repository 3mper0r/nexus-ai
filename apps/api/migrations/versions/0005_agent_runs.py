"""Agent runs and steps; ledger kinds (M3).

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-28

* ``agent_runs``: one row per agent-mode answer (limits, counters, outcome). It is
  linked to the assistant message it produces.
* ``agent_steps``: one row per model call or tool call: validated tool input, a result
  summary, tokens, cost and timing. **No model reasoning is stored** (thinking blocks
  stay in memory for the duration of the run).
* ``llm_usage.kind`` (``answer`` | ``agent`` | ``extract``) and ``run_id``: every model
  call of a run has its own ledger row. Still no foreign keys, so spend survives deletion.
* ``messages.mode`` (``rag`` | ``agent``).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_STATUSES = "'running', 'complete', 'limit_reached', 'failed', 'cancelled', 'interrupted'"


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column("mode", sa.String(length=8), server_default="rag", nullable=False),
    )
    op.create_check_constraint(op.f("ck_messages_mode_valid"), "messages", "mode IN ('rag', 'agent')")
    op.add_column(
        "llm_usage",
        sa.Column("kind", sa.String(length=16), server_default="answer", nullable=False),
    )
    op.add_column("llm_usage", sa.Column("run_id", sa.Uuid(), nullable=True))
    op.create_check_constraint(
        op.f("ck_llm_usage_kind_valid"), "llm_usage", "kind IN ('answer', 'agent', 'extract')"
    )
    op.create_index("ix_llm_usage_run_id", "llm_usage", ["run_id"])

    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("stop_reason", sa.String(length=32), nullable=True),
        sa.Column("model_calls", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tool_calls", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("limits", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"status IN ({RUN_STATUSES})", name=op.f("ck_agent_runs_status_valid")),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_agent_runs_conversation_id_conversations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_agent_runs_message_id_messages"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_runs")),
        sa.UniqueConstraint("message_id", name=op.f("uq_agent_runs_message_id")),
    )
    op.create_table(
        "agent_steps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("input", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_creation_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("kind IN ('model', 'tool')", name=op.f("ck_agent_steps_kind_valid")),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["agent_runs.id"],
            name=op.f("fk_agent_steps_run_id_agent_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_steps")),
        sa.UniqueConstraint("run_id", "ordinal", name=op.f("uq_agent_steps_run_id_ordinal")),
    )


def downgrade() -> None:
    op.drop_table("agent_steps")
    op.drop_table("agent_runs")
    op.drop_index("ix_llm_usage_run_id", table_name="llm_usage")
    op.drop_constraint(op.f("ck_llm_usage_kind_valid"), "llm_usage", type_="check")
    op.drop_column("llm_usage", "run_id")
    op.drop_column("llm_usage", "kind")
    op.drop_constraint(op.f("ck_messages_mode_valid"), "messages", type_="check")
    op.drop_column("messages", "mode")
