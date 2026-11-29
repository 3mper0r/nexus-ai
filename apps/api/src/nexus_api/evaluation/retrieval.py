"""Retrieval evaluation through the real API (offline: embedding model + PostgreSQL).

The corpus is uploaded through ``POST /api/v1/documents`` and ingested by the real
pipeline (pypdf, chunking, embedding); each answerable question is then sent to
``POST /api/v1/search``. So the numbers measure what users get, with the configured
chunking and search settings, not a re-implementation of them.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from nexus_api.evaluation.dataset import Dataset
from nexus_api.evaluation.metrics import RetrievedChunk, aggregate, score_question

INGEST_TIMEOUT_S = 180


async def ingest(client: httpx.AsyncClient, dataset: Dataset) -> dict[str, str]:
    """Upload every dataset PDF and wait until ingested; return API id -> dataset id."""
    ids: dict[str, str] = {}
    for doc_id, pdf in dataset.pdfs.items():
        filename = dataset.documents[doc_id].filename
        response = await client.post(
            "/api/v1/documents", files={"file": (filename, pdf, "application/pdf")}
        )
        response.raise_for_status()
        ids[response.json()["id"]] = doc_id
    async with asyncio.timeout(INGEST_TIMEOUT_S):
        pending = set(ids)
        while pending:
            for api_id in sorted(pending):
                body = (await client.get(f"/api/v1/documents/{api_id}")).json()
                if body["status"] == "failed":
                    raise RuntimeError(f"ingestion failed for {ids[api_id]}: {body}")
                if body["status"] == "ready":
                    pending.discard(api_id)
            if pending:
                await asyncio.sleep(0.2)
    return ids


async def search(
    client: httpx.AsyncClient, question: str, top_k: int, ids: dict[str, str]
) -> list[RetrievedChunk]:
    response = await client.post("/api/v1/search", json={"query": question, "top_k": top_k})
    response.raise_for_status()
    return [
        RetrievedChunk(
            document=ids.get(hit["document_id"]),
            page_start=hit["page_start"],
            page_end=hit["page_end"],
            text=hit["text"],
            score=hit["score"],
        )
        for hit in response.json()["results"]
    ]


async def run_retrieval(
    client: httpx.AsyncClient,
    dataset: Dataset,
    *,
    top_k: int = 10,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ids = await ingest(client, dataset)
    rows = []
    details = []
    for question in dataset.questions:
        if not question.answerable:
            continue
        ranked = await search(client, question.question, top_k, ids)
        scores = score_question(question.gold, ranked)
        rows.append((question, scores))
        details.append(
            {
                "id": question.id,
                "category": question.category,
                "language": question.language,
                "scores": scores,
                "top": [
                    [c.document, c.page_start, c.page_end, round(c.score, 4)] for c in ranked[:3]
                ],
            }
        )
    return {
        "kind": "retrieval",
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": {
            "version": dataset.version,
            "pdfs": dataset.manifest()["pdfs"],
        },
        "settings": {"top_k": top_k, **(settings or {})},
        "summary": aggregate(rows),
        "questions": details,
    }


def write_report(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
