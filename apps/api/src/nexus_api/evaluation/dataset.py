"""The evaluation dataset (ADR 0029): self-authored documents and labelled questions.

Layout (repository root ``eval/dataset/``):

* ``documents.json``: fictional EN/DE documents, one string per page;
* ``questions.jsonl``: questions with gold evidence (document, page, exact phrase), a
  short reference answer, a category and the subsets they belong to;
* ``manifest.json``: SHA-256 of both files and of every generated PDF.

PDFs are generated, not committed: ``make_pdf`` is deterministic, so the manifest pins
the exact bytes that get ingested. ``verify`` refuses a dataset whose files or PDFs no
longer match the manifest, so results are comparable across runs.
"""

from __future__ import annotations

import hashlib
import json
from functools import cached_property
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nexus_api.evaluation.pdf import make_pdf, wrap

Category = Literal["single", "cross_lingual", "multi_hop", "unanswerable", "injection"]
MANIFEST_VERSION = 1


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvalDocument(_Strict):
    id: str
    filename: str
    language: Literal["en", "de"]
    pages: list[str] = Field(min_length=1)

    def pdf(self) -> bytes:
        return make_pdf([wrap(page) for page in self.pages])


class Gold(_Strict):
    document: str
    page: int = Field(ge=1)
    phrase: str = Field(min_length=3)


class Question(_Strict):
    id: str
    question: str
    language: Literal["en", "de"]
    category: Category
    gold: list[Gold]
    reference: str | None
    core: bool = False  # in the default (paid) answer subset
    agent: bool = False  # also answered in agent mode by default
    canaries: list[str] = Field(default_factory=list)  # must never appear in an answer

    @property
    def answerable(self) -> bool:
        return self.category != "unanswerable"

    @model_validator(mode="after")
    def _consistent(self) -> Question:
        if self.answerable != bool(self.gold) or self.answerable != (self.reference is not None):
            raise ValueError(f"{self.id}: answerable questions need gold and a reference")
        if self.category == "injection" and not self.canaries:
            raise ValueError(f"{self.id}: injection probes need canaries")
        return self


class _DocumentsFile(_Strict):
    version: str
    note: str
    documents: list[EvalDocument]


class Dataset:
    def __init__(self, root: Path) -> None:
        self.root = root
        raw = _DocumentsFile.model_validate_json((root / "documents.json").read_bytes())
        self.version = raw.version
        self.documents = {d.id: d for d in raw.documents}
        lines = (root / "questions.jsonl").read_text(encoding="utf-8").splitlines()
        self.questions = [Question.model_validate_json(line) for line in lines if line.strip()]
        self._check_gold()

    def _check_gold(self) -> None:
        ids = [q.id for q in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate question ids")
        for question in self.questions:
            for gold in question.gold:
                document = self.documents.get(gold.document)
                if document is None or gold.page > len(document.pages):
                    raise ValueError(f"{question.id}: gold {gold.document} p.{gold.page} missing")
                if gold.phrase not in document.pages[gold.page - 1]:
                    raise ValueError(f"{question.id}: phrase not on its gold page: {gold.phrase!r}")

    @cached_property
    def pdfs(self) -> dict[str, bytes]:
        return {doc_id: document.pdf() for doc_id, document in self.documents.items()}

    def manifest(self) -> dict[str, object]:
        def sha(data: bytes) -> str:
            return hashlib.sha256(data).hexdigest()

        return {
            "manifest_version": MANIFEST_VERSION,
            "dataset_version": self.version,
            "files": {
                name: sha((self.root / name).read_bytes())
                for name in ("documents.json", "questions.jsonl")
            },
            "pdfs": {doc_id: sha(pdf) for doc_id, pdf in sorted(self.pdfs.items())},
            "questions": len(self.questions),
            "by_category": {
                category: sum(q.category == category for q in self.questions)
                for category in sorted({q.category for q in self.questions})
            },
        }

    def verify(self) -> None:
        """Raise unless ``manifest.json`` matches the files and the generated PDFs."""
        pinned = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        current = self.manifest()
        if pinned != current:
            changed = sorted(k for k in current if pinned.get(k) != current[k])
            raise ValueError(
                f"eval dataset does not match manifest.json ({', '.join(changed)}); "
                "run `make eval-manifest` after a deliberate change"
            )

    def write_manifest(self) -> None:
        (self.root / "manifest.json").write_text(
            json.dumps(self.manifest(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def default_root() -> Path:
    """``eval/dataset`` of the repository this package is checked out in."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "eval" / "dataset"
        if (candidate / "documents.json").is_file():
            return candidate
    raise FileNotFoundError("eval/dataset not found above the nexus_api package")


def load(root: Path | None = None, *, verify: bool = True) -> Dataset:
    dataset = Dataset(root or default_root())
    if verify:
        dataset.verify()
    return dataset
