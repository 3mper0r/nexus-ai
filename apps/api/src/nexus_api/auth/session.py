"""The authenticated principal of a request (ADR 0031).

``require_user`` is the only way a route learns who is calling:

* ``Authorization: Bearer <session token>``; the token is hashed and looked up. A
  missing, unknown, revoked or expired session is 401. The expiry slides (written at
  most once a minute) and never passes the absolute expiry.
* For every method other than GET/HEAD/OPTIONS, ``X-CSRF-Token`` must equal the
  token derived from the session (constant-time). The browser-facing layer forwards
  the value the page submitted; it never computes it from the cookie.
* The user id goes into the structlog context; the token, the CSRF value and the
  headers are never logged.

Identity therefore always comes from the validated session, never from a request
parameter, a body field or a model-generated tool argument.
"""

from __future__ import annotations

import ipaddress
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import structlog
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.auth import repository, tokens
from nexus_api.auth.errors import CsrfError, NotAuthenticatedError
from nexus_api.core.config import Settings

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "X-CSRF-Token"
CLIENT_IP_HEADER = "X-Nexus-Client-IP"


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: uuid.UUID
    email: str
    session_id: uuid.UUID
    token: str = field(repr=False)

    @property
    def csrf_token(self) -> str:
        return tokens.csrf_token(self.token)


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    token = value.strip()
    # A token is 43 url-safe characters; anything else is not ours (and bounds work).
    return token if 20 <= len(token) <= 128 else None


def client_ip(request: Request, settings: Settings) -> str | None:
    """The end user's IP, or ``None`` when it cannot be trusted.

    ``X-Nexus-Client-IP`` is honoured only when the TCP peer is a configured trusted
    proxy (our Next.js server on loopback). A direct client's own headers are ignored;
    its peer address is used instead.
    """
    peer = request.client.host if request.client else None
    if peer is None:
        return None
    if _is_trusted(peer, settings.trusted_proxy_ips):
        stated = request.headers.get(CLIENT_IP_HEADER, "").strip()
        try:
            return str(ipaddress.ip_address(stated)) if stated else None
        except ValueError:
            return None
    return peer


def _is_trusted(peer: str, trusted: list[str]) -> bool:
    """Exact addresses or CIDR ranges (M6: the web container's fixed address)."""
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(address in ipaddress.ip_network(entry, strict=False) for entry in trusted)


async def authenticate(
    request: Request, sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> Principal:
    token = bearer_token(request)
    if token is None:
        raise NotAuthenticatedError()
    row = await repository.find_session(sessionmaker, tokens.token_hash(token))
    if row is None:
        raise NotAuthenticatedError("Your session has expired. Sign in again.")
    if request.method not in SAFE_METHODS and not tokens.csrf_matches(
        token, request.headers.get(CSRF_HEADER)
    ):
        raise CsrfError("The request could not be verified. Reload the page and try again.")
    await repository.touch_session(sessionmaker, row, timedelta(days=settings.session_ttl_days))
    structlog.contextvars.bind_contextvars(user_id=str(row.user_id))
    return Principal(row.user_id, row.email, row.session_id, token)
