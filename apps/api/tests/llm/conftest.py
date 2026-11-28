"""Live-test infrastructure (marker ``llm``): one ledger, one budget cap, one report.

Every request a live test makes is recorded (tokens, cost, time to first token, total
time, an answer excerpt). The cap (``LLM_TEST_BUDGET_USD``, default $0.50) fails the
remaining tests instead of spending past it; cancelled requests count at their
worst-case reservation, since their usage is never reported.
``LLM_TEST_REPORT=<path>`` writes the ledger as JSON at the end of the session, so a
paid run never has to be repeated to read its results.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

import pytest
from pydantic import SecretStr

from nexus_api.core.config import Settings
from nexus_api.llm.pricing import reservation_usd

MAX_OUTPUT_TOKENS = 1024


@dataclass
class LedgerEntry:
    test: str
    stop_reason: str | None
    input_uncached: int
    cache_creation: int
    cache_read: int
    output: int
    cost_usd: float
    estimated: bool
    ttft_s: float | None
    total_s: float
    excerpt: str = ""


LEDGER: list[LedgerEntry] = []


def _budget_cap() -> float:
    return float(os.environ.get("LLM_TEST_BUDGET_USD", "0.50"))


def _spent() -> float:
    return sum(entry.cost_usd for entry in LEDGER)


def current_test() -> str:
    return os.environ.get("PYTEST_CURRENT_TEST", "?").split(" ")[0].rsplit("::", 1)[-1]


@pytest.fixture(scope="session", autouse=True)
def _ledger_report() -> Iterator[None]:
    yield
    report = os.environ.get("LLM_TEST_REPORT")
    if report:
        Path(report).write_text(
            json.dumps(
                {"total_usd": round(_spent(), 6), "requests": [asdict(e) for e in LEDGER]},
                indent=2,
            )
        )


@pytest.fixture(autouse=True)
def _budget_guard(request: pytest.FixtureRequest) -> None:
    worst_next = 2 * reservation_usd(
        "claude-sonnet-5-5", prompt_chars=12_000, max_output_tokens=2 * MAX_OUTPUT_TOKENS
    )
    if _spent() + worst_next > _budget_cap():
        pytest.fail(
            f"live-test budget: spent ${_spent():.4f}, next test may cost up to "
            f"${worst_next:.4f}, cap ${_budget_cap():.2f}",
            pytrace=False,
        )


@pytest.fixture(scope="session")
def settings(live_anthropic_api_key: str | None) -> Settings:
    try:
        key = SecretStr(live_anthropic_api_key) if live_anthropic_api_key else None
        settings = Settings(anthropic_api_key=key)
    except Exception as exc:  # missing DB password etc. when run outside make
        pytest.fail(f"Settings could not be loaded: {exc}", pytrace=False)
    if not settings.llm_configured:
        pytest.fail(
            "ANTHROPIC_API_KEY is not set: live tests were selected (-m llm).", pytrace=False
        )
    return settings
