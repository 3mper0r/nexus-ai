"""Authentication errors (401/403/409/422/429)."""

from __future__ import annotations

from nexus_api.core.errors import AppError


class NotAuthenticatedError(AppError):
    status_code = 401
    code = "not_authenticated"

    def __init__(self, message: str = "Sign in to continue.") -> None:
        super().__init__(message, headers={"WWW-Authenticate": "Bearer"})


class CsrfError(AppError):
    status_code = 403
    code = "csrf_failed"


class InvalidCredentialsError(AppError):
    status_code = 401
    code = "invalid_credentials"


class RegistrationClosedError(AppError):
    status_code = 403
    code = "registration_closed"


class InvalidAccountInputError(AppError):
    status_code = 422
    code = "invalid_account_input"


class LoginThrottledError(AppError):
    status_code = 429
    code = "login_throttled"
