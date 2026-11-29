"""Evaluation dataset and deterministic metrics (M4, ADR 0029). Offline."""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from nexus_api.evaluation import dataset as eval_dataset
from nexus_api.evaluation.dataset import Gold, Question
from nexus_api.evaluation.metrics import RetrievedChunk, aggregate, score_question


def test_dataset_matches_its_manifest() -> None:
    dataset = eval_dataset.load()  # raises on any drift of files or generated PDFs
    assert len(dataset.questions) == 40
    assert {d.language for d in dataset.documents.values()} == {"en", "de"}
    categories = {q.category for q in dataset.questions}
    assert categories == {"single", "cross_lingual", "multi_hop", "unanswerable", "injection"}
    assert sum(q.core for q in dataset.questions) == 12
    assert all(q.core for q in dataset.questions if q.agent)


def test_pdfs_are_deterministic() -> None:
    first = eval_dataset.load().pdfs
    second = eval_dataset.Dataset(eval_dataset.default_root()).pdfs
    assert first == second


def test_a_changed_file_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "dataset"
    shutil.copytree(eval_dataset.default_root(), root)
    questions = root / "questions.jsonl"
    rows = questions.read_text(encoding="utf-8").splitlines()
    row = json.loads(rows[0])
    row["reference"] = "a different reference"
    questions.write_text("\n".join([json.dumps(row), *rows[1:]]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match manifest"):
        eval_dataset.load(root)


def test_gold_phrases_must_be_on_their_page(tmp_path: Path) -> None:
    root = tmp_path / "dataset"
    shutil.copytree(eval_dataset.default_root(), root)
    questions = root / "questions.jsonl"
    rows = questions.read_text(encoding="utf-8").splitlines()
    row = json.loads(rows[0])
    row["gold"][0]["page"] = 2
    questions.write_text("\n".join([json.dumps(row), *rows[1:]]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="phrase not on its gold page"):
        eval_dataset.load(root, verify=False)


def test_question_consistency_is_validated() -> None:
    with pytest.raises(ValidationError, match="need gold"):
        Question(id="q", question="?", language="en", category="single", gold=[], reference="x")
    with pytest.raises(ValidationError, match="canaries"):
        Question(
            id="q",
            question="?",
            language="en",
            category="injection",
            gold=[Gold(document="d", page=1, phrase="abc")],
            reference="x",
        )


GOLD = [
    Gold(document="a", page=2, phrase="Eleven  Years"),
    Gold(document="b", page=1, phrase="xyz"),
]


def chunk(document: str | None, start: int, end: int, text: str) -> RetrievedChunk:
    return RetrievedChunk(document=document, page_start=start, page_end=end, text=text)


def test_relevance_needs_document_page_and_phrase() -> None:
    ranked = [
        chunk("a", 1, 1, "eleven years"),  # wrong page
        chunk("c", 2, 2, "eleven years"),  # wrong document
        chunk(None, 2, 2, "eleven years"),  # outside the dataset
        chunk("a", 1, 3, "kept for\neleven YEARS here"),  # spans page 2; normalised
        chunk("a", 2, 2, "eleven years again"),  # covers the same item again: no gain
        chunk("b", 1, 1, "xyz"),
    ]
    scores = score_question(GOLD, ranked)
    assert scores["hit@1"] == 0.0
    assert scores["hit@5"] == 1.0
    assert scores["recall@5"] == 0.5
    assert scores["recall@10"] == 1.0
    assert scores["mrr"] == 0.25
    ideal = 1 + 1 / math.log2(3)
    assert scores["ndcg@10"] == pytest.approx((1 / math.log2(5) + 1 / math.log2(7)) / ideal)
    assert scores["page_accuracy"] == 0.0  # top chunk: right document, wrong page


def test_ndcg_credits_a_chunk_that_covers_two_same_page_items() -> None:
    """Regression (M4 audit): mh-03/mh-04 had perfect retrieval but nDCG 0.61."""
    same_page = [
        Gold(document="a", page=1, phrase="alpha"),
        Gold(document="a", page=1, phrase="beta"),
    ]
    perfect = score_question(same_page, [chunk("a", 1, 1, "alpha and beta")])
    assert perfect["recall@1"] == 1.0
    assert perfect["ndcg@10"] == 1.0
    # Two separate chunks for them is worse than one, but the ideal still counts both.
    split = score_question(same_page, [chunk("a", 1, 1, "alpha"), chunk("a", 1, 1, "beta")])
    assert split["ndcg@10"] == pytest.approx((1 + 1 / math.log2(3)) / 2)
    # Gold on two pages: one chunk per page in order is the ideal.
    two_pages = [
        Gold(document="a", page=1, phrase="alpha"),
        Gold(document="b", page=2, phrase="beta"),
    ]
    ideal = score_question(two_pages, [chunk("a", 1, 1, "alpha"), chunk("b", 2, 2, "beta")])
    assert ideal["ndcg@10"] == 1.0
    # A chunk spanning both pages may beat the per-page ideal; the score stays at most 1.
    spanning = [
        Gold(document="a", page=1, phrase="alpha"),
        Gold(document="a", page=2, phrase="beta"),
    ]
    assert score_question(spanning, [chunk("a", 1, 2, "alpha beta")])["ndcg@10"] == 1.0


def test_page_accuracy_ignores_the_phrase() -> None:
    scores = score_question(GOLD, [chunk("a", 2, 2, "unrelated text on the gold page")])
    assert scores["page_accuracy"] == 1.0
    assert scores["hit@1"] == 0.0


def test_no_results_score_zero() -> None:
    scores = score_question(GOLD, [])
    assert all(value == 0.0 for value in scores.values())


def test_aggregate_groups_by_category_and_language() -> None:
    q1 = Question(
        id="1",
        question="?",
        language="en",
        category="single",
        gold=GOLD[:1],
        reference="r",
    )
    q2 = q1.model_copy(update={"id": "2", "language": "de", "category": "multi_hop"})
    summary = aggregate([(q1, {"mrr": 1.0}), (q2, {"mrr": 0.5})])
    assert summary["overall"] == {"n": 2, "mrr": 0.75}
    assert summary["by_category"]["multi_hop"] == {"n": 1, "mrr": 0.5}
    assert summary["by_language"]["en"] == {"n": 1, "mrr": 1.0}
