"""Accounts, sessions and per-user ownership (M5, ADRs 0031, 0032, 0034).

* ``users`` and ``user_sessions`` (only token hashes are stored).
* ``documents.owner_id`` and ``conversations.owner_id``: NOT NULL, foreign keys.
  Chunks, messages, agent runs and steps inherit ownership through their parent.
* ``llm_usage.user_id`` (nullable: evaluation spend belongs to no user).
* Dedup becomes unique per owner: ``(owner_id, sha256)`` replaces ``sha256``.

Existing data (ADR 0034): if any document, conversation or ledger row exists, ONE
bootstrap owner is created (``BOOTSTRAP_OWNER_EMAIL``, default ``owner@localhost``)
with **no password** (it cannot sign in until ``nexus-admin set-password``), and every
existing row is assigned to it. Nothing is deleted. The migration then verifies that
no row is left without an owner and that row counts are unchanged before the NOT NULL
constraints are enforced; any mismatch aborts the whole transaction.

Downgrade drops accounts and ownership. It refuses when two documents of different
owners share the same content (the global uniqueness could not be restored).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-29
"""

import unicodedata
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNED = ("documents", "conversations")
_COUNTED = ("documents", "chunks", "conversations", "messages", "agent_runs", "agent_steps",
            "llm_usage")


def _bootstrap_email() -> str:
    settings = context.config.attributes.get("settings")
    raw = getattr(settings, "bootstrap_owner_email", None) or "owner@localhost"
    # Same normalisation as nexus_api.auth.emails (kept inline: migrations are frozen).
    return unicodedata.normalize("NFKC", str(raw)).strip().lower()


def _count(bind: sa.Connection, table: str) -> int:
    return int(bind.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def upgrade() -> None:
    bind = op.get_bind()
    before = {table: _count(bind, table) for table in _COUNTED}

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("absolute_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_agent", sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_user_sessions_token_hash")),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])

    for table in _OWNED:
        op.add_column(table, sa.Column("owner_id", sa.Uuid(), nullable=True))
    op.add_column("llm_usage", sa.Column("user_id", sa.Uuid(), nullable=True))

    if any(before[t] for t in ("documents", "conversations", "llm_usage")):
        owner_id = uuid.uuid4()
        bind.execute(
            sa.text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, NULL)"),
            {"id": owner_id, "email": _bootstrap_email()},
        )
        for table in _OWNED:
            bind.execute(
                sa.text(f"UPDATE {table} SET owner_id = :id WHERE owner_id IS NULL"),  # noqa: S608
                {"id": owner_id},
            )
        # Ordinary spend becomes the bootstrap owner's; evaluation spend stays unowned.
        bind.execute(
            sa.text("UPDATE llm_usage SET user_id = :id WHERE kind <> 'eval'"), {"id": owner_id}
        )

    # Integrity: nothing lost, nothing left without an owner.
    after = {table: _count(bind, table) for table in _COUNTED}
    if after != before:
        raise RuntimeError(f"0007: row counts changed during migration: {before} -> {after}")
    for table in _OWNED:
        orphans = int(
            bind.execute(
                sa.text(f"SELECT count(*) FROM {table} WHERE owner_id IS NULL")  # noqa: S608
            ).scalar_one()
        )
        if orphans:
            raise RuntimeError(f"0007: {orphans} rows in {table} have no owner")

    for table in _OWNED:
        op.alter_column(table, "owner_id", nullable=False)
        op.create_foreign_key(
            op.f(f"fk_{table}_owner_id_users"), table, "users", ["owner_id"], ["id"],
            ondelete="RESTRICT",
        )
    op.create_foreign_key(
        op.f("fk_llm_usage_user_id_users"), "llm_usage", "users", ["user_id"], ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint(op.f("uq_documents_sha256"), "documents", type_="unique")
    op.create_unique_constraint(
        "uq_documents_owner_id_sha256", "documents", ["owner_id", "sha256"]
    )
    op.create_index(
        "ix_documents_owner_id_created_at",
        "documents",
        ["owner_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_conversations_owner_id_updated_at",
        "conversations",
        ["owner_id", sa.text("updated_at DESC")],
    )
    op.create_index("ix_llm_usage_user_id_created_at", "llm_usage", ["user_id", "created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    shared = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM (SELECT sha256 FROM documents GROUP BY sha256 "
                "HAVING count(*) > 1) AS d"
            )
        ).scalar_one()
    )
    if shared:
        raise RuntimeError(
            f"0007 downgrade: {shared} files are stored by several users; "
            "global deduplication cannot be restored"
        )
    op.drop_index("ix_llm_usage_user_id_created_at", table_name="llm_usage")
    op.drop_index("ix_conversations_owner_id_updated_at", table_name="conversations")
    op.drop_index("ix_documents_owner_id_created_at", table_name="documents")
    op.drop_constraint("uq_documents_owner_id_sha256", "documents", type_="unique")
    op.create_unique_constraint(op.f("uq_documents_sha256"), "documents", ["sha256"])
    op.drop_constraint(op.f("fk_llm_usage_user_id_users"), "llm_usage", type_="foreignkey")
    op.drop_column("llm_usage", "user_id")
    for table in _OWNED:
        op.drop_constraint(op.f(f"fk_{table}_owner_id_users"), table, type_="foreignkey")
        op.drop_column(table, "owner_id")
    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_table("users")

