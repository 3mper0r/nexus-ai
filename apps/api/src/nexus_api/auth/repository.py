"""SQL for users and sessions. Each function is one short transaction."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.db.models import User, UserSession

SLIDE_INTERVAL = timedelta(minutes=1)  # last_seen_at is written at most this often


@dataclass(frozen=True, slots=True)
class SessionRow:
    session_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    last_seen_at: datetime
    expires_at: datetime
    absolute_expires_at: datetime


@dataclass(frozen=True, slots=True)
class SessionInfo:
    id: uuid.UUID
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    user_agent: str | None
    current: bool = field(default=False)


def _now() -> datetime:
    return datetime.now(UTC)


async def get_user_by_email(
    sessionmaker: async_sessionmaker[AsyncSession], email: str
) -> User | None:
    async with sessionmaker() as session:
        return (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()


async def get_user(
    sessionmaker: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> User | None:
    async with sessionmaker() as session:
        return await session.get(User, user_id)


async def create_user(
    sessionmaker: async_sessionmaker[AsyncSession], *, email: str, password_hash: str | None
) -> User | None:
    """``None`` if the email is taken (race-safe through the unique constraint)."""
    async with sessionmaker() as session, session.begin():
        row = (
            await session.execute(
                insert(User)
                .values(id=uuid.uuid4(), email=email, password_hash=password_hash)
                .on_conflict_do_nothing(index_elements=[User.email])
                .returning(User)
            )
        ).scalar_one_or_none()
        return row


async def set_password(
    sessionmaker: async_sessionmaker[AsyncSession], user_id: uuid.UUID, password_hash: str
) -> None:
    """Store a new hash and revoke every session of the user (ADR 0031)."""
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(User)
            .where(User.id == user_id)
            .values(password_hash=password_hash, password_changed_at=func.now())
        )
        await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )


async def create_session(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    user_id: uuid.UUID,
    token_hash: str,
    ttl: timedelta,
    absolute: timedelta,
    user_agent: str | None,
) -> uuid.UUID:
    now = _now()
    session_id = uuid.uuid4()
    async with sessionmaker() as session, session.begin():
        session.add(
            UserSession(
                id=session_id,
                user_id=user_id,
                token_hash=token_hash,
                created_at=now,
                last_seen_at=now,
                expires_at=now + ttl,
                absolute_expires_at=now + absolute,
                user_agent=(user_agent or "")[:200] or None,
            )
        )
    return session_id


async def find_session(
    sessionmaker: async_sessionmaker[AsyncSession], token_hash: str
) -> SessionRow | None:
    now = _now()
    async with sessionmaker() as session:
        row = (
            await session.execute(
                select(
                    UserSession.id,
                    UserSession.user_id,
                    User.email,
                    UserSession.last_seen_at,
                    UserSession.expires_at,
                    UserSession.absolute_expires_at,
                )
                .join(User, User.id == UserSession.user_id)
                .where(
                    UserSession.token_hash == token_hash,
                    UserSession.revoked_at.is_(None),
                    UserSession.expires_at > now,
                    UserSession.absolute_expires_at > now,
                )
            )
        ).first()
    return SessionRow(*row) if row is not None else None


async def touch_session(
    sessionmaker: async_sessionmaker[AsyncSession], row: SessionRow, ttl: timedelta
) -> None:
    """Sliding expiry, written at most once per ``SLIDE_INTERVAL``; never past the
    absolute expiry."""
    now = _now()
    if now - row.last_seen_at < SLIDE_INTERVAL:
        return
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(UserSession)
            .where(UserSession.id == row.session_id, UserSession.revoked_at.is_(None))
            .values(last_seen_at=now, expires_at=min(now + ttl, row.absolute_expires_at))
        )


async def revoke_session(
    sessionmaker: async_sessionmaker[AsyncSession], *, token_hash: str
) -> None:
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(UserSession)
            .where(UserSession.token_hash == token_hash, UserSession.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )


async def revoke_other_sessions(
    sessionmaker: async_sessionmaker[AsyncSession], *, user_id: uuid.UUID, keep: uuid.UUID
) -> int:
    async with sessionmaker() as session, session.begin():
        result = await session.execute(
            update(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.id != keep,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=func.now())
            .returning(UserSession.id)
        )
        return len(result.all())


async def list_sessions(
    sessionmaker: async_sessionmaker[AsyncSession], *, user_id: uuid.UUID, current: uuid.UUID
) -> list[SessionInfo]:
    now = _now()
    async with sessionmaker() as session:
        rows = (
            await session.execute(
                select(UserSession)
                .where(
                    UserSession.user_id == user_id,
                    UserSession.revoked_at.is_(None),
                    UserSession.expires_at > now,
                    UserSession.absolute_expires_at > now,
                )
                .order_by(UserSession.last_seen_at.desc())
            )
        ).scalars()
        return [
            SessionInfo(
                s.id, s.created_at, s.last_seen_at, s.expires_at, s.user_agent, s.id == current
            )
            for s in rows
        ]
