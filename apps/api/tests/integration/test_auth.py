"""Accounts and sessions over the real API and PostgreSQL, **without** the test-user
override (M5, ADR 0031): sessions, CSRF, fixation, revocation, expiry, throttling,
uniform errors, secrets kept out of logs, and default-deny over every route."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from nexus_api.core.config import Settings
from nexus_api.main import create_app
from tests.conftest import ClientFactory
from tests.fakes import HashEmbedder
from tests.integration.harness import fetch_value

pytestmark = pytest.mark.integration

PASSWORD = "violet tractor under the 4 moons"
API = "/api/v1"


def email() -> str:
    return f"user-{uuid.uuid4().hex[:10]}@example.com"


def auth_headers(session: dict[str, Any], *, csrf: bool = True) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {session['session_token']}"}
    if csrf:
        headers["X-CSRF-Token"] = session["csrf_token"]
    return headers


async def register(
    client: httpx.AsyncClient, address: str | None = None, password: str = PASSWORD
) -> dict[str, Any]:
    response = await client.post(
        f"{API}/auth/register", json={"email": address or email(), "password": password}
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture
async def api(
    migrated_settings: Settings, client_for: ClientFactory
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(migrated_settings, embedder=HashEmbedder())
    async with client_for(app, auth=False) as client:
        yield client


async def test_register_me_and_logout(api: httpx.AsyncClient) -> None:
    address = email()
    session = await register(api, address.upper())
    assert session["user"]["email"] == address  # normalised
    assert "password" not in str(session)
    me = await api.get(f"{API}/auth/me", headers=auth_headers(session, csrf=False))
    assert me.status_code == 200
    assert me.json()["csrf_token"] == session["csrf_token"]
    assert (await api.get(f"{API}/auth/me")).status_code == 401
    assert (await api.post(f"{API}/auth/logout", headers=auth_headers(session))).status_code == 204
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(session))).status_code == 401


async def test_state_changing_requests_need_the_sessions_csrf_token(api: httpx.AsyncClient) -> None:
    session = await register(api)
    other = await register(api)
    url = f"{API}/conversations"
    missing = await api.post(url, json={}, headers=auth_headers(session, csrf=False))
    foreign = await api.post(
        url,
        json={},
        headers={**auth_headers(session, csrf=False), "X-CSRF-Token": other["csrf_token"]},
    )
    ok = await api.post(url, json={}, headers=auth_headers(session))
    reads = await api.get(url, headers=auth_headers(session, csrf=False))

    assert missing.status_code == 403
    assert missing.json()["error"]["code"] == "csrf_failed"
    assert foreign.status_code == 403, "another session's token must not work"
    assert ok.status_code == 201
    assert reads.status_code == 200  # safe methods need no CSRF token


async def test_login_errors_do_not_reveal_whether_an_account_exists(
    api: httpx.AsyncClient, migrated_settings: Settings
) -> None:
    address = email()
    await register(api, address)
    passwordless = email()
    await fetch_value(
        migrated_settings,
        "INSERT INTO users (id, email) VALUES ($1, $2)",
        uuid.uuid4(),
        passwordless,
    )

    async def attempt(who: str, password: str) -> tuple[int, Any]:
        response = await api.post(f"{API}/auth/login", json={"email": who, "password": password})
        body = response.json()
        body["error"].pop("request_id", None)
        return response.status_code, body

    wrong_password = await attempt(address, "not the right password!")
    unknown = await attempt(email(), "not the right password!")
    no_password = await attempt(passwordless, "not the right password!")
    malformed = await attempt("not-an-email", "not the right password!")
    assert wrong_password == unknown == no_password == malformed
    assert wrong_password[0] == 401
    assert wrong_password[1]["error"]["message"] == "Invalid email or password."


async def test_login_normalises_the_email(api: httpx.AsyncClient) -> None:
    address = email()
    await register(api, address)
    response = await api.post(
        f"{API}/auth/login", json={"email": f"  {address.upper()} ", "password": PASSWORD}
    )
    assert response.status_code == 200


async def test_login_replaces_a_presented_session(api: httpx.AsyncClient) -> None:
    """Session fixation: a token held before login never stays valid after it."""
    address = email()
    old = await register(api, address)
    new = (
        await api.post(
            f"{API}/auth/login",
            json={"email": address, "password": PASSWORD},
            headers={"Authorization": f"Bearer {old['session_token']}"},
        )
    ).json()
    assert new["session_token"] != old["session_token"]
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(old))).status_code == 401
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(new))).status_code == 200


async def test_password_change_revokes_every_session(api: httpx.AsyncClient) -> None:
    address = email()
    first = await register(api, address)
    second = (
        await api.post(f"{API}/auth/login", json={"email": address, "password": PASSWORD})
    ).json()
    wrong = await api.post(
        f"{API}/auth/password",
        json={
            "current_password": "not my password at all",
            "new_password": "a brand new phrase 77",
        },
        headers=auth_headers(first),
    )
    changed = await api.post(
        f"{API}/auth/password",
        json={"current_password": PASSWORD, "new_password": "a brand new phrase 77"},
        headers=auth_headers(first),
    )
    assert wrong.status_code == 401
    assert changed.status_code == 200
    fresh = changed.json()
    for old in (first, second):
        assert (await api.get(f"{API}/auth/me", headers=auth_headers(old))).status_code == 401
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(fresh))).status_code == 200
    old_login = await api.post(f"{API}/auth/login", json={"email": address, "password": PASSWORD})
    assert old_login.status_code == 401


async def test_sign_out_other_sessions_keeps_this_one(api: httpx.AsyncClient) -> None:
    address = email()
    here = await register(api, address)
    elsewhere = (
        await api.post(f"{API}/auth/login", json={"email": address, "password": PASSWORD})
    ).json()
    listed = (await api.get(f"{API}/auth/sessions", headers=auth_headers(here))).json()
    assert len(listed) == 2
    assert sum(s["current"] for s in listed) == 1
    revoked = await api.delete(f"{API}/auth/sessions/others", headers=auth_headers(here))
    assert revoked.json() == {"revoked": 1}
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(elsewhere))).status_code == 401
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(here))).status_code == 200


async def test_expired_sessions_are_rejected_and_sliding_never_passes_the_absolute_limit(
    api: httpx.AsyncClient, migrated_settings: Settings
) -> None:
    expired = await register(api)
    await fetch_value(
        migrated_settings,
        "UPDATE user_sessions SET expires_at = now() - interval '1 second' WHERE user_id = $1",
        uuid.UUID(expired["user"]["id"]),
    )
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(expired))).status_code == 401

    capped = await register(api)
    user_id = uuid.UUID(capped["user"]["id"])
    await fetch_value(
        migrated_settings,
        "UPDATE user_sessions SET last_seen_at = now() - interval '1 hour', "
        "absolute_expires_at = now() + interval '1 day' WHERE user_id = $1",
        user_id,
    )
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(capped))).status_code == 200
    within = await fetch_value(
        migrated_settings,
        "SELECT expires_at <= absolute_expires_at FROM user_sessions WHERE user_id = $1",
        user_id,
    )
    assert within is True


async def test_failed_logins_are_throttled_per_account(api: httpx.AsyncClient) -> None:
    address = email()
    await register(api, address)
    statuses = [
        (
            await api.post(
                f"{API}/auth/login", json={"email": address, "password": "wrong password guess"}
            )
        ).status_code
        for _ in range(6)
    ]
    blocked = await api.post(f"{API}/auth/login", json={"email": address, "password": PASSWORD})
    assert statuses[:5] == [401] * 5
    assert statuses[5] == 429
    assert blocked.status_code == 429, "even the right password waits while throttled"
    assert int(blocked.headers["Retry-After"]) >= 1


async def test_registration_closed_and_duplicates(
    migrated_settings: Settings, client_for: ClientFactory
) -> None:
    closed = create_app(
        migrated_settings.model_copy(update={"registration_enabled": False}),
        embedder=HashEmbedder(),
    )
    async with client_for(closed, auth=False) as client:
        response = await client.post(
            f"{API}/auth/register", json={"email": email(), "password": PASSWORD}
        )
        options = (await client.get(f"{API}/auth/options")).json()
    assert response.status_code == 403
    assert options == {"registration_open": False}

    app = create_app(migrated_settings, embedder=HashEmbedder())
    async with client_for(app, auth=False) as client:
        address = email()
        await register(client, address)
        again = await client.post(
            f"{API}/auth/register", json={"email": address.upper(), "password": PASSWORD}
        )
        weak = await client.post(
            f"{API}/auth/register", json={"email": email(), "password": "password1234"}
        )
    assert again.status_code == 422
    assert "cannot be created" in again.json()["error"]["message"]
    assert weak.status_code == 422


async def test_credentials_and_tokens_never_reach_the_logs(
    api: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    address = email()
    session = await register(api, address)
    await api.post(f"{API}/auth/login", json={"email": address, "password": "wrong password guess"})
    changed = (
        await api.post(
            f"{API}/auth/password",
            json={"current_password": PASSWORD, "new_password": "a brand new phrase 77"},
            headers=auth_headers(session),
        )
    ).json()
    await api.post(f"{API}/auth/logout", headers=auth_headers(changed))
    logged = caplog.text + " ".join(str(r.__dict__) for r in caplog.records)
    for secret in (
        PASSWORD,
        "a brand new phrase 77",
        "wrong password guess",
        session["session_token"],
        session["csrf_token"],
        changed["session_token"],
        address,
    ):
        assert secret not in logged


PUBLIC = {
    ("GET", f"{API}/health/live"),
    ("GET", f"{API}/health/ready"),
    ("POST", f"{API}/auth/register"),
    ("POST", f"{API}/auth/login"),
    ("GET", f"{API}/auth/options"),
}


async def test_every_route_outside_the_public_allowlist_requires_a_session(
    migrated_settings: Settings, client_for: ClientFactory
) -> None:
    """Route inventory: default-deny cannot be bypassed by a new route."""
    app = create_app(migrated_settings, embedder=HashEmbedder())
    # Every operation of the published API (this FastAPI mounts routers lazily, so
    # the OpenAPI document is the complete inventory; no route is hidden from it).
    routes = [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    ]
    assert len(routes) >= 15
    async with client_for(app, auth=False) as client:
        session = await register(client)
        for method, path in routes:
            concrete = path.replace("{document_id}", str(uuid.uuid4())).replace(
                "{conversation_id}", str(uuid.uuid4())
            )
            if (method, path) in PUBLIC:
                continue
            anonymous = await client.request(method, concrete, json={})
            assert anonymous.status_code == 401, (method, path, anonymous.status_code)
            if method not in {"GET", "HEAD", "OPTIONS"}:
                no_csrf = await client.request(
                    method, concrete, json={}, headers=auth_headers(session, csrf=False)
                )
                assert no_csrf.status_code == 403, (method, path, no_csrf.status_code)
    assert {r for r in routes if r in PUBLIC} == PUBLIC


async def test_parallel_guesses_cannot_outrun_the_throttle(api: httpx.AsyncClient) -> None:
    """Regression (M5 audit A1): the check and the count were separated by the awaited
    password verification, so 20 concurrent wrong guesses were all verified (limit 5)."""
    address = email()
    await register(api, address)
    responses = await asyncio.gather(
        *(
            api.post(
                f"{API}/auth/login", json={"email": address, "password": f"wrong guess {i:04d}"}
            )
            for i in range(20)
        )
    )
    codes = [r.status_code for r in responses]
    assert codes.count(401) == 5, codes
    assert codes.count(429) == 15


async def test_a_successful_login_does_not_use_up_the_allowance(api: httpx.AsyncClient) -> None:
    address = email()
    await register(api, address)
    for _ in range(8):  # each success takes its counted attempt back
        ok = await api.post(f"{API}/auth/login", json={"email": address, "password": PASSWORD})
        assert ok.status_code == 200


async def test_failed_sign_ups_cannot_block_registration_for_everyone(
    api: httpx.AsyncClient,
) -> None:
    """Regression (M5 audit A5): without a trusted proxy every sign-up shares one
    client-IP key; it used the per-account limit (5), so five taken emails closed
    registration for all users."""
    taken = email()
    await register(api, taken)
    for _ in range(8):
        again = await api.post(f"{API}/auth/register", json={"email": taken, "password": PASSWORD})
        assert again.status_code == 422
    fresh = await api.post(f"{API}/auth/register", json={"email": email(), "password": PASSWORD})
    assert fresh.status_code == 201


async def test_the_absolute_lifetime_ends_a_session_that_is_still_sliding(
    api: httpx.AsyncClient, migrated_settings: Settings
) -> None:
    """Mutation gap (M5 audit, M19): removing the absolute-expiry check survived the
    suite, because no test had a session whose sliding expiry was still valid while
    the 30-day limit had passed."""
    session = await register(api)
    await fetch_value(
        migrated_settings,
        "UPDATE user_sessions SET expires_at = now() + interval '1 day', "
        "absolute_expires_at = now() - interval '1 second' WHERE user_id = $1",
        uuid.UUID(session["user"]["id"]),
    )
    assert (await api.get(f"{API}/auth/me", headers=auth_headers(session))).status_code == 401
