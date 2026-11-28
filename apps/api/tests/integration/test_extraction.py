"""Structured extraction over a real server and PostgreSQL, with a scripted extractor."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from nexus_api.core.config import Settings
from nexus_api.extraction import ExtractedFact, ExtractionOutput, ExtractorReply
from nexus_api.llm.generator import GenerationError
from nexus_api.llm.pricing import TokenUsage
from tests.fakes import ScriptedExtractor
from tests.integration.harness import (
    Serve,
    clean_chat_tables,
    fetch_value,
    ingest_pdf,
    make_serve,
)

pytestmark = pytest.mark.integration

USAGE = TokenUsage(input_uncached=800, output=120)


def _reply(*facts: tuple[str, int], stop_reason: str = "end_turn") -> ExtractorReply:
    return ExtractorReply(
        output=ExtractionOutput(facts=[ExtractedFact(fact=f, page=p) for f, p in facts]),
        usage=USAGE,
        stop_reason=stop_reason,
        model="claude-sonnet-5-5",
    )


@pytest.fixture(autouse=True)
async def _clean(migrated_settings: Settings) -> None:
    await clean_chat_tables(migrated_settings)


@pytest.fixture
def serve(migrated_settings: Settings) -> Serve:
    return make_serve(migrated_settings)


async def _ledger(settings: Settings) -> list[dict[str, Any]]:
    rows = await fetch_value(
        settings,
        "SELECT coalesce(json_agg(json_build_object('kind', kind, 'reserved', reserved_cost_usd,"
        " 'cost', cost_usd)), '[]') FROM llm_usage",
    )
    result: list[dict[str, Any]] = json.loads(rows)
    return result


async def test_extracts_validated_facts_with_pages(
    serve: Serve, migrated_settings: Settings
) -> None:
    extractor = ScriptedExtractor(
        _reply(("Leave is 28 days.", 1), ("Records are kept 3 years.", 2), ("Invented.", 42))
    )
    async with serve(None, extractor=extractor) as (_, client):
        document_id = await ingest_pdf(client, "Leave is 28 days.", "Records are kept 3 years.")
        response = await client.post(
            f"/api/v1/documents/{document_id}/extract", json={"focus": "retention"}
        )

    assert response.status_code == 200
    body = response.json()
    assert [(f["fact"], f["page"]) for f in body["facts"]] == [
        ("Leave is 28 days.", 1),
        ("Records are kept 3 years.", 2),
    ]
    assert body["dropped_facts"] == 1, "the fact on a page that was never sent"
    assert body["pages_covered"] == [1, 2, 3]
    assert body["truncated"] is False
    assert body["char_budget"] == 24_000
    assert 0 < body["chars_sent"] <= body["char_budget"]
    assert body["cost_usd"] == pytest.approx((800 * 2 + 120 * 10) / 1e6)
    sent = extractor.documents[0]
    assert '<page number="1">' in sent
    assert "Focus: retention" in sent
    ledger = await _ledger(migrated_settings)
    assert [(row["kind"], Decimal(str(row["cost"]))) for row in ledger] == [
        ("extract", Decimal("0.0028"))
    ]


async def test_extraction_errors(serve: Serve, migrated_settings: Settings) -> None:
    async with serve(None) as (_, client):  # no key
        document_id = await ingest_pdf(client, "Text.")
        no_key = await client.post(f"/api/v1/documents/{document_id}/extract", json={})
        status = (await client.get("/api/v1/llm/status")).json()
    async with serve(None, extractor=ScriptedExtractor(_reply())) as (_, client):
        missing = await client.post(
            "/api/v1/documents/00000000-0000-4000-8000-000000000000/extract", json={}
        )
        too_long = await client.post(
            f"/api/v1/documents/{document_id}/extract", json={"focus": "x" * 301}
        )
    async with serve(None, extractor=ScriptedExtractor(_reply()), llm_daily_budget_usd=0.0001) as (
        _,
        client,
    ):
        over_budget = await client.post(f"/api/v1/documents/{document_id}/extract", json={})

    assert (no_key.status_code, no_key.json()["error"]["code"]) == (503, "llm_not_configured")
    assert status["extraction"] == {"configured": False, "char_budget": 24_000}
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "document_not_found")
    assert too_long.status_code == 422
    assert (over_budget.status_code, over_budget.json()["error"]["code"]) == (
        429,
        "llm_budget_exceeded",
    )
    assert await _ledger(migrated_settings) == []


@pytest.mark.parametrize(
    ("reply", "status", "code", "settled"),
    [
        (
            ExtractorReply(None, USAGE, "refusal", "claude-sonnet-5-5"),
            422,
            "extraction_refused",
            True,
        ),
        (
            ExtractorReply(None, USAGE, "max_tokens", "claude-sonnet-5-5"),
            502,
            "extraction_failed",
            True,
        ),
        (
            GenerationError("llm_unavailable", "Claude is unavailable.", True),
            502,
            "extraction_failed",
            False,
        ),
    ],
)
async def test_failed_extractions_are_reported_and_accounted(
    serve: Serve, migrated_settings: Settings, reply: Any, status: int, code: str, settled: bool
) -> None:
    async with serve(None, extractor=ScriptedExtractor(reply)) as (app, client):
        document_id = await ingest_pdf(client, "Text.")
        response = await client.post(f"/api/v1/documents/{document_id}/extract", json={})
        slots = app.state.chat_service.slots.active

    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert slots == 0
    ledger = await _ledger(migrated_settings)
    assert len(ledger) == 1
    # Known usage is settled; unknown usage keeps the conservative reservation.
    assert (ledger[0]["cost"] is not None) is settled
