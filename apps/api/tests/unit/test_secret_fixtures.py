"""Regression (M4 audit): pytest prints a failing test's arguments, so a plain-string
API key fixture put the real key into the failure output of a paid run."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from tests import conftest


def test_the_live_key_fixture_never_yields_a_plain_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = conftest.live_anthropic_api_key.__wrapped__  # type: ignore[attr-defined]
    monkeypatch.setattr(conftest, "_LIVE_ANTHROPIC_API_KEY", "sk-ant-real-looking-key")
    value = fixture()
    assert isinstance(value, SecretStr)
    assert "sk-ant" not in repr(value)
    assert "sk-ant" not in str(value)
    monkeypatch.setattr(conftest, "_LIVE_ANTHROPIC_API_KEY", None)
    assert fixture() is None
