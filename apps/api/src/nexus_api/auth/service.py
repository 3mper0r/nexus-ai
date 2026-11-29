"""Account and session use cases (ADR 0031). FastAPI is the only identity authority.

* **Login** always performs exactly one Argon2 verification (a dummy hash for unknown
  or credential-less accounts) and answers every failure with the same error, so
  neither the message nor the timing reveals whether an email is registered.
* **Session fixation:** a token presented at login is revoked and a new session is
  always created. A password change revokes *all* sessions of the user and issues one
  new session for the browser that made the change.
* **Throttling** per normalised email and per client IP (bounded memory, ``throttle``).
  The IP is only known when a trusted proxy (our Next.js server) states it. Every
  attempt is counted *before* the (awaited) password verification, with no await
  between the check and the count, so concurrent guesses cannot all pass the check
  (audit finding A1: 20 parallel guesses were all verified against a limit of 5); a
  success takes its count back.
* **Registration:** without email verification, an address that is already taken
  cannot be hidden from the person registering (the account cannot be created twice).
  The answer is a generic refusal, attempts are throttled per IP, and registration is
  closed in production by default.
* Nothing here logs an email, password or token; logs carry the user id only.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.auth import repository, tokens
from nexus_api.auth.emails import InvalidEmailError, normalise_email
from nexus_api.auth.errors import (
    InvalidAccountInputError,
    InvalidCredentialsError,
    LoginThrottledError,
    RegistrationClosedError,
)
from nexus_api.auth.passwords import Passwords, WeakPasswordError, check_policy
from nexus_api.auth.throttle import FailureWindow
from nexus_api.core.config import Settings

logger = structlog.stdlib.get_logger(__name__)

INVALID_CREDENTIALS = "Invalid email or password."


@dataclass(frozen=True, slots=True)
class IssuedSession:
    user_id: uuid.UUID
    email: str
    session_id: uuid.UUID
    token: str = field(repr=False)

    @property
    def csrf_token(self) -> str:
        return tokens.csrf_token(self.token)


class AuthService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
        *,
        passwords: Passwords | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._settings = settings
        self._passwords = passwords or Passwords(concurrency=settings.password_hash_concurrency)
        window = settings.login_window_seconds
        keys = settings.login_throttle_max_keys
        self.by_account = FailureWindow(
            limit=settings.login_max_failures_per_account, window_seconds=window, max_keys=keys
        )
        self.by_ip = FailureWindow(
            limit=settings.login_max_failures_per_ip, window_seconds=window, max_keys=keys
        )

    @property
    def ttl(self) -> timedelta:
        return timedelta(days=self._settings.session_ttl_days)

    @property
    def registration_open(self) -> bool:
        return self._settings.registration_open

    # --- throttling -----------------------------------------------------------------

    def _check_throttle(self, account_key: str | None, ip: str | None) -> None:
        wait = self.by_account.retry_after(account_key) if account_key is not None else 0.0
        if ip is not None:
            wait = max(wait, self.by_ip.retry_after(ip))
        if wait > 0:
            seconds = max(1, int(wait + 0.999))
            raise LoginThrottledError(
                f"Too many attempts. Try again in {seconds} seconds.",
                headers={"Retry-After": str(seconds)},
            )

    def _record_failure(self, account_key: str | None, ip: str | None) -> None:
        if account_key is not None:
            self.by_account.record_failure(account_key)
        if ip is not None:
            self.by_ip.record_failure(ip)

    def _admit_attempt(self, account_key: str | None, ip: str | None) -> None:
        """Check and count in one step (no await in between): the attempt counts as a
        failure until it succeeds."""
        self._check_throttle(account_key, ip)
        self._record_failure(account_key, ip)

    def _take_back(self, account_key: str | None, ip: str | None) -> None:
        if account_key is not None:
            self.by_account.undo_last(account_key)
        if ip is not None:
            self.by_ip.undo_last(ip)

    # --- sessions ------------------------------------------------------------------

    async def _issue(
        self, user_id: uuid.UUID, email: str, *, user_agent: str | None
    ) -> IssuedSession:
        token = tokens.new_token()
        session_id = await repository.create_session(
            self._sessionmaker,
            user_id=user_id,
            token_hash=tokens.token_hash(token),
            ttl=self.ttl,
            absolute=timedelta(days=self._settings.session_absolute_days),
            user_agent=user_agent,
        )
        return IssuedSession(user_id, email, session_id, token)

    async def _revoke_presented(self, presented_token: str | None) -> None:
        if presented_token:
            await repository.revoke_session(
                self._sessionmaker, token_hash=tokens.token_hash(presented_token)
            )

    # --- use cases -----------------------------------------------------------------

    async def register(
        self,
        email: str,
        password: str,
        *,
        user_agent: str | None,
        client_ip: str | None,
        presented_token: str | None,
    ) -> IssuedSession:
        if not self.registration_open:
            raise RegistrationClosedError("Registration is closed. Ask an administrator.")
        try:
            normalised = normalise_email(email)
            check_policy(password)
        except (InvalidEmailError, WeakPasswordError) as exc:
            raise InvalidAccountInputError(str(exc)) from exc
        # Per client IP, in the IP window (limit 50, not the per-account 5): with no
        # trusted proxy every sign-up shares one "unknown" key, and 5 taken emails
        # would have blocked registration for everyone (M5 audit A5).
        key = f"register:{client_ip or 'unknown'}"
        self._admit_attempt(None, key)
        user = await repository.create_user(
            self._sessionmaker, email=normalised, password_hash=await self._passwords.hash(password)
        )
        if user is None:
            raise InvalidAccountInputError(
                "An account cannot be created with this email. If it is yours, sign in."
            )
        self._take_back(None, key)
        await self._revoke_presented(presented_token)
        logger.info("user_registered", user_id=str(user.id))
        return await self._issue(user.id, user.email, user_agent=user_agent)

    async def login(
        self,
        email: str,
        password: str,
        *,
        user_agent: str | None,
        client_ip: str | None,
        presented_token: str | None,
    ) -> IssuedSession:
        try:
            normalised: str | None = normalise_email(email)
        except InvalidEmailError:
            normalised = None
        account_key = f"login:{normalised or email.strip().lower()[:254]}"
        self._admit_attempt(account_key, client_ip)
        user = (
            await repository.get_user_by_email(self._sessionmaker, normalised)
            if normalised is not None
            else None
        )
        ok = await self._passwords.verify(user.password_hash if user else None, password[:1024])
        if user is None or not ok:
            logger.info("login_failed")  # deliberately no email: that would be enumeration data
            raise InvalidCredentialsError(INVALID_CREDENTIALS)
        self._take_back(account_key, client_ip)
        self.by_account.reset(account_key)
        if user.password_hash and self._passwords.needs_rehash(user.password_hash):
            await repository.set_password(
                self._sessionmaker, user.id, await self._passwords.hash(password)
            )
        await self._revoke_presented(presented_token)  # session fixation
        logger.info("login_succeeded", user_id=str(user.id))
        return await self._issue(user.id, user.email, user_agent=user_agent)

    async def logout(self, token: str) -> None:
        await repository.revoke_session(self._sessionmaker, token_hash=tokens.token_hash(token))

    async def change_password(
        self,
        user_id: uuid.UUID,
        current: str,
        new: str,
        *,
        user_agent: str | None,
        client_ip: str | None,
    ) -> IssuedSession:
        user = await repository.get_user(self._sessionmaker, user_id)
        key = f"password:{user_id}"
        self._admit_attempt(key, client_ip)
        if user is None or not await self._passwords.verify(user.password_hash, current[:1024]):
            raise InvalidCredentialsError("The current password is wrong.")
        self._take_back(key, client_ip)
        try:
            check_policy(new)
        except WeakPasswordError as exc:
            raise InvalidAccountInputError(str(exc)) from exc
        await repository.set_password(self._sessionmaker, user.id, await self._passwords.hash(new))
        logger.info("password_changed", user_id=str(user.id))
        return await self._issue(user.id, user.email, user_agent=user_agent)

    async def set_password_admin(self, email: str, password: str) -> uuid.UUID:
        """CLI only (``nexus-admin set-password``). Revokes the user's sessions."""
        normalised = normalise_email(email)
        check_policy(password)
        user = await repository.get_user_by_email(self._sessionmaker, normalised)
        if user is None:
            raise LookupError("no such user")
        await repository.set_password(
            self._sessionmaker, user.id, await self._passwords.hash(password)
        )
        return user.id

    async def create_user_admin(self, email: str, password: str | None) -> uuid.UUID:
        """CLI only (``nexus-admin create-user``); works when registration is closed."""
        normalised = normalise_email(email)
        if password is not None:
            check_policy(password)
        password_hash = await self._passwords.hash(password) if password is not None else None
        user = await repository.create_user(
            self._sessionmaker, email=normalised, password_hash=password_hash
        )
        if user is None:
            raise LookupError("email already registered")
        return user.id
