"""Authentication building blocks, offline (M5, ADR 0031)."""

from __future__ import annotations

import time
from typing import Any

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from nexus_api.auth import tokens
from nexus_api.auth.emails import InvalidEmailError, normalise_email
from nexus_api.auth.passwords import Passwords, WeakPasswordError, check_policy
from nexus_api.auth.session import bearer_token, client_ip
from nexus_api.auth.throttle import FailureWindow
from tests.conftest import PRODUCTION, SettingsFactory


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Alice@Example.COM ", "alice@example.com"),
        ("\uff21\uff2c\uff29\uff23\uff25@example.com", "alice@example.com"),  # full-width
        ("owner@localhost", "owner@localhost"),
        ("a.b+tag@sub.example.org", "a.b+tag@sub.example.org"),
    ],
)
def test_emails_are_normalised_one_way(raw: str, expected: str) -> None:
    assert normalise_email(raw) == expected


@pytest.mark.parametrize(
    "raw", ["", "no-at-sign", "a@b", "two@@example.com", "sp ace@example.com", "x" * 250 + "@a.io"]
)
def test_invalid_emails_are_rejected(raw: str) -> None:
    with pytest.raises(InvalidEmailError):
        normalise_email(raw)


@pytest.mark.parametrize(
    "password",
    ["short", "password1234", "aaaaaaaaaaaaaaaa", "x" * 129, "Correct Horse Battery Staple"],
)
def test_weak_passwords_are_rejected(password: str) -> None:
    with pytest.raises(WeakPasswordError):
        check_policy(password)


def test_a_long_unusual_passphrase_is_accepted() -> None:
    check_policy("violet tractor under the 4 moons")


async def test_hashing_is_argon2id_and_verification_is_uniform() -> None:
    passwords = Passwords(concurrency=2)
    stored = await passwords.hash("violet tractor under the 4 moons")
    assert stored.startswith("$argon2id$v=19$m=32768,t=3,p=1$")
    assert await passwords.verify(stored, "violet tractor under the 4 moons")
    assert not await passwords.verify(stored, "violet tractor under the 5 moons")
    # Unknown account / no password: same work (a dummy hash), never True.
    started = time.perf_counter()
    assert not await passwords.verify(None, "anything at all here")
    unknown = time.perf_counter() - started
    started = time.perf_counter()
    await passwords.verify(stored, "wrong guess for timing")
    known = time.perf_counter() - started
    assert unknown > known / 3, "unknown accounts must not answer measurably faster"
    assert not await passwords.verify("not a hash", "x")


def test_session_tokens_are_random_and_only_their_hash_is_stored() -> None:
    a, b = tokens.new_token(), tokens.new_token()
    assert a != b
    assert len(a) >= 43
    assert tokens.token_hash(a) != a
    assert len(tokens.token_hash(a)) == 64


def test_csrf_token_is_bound_to_the_session_and_compared_in_constant_time() -> None:
    session = tokens.new_token()
    expected = tokens.csrf_token(session)
    assert tokens.csrf_matches(session, expected)
    assert not tokens.csrf_matches(session, tokens.csrf_token(tokens.new_token()))
    assert not tokens.csrf_matches(session, None)
    assert not tokens.csrf_matches(session, "")
    assert expected not in (session, tokens.token_hash(session))


def test_throttle_delays_after_the_limit_and_forgets_after_the_window() -> None:
    now = [1000.0]
    window = FailureWindow(limit=3, window_seconds=60, max_keys=10, clock=lambda: now[0])
    for _ in range(3):
        assert window.retry_after("k") == 0
        window.record_failure("k")
    assert window.retry_after("k") > 0  # at the limit: wait
    window.record_failure("k")
    window.record_failure("k")
    assert window.retry_after("k") >= 3  # growing delay
    now[0] += 61
    assert window.retry_after("k") == 0  # the window passed
    assert len(window) == 0


def test_throttle_memory_is_bounded_under_spraying() -> None:
    window = FailureWindow(limit=5, window_seconds=600, max_keys=100)
    for i in range(10_000):
        window.record_failure(f"spray-{i}@example.com")
    assert len(window) == 100  # least recently used keys evicted
    window.record_failure("victim@example.com")
    assert len(window) == 100


def _request(headers: dict[str, str], peer: str | None = "127.0.0.1") -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (peer, 1234) if peer else None,
    }
    return Request(scope)


def test_client_ip_is_trusted_only_from_a_trusted_proxy(make_settings: SettingsFactory) -> None:
    settings = make_settings()
    # Our Next.js server on loopback states the client's address.
    assert client_ip(_request({"X-Nexus-Client-IP": "203.0.113.7"}), settings) == "203.0.113.7"
    # Anyone else: their own peer address, whatever headers they send.
    spoof = {"X-Nexus-Client-IP": "1.2.3.4", "X-Forwarded-For": "1.2.3.4"}
    assert client_ip(_request(spoof, peer="198.51.100.9"), settings) == "198.51.100.9"
    # A trusted proxy that states garbage or nothing: unknown, never the proxy itself.
    assert client_ip(_request({"X-Nexus-Client-IP": "not-an-ip"}), settings) is None
    assert client_ip(_request({}), settings) is None


def test_bearer_token_parsing_is_strict() -> None:
    token = tokens.new_token()
    assert bearer_token(_request({"Authorization": f"Bearer {token}"})) == token
    assert bearer_token(_request({"Authorization": f"bearer  {token} "})) == token
    assert bearer_token(_request({"Authorization": f"Basic {token}"})) is None
    assert bearer_token(_request({"Authorization": "Bearer short"})) is None
    assert bearer_token(_request({"Authorization": "Bearer " + "x" * 500})) is None
    assert bearer_token(_request({})) is None


def test_registration_is_an_explicit_choice_in_production(make_settings: SettingsFactory) -> None:
    assert make_settings().registration_open  # open locally by default
    assert not make_settings(**PRODUCTION).registration_open  # PRODUCTION sets False
    assert make_settings(**PRODUCTION | {"registration_enabled": True}).registration_open
    with pytest.raises(ValidationError, match="REGISTRATION_ENABLED must be set"):
        make_settings(**PRODUCTION | {"registration_enabled": None})


def test_every_non_public_router_sits_behind_the_session_guard() -> None:
    """Mutation gap (M5 audit, M16): handlers also take the user, so removing the
    router-level guard went unnoticed. The guard is the default-deny for future routes
    that forget the parameter; it must stay."""
    from nexus_api.api.deps import require_user
    from nexus_api.api.v1 import auth
    from nexus_api.api.v1 import router as v1

    guards = [d.dependency for d in v1.protected.dependencies]
    assert require_user in guards
    public = {getattr(r, "path", "") for r in auth.public.routes}
    assert public == {"/auth/register", "/auth/login", "/auth/options"}
