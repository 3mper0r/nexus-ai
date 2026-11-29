"""Ledger kind ``eval`` for evaluation spend (M4, ADR 0030).

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_llm_usage_kind_valid"), "llm_usage", type_="check")
    op.create_check_constraint(
        op.f("ck_llm_usage_kind_valid"),
        "llm_usage",
        "kind IN ('answer', 'agent', 'extract', 'eval')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM llm_usage WHERE kind = 'eval'")
    op.drop_constraint(op.f("ck_llm_usage_kind_valid"), "llm_usage", type_="check")
    op.create_check_constraint(
        op.f("ck_llm_usage_kind_valid"), "llm_usage", "kind IN ('answer', 'agent', 'extract')"
    )
