"""Accounts and sessions (M5, ADR 0031).

Public: ``POST /auth/register``, ``POST /auth/login``. Everything else needs a session
(and, for POST/DELETE, the CSRF header). Responses never contain the password hash;
the session token is returned exactly once, to the Next.js server, which stores it in
an HttpOnly cookie.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, SecretStr

from nexus_api.api.deps import AuthServiceDep, CurrentUserDep, SettingsDep, require_user
from nexus_api.auth import repository
from nexus_api.auth.service import IssuedSession
from nexus_api.auth.session import bearer_token, client_ip
from nexus_api.core.errors import ErrorResponse

public = APIRouter(prefix="/auth", tags=["auth"])
router = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(require_user)])

_ERRORS: dict[int | str, dict[str, object]] = {
    code: {"model": ErrorResponse} for code in (401, 403, 422, 429)
}


class Credentials(BaseModel):
    email: Annotated[str, Field(min_length=3, max_length=320)]
    # SecretStr: never echoed in validation errors or reprs.
    password: SecretStr = Field(min_length=1, max_length=1024)


class PasswordChange(BaseModel):
    current_password: SecretStr = Field(min_length=1, max_length=1024)
    new_password: SecretStr = Field(min_length=1, max_length=1024)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str


class SessionOut(BaseModel):
    """Returned once per login: the Next.js server keeps ``session_token`` in an
    HttpOnly cookie and renders ``csrf_token`` into its pages."""

    user: UserOut
    session_token: str
    csrf_token: str


class MeOut(BaseModel):
    user: UserOut
    csrf_token: str
    registration_open: bool


class ActiveSession(BaseModel):
    id: uuid.UUID
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    user_agent: str | None
    current: bool


def _session_out(issued: IssuedSession) -> SessionOut:
    return SessionOut(
        user=UserOut(id=issued.user_id, email=issued.email),
        session_token=issued.token,
        csrf_token=issued.csrf_token,
    )


@public.post(
    "/register", status_code=status.HTTP_201_CREATED, summary="Create an account", responses=_ERRORS
)
async def register(
    body: Credentials, request: Request, auth: AuthServiceDep, settings: SettingsDep
) -> SessionOut:
    issued = await auth.register(
        body.email,
        body.password.get_secret_value(),
        user_agent=request.headers.get("user-agent"),
        client_ip=client_ip(request, settings),
        presented_token=bearer_token(request),
    )
    return _session_out(issued)


@public.post("/login", summary="Sign in", responses=_ERRORS)
async def login(
    body: Credentials, request: Request, auth: AuthServiceDep, settings: SettingsDep
) -> SessionOut:
    issued = await auth.login(
        body.email,
        body.password.get_secret_value(),
        user_agent=request.headers.get("user-agent"),
        client_ip=client_ip(request, settings),
        presented_token=bearer_token(request),
    )
    return _session_out(issued)


@public.get("/options", summary="Public sign-in options")
async def options(auth: AuthServiceDep) -> dict[str, bool]:
    return {"registration_open": auth.registration_open}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Sign out")
async def logout(user: CurrentUserDep, auth: AuthServiceDep) -> None:
    await auth.logout(user.token)


@router.get("/me", summary="The signed-in user and this session's CSRF token")
async def me(user: CurrentUserDep, auth: AuthServiceDep) -> MeOut:
    return MeOut(
        user=UserOut(id=user.user_id, email=user.email),
        csrf_token=user.csrf_token,
        registration_open=auth.registration_open,
    )


@router.post(
    "/password",
    summary="Change the password; signs out every session and returns a new one",
    responses=_ERRORS,
)
async def change_password(
    body: PasswordChange,
    request: Request,
    user: CurrentUserDep,
    auth: AuthServiceDep,
    settings: SettingsDep,
) -> SessionOut:
    issued = await auth.change_password(
        user.user_id,
        body.current_password.get_secret_value(),
        body.new_password.get_secret_value(),
        user_agent=request.headers.get("user-agent"),
        client_ip=client_ip(request, settings),
    )
    return _session_out(issued)


@router.get("/sessions", summary="Active sessions of the signed-in user")
async def sessions(user: CurrentUserDep, request: Request) -> list[ActiveSession]:
    rows = await repository.list_sessions(
        request.app.state.sessionmaker, user_id=user.user_id, current=user.session_id
    )
    return [
        ActiveSession(
            id=r.id,
            created_at=r.created_at,
            last_seen_at=r.last_seen_at,
            expires_at=r.expires_at,
            user_agent=r.user_agent,
            current=r.current,
        )
        for r in rows
    ]


@router.delete(
    "/sessions/others",
    summary="Sign out every other session",
)
async def revoke_others(user: CurrentUserDep, request: Request) -> dict[str, int]:
    count = await repository.revoke_other_sessions(
        request.app.state.sessionmaker, user_id=user.user_id, keep=user.session_id
    )
    return {"revoked": count}
