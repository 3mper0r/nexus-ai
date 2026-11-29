"""The v1 API: default-deny (M5, ADR 0031).

Only ``health`` and the public part of ``auth`` (register, login, options) are
reachable without a session. Every other router is mounted under ``protected``, whose
dependency validates the session and, for state-changing methods, the CSRF header.
A route-inventory test fails if a new route escapes this.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from nexus_api.api.deps import require_user
from nexus_api.api.v1 import auth, conversations, documents, health, search

API_V1_PREFIX = "/api/v1"

router = APIRouter(prefix=API_V1_PREFIX)
router.include_router(health.router)
router.include_router(auth.public)

protected = APIRouter(dependencies=[Depends(require_user)])
protected.include_router(auth.router)
protected.include_router(documents.router)
protected.include_router(search.router)
protected.include_router(conversations.router)
router.include_router(protected)
