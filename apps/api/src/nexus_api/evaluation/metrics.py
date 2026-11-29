"""Deterministic retrieval metrics against phrase-level gold evidence (ADR 0029).

A retrieved chunk is **relevant** to a gold item when it comes from the gold document,
its page range contains the gold page, and its text contains the gold phrase
(whitespace and case normalised). Labelling by phrase instead of chunk id keeps the gold
valid when chunking changes, while still checking the exact evidence.

Per question (answerable ones only), for ``k`` in ``KS``:

* ``hit@k``: at least one relevant chunk in the top k;
* ``recall@k``: share of gold items covered by the top k (multi-hop questions have
  several);
* ``mrr``: reciprocal rank of the first relevant chunk (0 when none in the list);
* ``ndcg@10``: a chunk gains the number of gold items it covers that no higher-ranked
  chunk covered. The ideal ranking has one chunk per evidence page (gold items on the
  same document page can share a chunk), largest first. (The first version gained at
  most 1 per chunk against an ideal of one item per rank, so a perfect top chunk that
  covers two same-page items scored 0.61: audit finding, mh-03 and mh-04.)
* ``page_accuracy``: the top chunk is from a gold document and spans a gold page
  (what a page citation built from it would get right).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from statistics import fmean
from typing import Any

from nexus_api.evaluation.dataset import Gold, Question

KS = (1, 3, 5, 10)
_SPACE = re.compile(r"\s+")


def normalise(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    document: str | None  # dataset document id; None for a document outside the dataset
    page_start: int
    page_end: int
    text: str
    score: float = 0.0


def matches(chunk: RetrievedChunk, gold: Gold) -> bool:
    return (
        chunk.document == gold.document
        and chunk.page_start <= gold.page <= chunk.page_end
        and normalise(gold.phrase) in normalise(chunk.text)
    )


def score_question(gold: Sequence[Gold], ranked: Sequence[RetrievedChunk]) -> dict[str, float]:
    if not gold:
        raise ValueError("retrieval metrics need gold evidence")
    covers = [{i for i, item in enumerate(gold) if matches(chunk, item)} for chunk in ranked]
    scores: dict[str, float] = {}
    for k in KS:
        covered = set().union(*covers[:k]) if covers[:k] else set()
        scores[f"hit@{k}"] = float(bool(covered))
        scores[f"recall@{k}"] = len(covered) / len(gold)
    first = next((rank for rank, items in enumerate(covers, start=1) if items), None)
    scores["mrr"] = 1.0 / first if first else 0.0

    seen: set[int] = set()
    dcg = 0.0
    for rank, items in enumerate(covers[:10], start=1):
        dcg += len(items - seen) / math.log2(rank + 1)
        seen |= items
    pages = sorted(Counter((item.document, item.page) for item in gold).values(), reverse=True)
    ideal = sum(size / math.log2(rank + 1) for rank, size in enumerate(pages[:10], start=1))
    # A chunk spanning two evidence pages can beat the per-page ideal: cap at 1.
    scores["ndcg@10"] = min(1.0, dcg / ideal)

    gold_pages = {(item.document, item.page) for item in gold}
    top = ranked[0] if ranked else None
    scores["page_accuracy"] = float(
        top is not None
        and any(
            (top.document, page) in gold_pages for page in range(top.page_start, top.page_end + 1)
        )
    )
    return scores


def aggregate(rows: Iterable[tuple[Question, dict[str, float]]]) -> dict[str, Any]:
    """Means overall, per category and per question language."""
    rows = list(rows)

    def mean_of(subset: list[dict[str, float]]) -> dict[str, float]:
        if not subset:
            return {}
        return {key: round(fmean(r[key] for r in subset), 4) for key in subset[0]}

    def group(key: str) -> dict[str, Any]:
        values = sorted({getattr(q, key) for q, _ in rows})
        return {
            value: {"n": sum(getattr(q, key) == value for q, _ in rows)}
            | mean_of([s for q, s in rows if getattr(q, key) == value])
            for value in values
        }

    return {
        "overall": {"n": len(rows)} | mean_of([s for _, s in rows]),
        "by_category": group("category"),
        "by_language": group("language"),
    }
