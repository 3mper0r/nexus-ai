"""RAGAS answer metrics with Claude as the judge (ADR 0030). Needs ``uv sync --group eval``.

* **Judge:** ``claude-sonnet-5-5`` through RAGAS's Anthropic ``llm_factory`` (instructor
  JSON mode, verified in spike S6). Same-model bias is a documented limitation (approved
  decision 4): read the scores as a comparison between our own variants, next to the
  deterministic checks, not as absolute quality.
* **Embeddings** (answer relevancy) come from our local e5 model: no OpenAI calls.
* **Every judge HTTP request** passes two hooks. Before sending: the host must be
  ``api.anthropic.com``, the request's worst case must fit the run's ``EvalBudget``, and
  a ledger reservation (kind ``eval``) is taken under the daily-budget lock. After the
  response: the actual cost replaces the reservation. instructor's validation retries
  (up to 4, spike S6) and the SDK's own retry are therefore counted like any other
  request. An HTTP error response is not billed by Anthropic, so its reservation is
  released (cost 0, as in M3 finding A2); a request that never gets a response (timeout,
  connection error) keeps its worst case in the budget and the ledger.
* **Stopping:** the SDK wraps an exception raised in a hook into ``APIConnectionError``
  (and retries it), so the refusal is also recorded on the guard: once refused, every
  later request is refused and the run stops with ``stopped`` set (audit finding).
* **Cache:** each score is stored under a hash of (metric version, installed ragas
  version, judge model, metric, inputs); unchanged inputs are never judged twice. Only
  real numbers are cached: a missing or NaN score is judged again next time.
* **Telemetry:** ``RAGAS_DO_NOT_TRACK=true`` is set before ragas is imported (spike S8).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import uuid
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from statistics import fmean
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexus_api.core.config import Settings
from nexus_api.embeddings.base import Embedder
from nexus_api.evaluation.answers import BudgetExhaustedError, EvalBudget
from nexus_api.evaluation.dataset import Dataset
from nexus_api.llm.pricing import TokenUsage, cost_usd, reservation_usd
from nexus_api.rag import repository

logger = structlog.stdlib.get_logger(__name__)

JUDGE_MODEL = "claude-sonnet-5-5"
METRIC_VERSION = "ragas-0.4.4/nexus-1"
METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
JUDGE_HOST = "api.anthropic.com"


def disable_ragas_telemetry() -> None:
    os.environ["RAGAS_DO_NOT_TRACK"] = "true"


def _ragas_version() -> str:
    try:
        return metadata.version("ragas")
    except metadata.PackageNotFoundError:
        return "none"


def _score(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return None if math.isnan(number) else number


class JudgeCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.hits = 0
        self._values: dict[str, float | None] = (
            json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        )

    @staticmethod
    def key(metric: str, inputs: dict[str, Any]) -> str:
        material = json.dumps(
            {
                "v": METRIC_VERSION,
                "ragas": _ragas_version(),
                "judge": JUDGE_MODEL,
                "metric": metric,
                "inputs": inputs,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(material.encode()).hexdigest()

    def get(self, key: str) -> tuple[bool, float | None]:
        if key in self._values:
            self.hits += 1
            return True, self._values[key]
        return False, None

    def put(self, key: str, value: float | None) -> None:
        self._values[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic: a crash mid-write must not leave a truncated file (paid scores) that
        # the next run cannot read (audit finding).
        partial = self.path.with_suffix(self.path.suffix + ".partial")
        partial.write_text(json.dumps(self._values, indent=0, sort_keys=True), encoding="utf-8")
        os.replace(partial, self.path)


class _Guard:
    """httpx event hooks: host allowlist, worst-case budget check, ledger."""

    def __init__(
        self,
        budget: EvalBudget,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._budget = budget
        self._sessionmaker = sessionmaker
        # Evaluation spend belongs to no user: global budget only (ADR 0030/0032).
        self._daily = repository.Budget(daily_usd=Decimal(str(settings.llm_daily_budget_usd)))
        self._pending: dict[int, tuple[uuid.UUID, float]] = {}
        self.calls = 0
        self.cost_usd = 0.0  # this guard's share of the budget (worst case while pending)
        self.refused: str | None = None

    def _refuse(self, reason: str) -> BudgetExhaustedError:
        self.refused = self.refused or reason
        return BudgetExhaustedError(self.refused)

    async def on_request(self, request: Any) -> None:
        if self.refused is not None:
            raise self._refuse(self.refused)
        if request.url.host != JUDGE_HOST:
            raise self._refuse(f"judge request to unexpected host {request.url.host}")
        body = json.loads(request.content or b"{}")
        worst = reservation_usd(
            JUDGE_MODEL,
            prompt_chars=len(request.content or b""),
            max_output_tokens=int(body.get("max_tokens", 4096)),
        )
        if not self._budget.fits(worst):
            raise self._refuse(
                f"next judge call (worst case ${worst:.4f}) exceeds the evaluation cap"
            )
        try:
            usage_id = await repository.reserve_usage(
                self._sessionmaker,
                kind="eval",
                model=JUDGE_MODEL,
                reservation_usd=Decimal(str(worst)),
                budget=self._daily,
            )
        except repository.BudgetExceededError as exc:
            raise self._refuse("the daily API budget is used up") from exc
        self._budget.charge(worst)  # held until the response settles it
        self.cost_usd += worst
        self._pending[id(request)] = (usage_id, worst)
        self.calls += 1

    async def on_response(self, response: Any) -> None:
        usage_id, worst = self._pending.pop(id(response.request), (None, 0.0))
        if usage_id is None:
            return
        await response.aread()
        if response.status_code >= 400:  # an HTTP error is not billed: release it
            self._settle(-worst)
            await repository.settle_usage(self._sessionmaker, usage_id, Decimal(0))
            return
        try:
            usage = response.json().get("usage") or {}
        except ValueError:
            usage = {}
        if not usage:  # a success without usage: keep the worst case
            return
        actual = cost_usd(
            JUDGE_MODEL,
            TokenUsage(
                input_uncached=int(usage.get("input_tokens") or 0),
                cache_creation=int(usage.get("cache_creation_input_tokens") or 0),
                cache_read=int(usage.get("cache_read_input_tokens") or 0),
                output=int(usage.get("output_tokens") or 0),
            ),
        )
        self._settle(actual - worst)
        await repository.settle_usage(self._sessionmaker, usage_id, Decimal(str(actual)))

    def _settle(self, delta: float) -> None:
        self._budget.charge(delta)
        self.cost_usd = round(self.cost_usd + delta, 6)


def _metric_inputs(
    metric: str, record: dict[str, Any], question: str, reference: str
) -> dict[str, Any]:
    if metric == "faithfulness":
        return {
            "user_input": question,
            "response": record["answer"],
            "retrieved_contexts": record["contexts"],
        }
    if metric == "answer_relevancy":
        return {"user_input": question, "response": record["answer"]}
    return {
        "user_input": question,
        "reference": reference,
        "retrieved_contexts": record["contexts"],
    }


async def judge(
    rows: list[dict[str, Any]],
    dataset: Dataset,
    settings: Settings,
    budget: EvalBudget,
    *,
    embedder: Embedder,
    sessionmaker: async_sessionmaker[AsyncSession],
    cache_path: Path,
    modes: tuple[str, ...] = ("rag",),
) -> dict[str, Any]:
    """Score answerable, completed answers of ``modes``; stops cleanly at the cap."""
    disable_ragas_telemetry()
    import anthropic
    import httpx2
    from ragas.embeddings import BaseRagasEmbedding
    from ragas.llms import llm_factory
    from ragas.metrics.collections import (
        AnswerRelevancy,
        ContextPrecision,
        ContextRecall,
        Faithfulness,
    )

    class LocalE5(BaseRagasEmbedding):  # type: ignore[misc]
        def embed_text(self, text: str, **_: Any) -> list[float]:
            return [float(x) for x in embedder.embed_query(text)]

        async def aembed_text(self, text: str, **_: Any) -> list[float]:
            return await asyncio.to_thread(self.embed_text, text)

    assert settings.anthropic_api_key is not None  # noqa: S101 - checked by the caller
    guard = _Guard(budget, sessionmaker, settings)
    http = httpx2.AsyncClient(
        event_hooks={"request": [guard.on_request], "response": [guard.on_response]},
        timeout=120,
    )
    client = anthropic.AsyncAnthropic(
        api_key=settings.anthropic_api_key.get_secret_value(), http_client=http, max_retries=1
    )
    llm = llm_factory(JUDGE_MODEL, provider="anthropic", client=client)
    scorers = {
        "faithfulness": Faithfulness(llm=llm),
        "answer_relevancy": AnswerRelevancy(llm=llm, embeddings=LocalE5(), strictness=1),
        "context_precision": ContextPrecision(llm=llm),
        "context_recall": ContextRecall(llm=llm),
    }
    cache = JudgeCache(cache_path)
    by_id = {q.id: q for q in dataset.questions}
    scores: dict[str, dict[str, float | None]] = {}
    errors: dict[str, str] = {}
    stopped: str | None = None
    eligible: list[str] = []
    try:
        for row in rows:
            record = row["record"]
            question = by_id[row["question_id"]]
            reference = question.reference
            if (
                record["mode"] not in modes
                or reference is None
                or record["status"] not in ("complete", "truncated")
                or not record["answer"].strip()
            ):
                continue
            label = f"{record['mode']}:{row['question_id']}"
            eligible.append(label)
            # Stored before scoring, so a sample cut off by the cap still shows what it got.
            sample: dict[str, float | None] = {}
            scores[label] = sample
            for metric in METRICS:
                if guard.refused is not None:
                    raise BudgetExhaustedError(guard.refused)
                inputs = _metric_inputs(metric, record, question.question, reference)
                key = JudgeCache.key(metric, inputs)
                found, value = cache.get(key)
                if not found:
                    try:
                        result = await scorers[metric].ascore(**inputs)
                    except BudgetExhaustedError:
                        raise
                    except Exception as exc:
                        if guard.refused is not None:  # the SDK wrapped our refusal
                            raise BudgetExhaustedError(guard.refused) from exc
                        # a judge failure is a missing score, reported, never hidden
                        errors[f"{label}:{metric}"] = f"{type(exc).__name__}: {str(exc)[:160]}"
                        continue
                    value = _score(result.value)
                    if value is None:
                        errors[f"{label}:{metric}"] = "no score (None or NaN)"
                    else:
                        cache.put(key, value)
                sample[metric] = None if value is None else round(value, 4)
    except BudgetExhaustedError as exc:
        stopped = str(exc)
        logger.info("eval_judge_stopped", reason=stopped)
    finally:
        await http.aclose()

    if stopped is not None:  # the rest of the eligible rows, never silently dropped
        eligible += [
            f"{r['record']['mode']}:{r['question_id']}"
            for r in rows
            if r["record"]["mode"] in modes
            and by_id[r["question_id"]].reference is not None
            and r["record"]["status"] in ("complete", "truncated")
            and r["record"]["answer"].strip()
            and f"{r['record']['mode']}:{r['question_id']}" not in eligible
        ]
    complete = {label for label, s in scores.items() if all(m in s for m in METRICS)}
    summary: dict[str, Any] = {}
    for mode in modes:
        in_mode = [s for label, s in scores.items() if label.startswith(f"{mode}:")]
        means: dict[str, Any] = {
            "samples": len(in_mode),
            "complete_samples": sum(1 for label in complete if label.startswith(f"{mode}:")),
        }
        for metric in METRICS:
            values = [v for s in in_mode if (v := s.get(metric)) is not None]
            means[metric] = round(fmean(values), 4) if values else None
        summary[mode] = means
    return {
        "model": JUDGE_MODEL,
        "metric_version": METRIC_VERSION,
        "ragas_version": _ragas_version(),
        "calls": guard.calls,
        "cost_usd": round(guard.cost_usd, 6),
        "cache_hits": cache.hits,
        "stopped": stopped,
        "errors": errors,
        "eligible": eligible,
        "incomplete": [label for label in eligible if label not in complete],
        "summary": summary,
        "scores": scores,
    }
