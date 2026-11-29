"""Session and CSRF tokens (ADR 0031).

* Session token: 32 random bytes (``secrets.token_urlsafe``). Only ``SHA-256(token)``
  is stored, so a database leak yields no usable session.
* CSRF token: derived from the session token, ``SHA-256("nexus-csrf:" + token)``.
  Only holders of the raw session token (the API, and the Next.js server that keeps it
  in an HttpOnly cookie) can compute it; pages receive it from ``/auth/me`` and send it
  back with every state-changing request. A cross-site page can make the browser send
  the cookie, but can never read the token.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

TOKEN_BYTES = 32


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(session_token: str) -> str:
    return hashlib.sha256(b"nexus-csrf:" + session_token.encode()).hexdigest()


def csrf_matches(session_token: str, submitted: str | None) -> bool:
    if not submitted:
        return False
    return hmac.compare_digest(csrf_token(session_token), submitted)
