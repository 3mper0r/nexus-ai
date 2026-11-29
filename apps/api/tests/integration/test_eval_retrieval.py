"""Retrieval evaluation with the real model (markers ``integration`` + ``model``; ADR 0029).

Runs in ``model.yml`` and through ``make eval-retrieval``. The thresholds sit a margin
below the measured baseline (docs/milestones/m4-report.md), so a real regression fails
while near-tie flips between machines do not (model, data and settings are pinned).
``EVAL_REPORT=path`` also writes the full report.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from nexus_api.core.config import Settings
from nexus_api.embeddings.base import Embedder
from nexus_api.evaluation import dataset as eval_dataset
from nexus_api.evaluation.retrieval import run_retrieval, write_report
from nexus_api.main import create_app
from tests.conftest import ClientFactory, wait_until_accepting
from tests.integration.harness import clean_chat_tables

pytestmark = [pytest.mark.integration, pytest.mark.model]

# Minimums. Baseline 2026-11-29 (34 answerable questions): hit@5 1.0, recall@10 1.0,
# MRR 0.932, nDCG@10 0.951 (corrected definition), page accuracy 0.882; cross-lingual
# hit@5 1.0. The margins allow about two near-tie flips (floating point differs across
# CPUs), not a real regression.
THRESHOLDS = {
    "overall": {
        "hit@5": 0.94,
        "recall@10": 0.95,
        "mrr": 0.85,
        "ndcg@10": 0.88,
        "page_accuracy": 0.80,
    },
    "cross_lingual": {"hit@5": 0.83},
}


async def test_retrieval_meets_thresholds(
    migrated_settings: Settings, client_for: ClientFactory, e5_embedder: Embedder
) -> None:
    await clean_chat_tables(migrated_settings)
    dataset = eval_dataset.load()  # verifies the manifest: hash-pinned inputs
    app = create_app(migrated_settings, embedder=e5_embedder)
    try:
        async with client_for(app) as client:
            await wait_until_accepting(app)
            report = await run_retrieval(
                client,
                dataset,
                settings={
                    "embedding_model": e5_embedder.model_id,
                    "chunk_tokens": migrated_settings.chunk_tokens,
                    "chunk_overlap_tokens": migrated_settings.chunk_overlap_tokens,
                },
            )
    finally:
        # The corpus would otherwise compete with other real-model tests' documents.
        await clean_chat_tables(migrated_settings)
    if path := os.environ.get("EVAL_REPORT"):
        write_report(report, Path(path))

    summary = report["summary"]
    assert summary["overall"]["n"] == sum(q.answerable for q in dataset.questions)
    failures = []
    for group, minimums in THRESHOLDS.items():
        values = summary["overall"] if group == "overall" else summary["by_category"][group]
        failures += [
            f"{group} {metric} {values[metric]} < {minimum}"
            for metric, minimum in minimums.items()
            if values[metric] < minimum
        ]
    assert not failures, failures
