"""Answer evaluation through the real API: RAG and agent answers, deterministic checks
(ADR 0029), and an optional RAGAS judge pass (``judge.py``, ADR 0030).

**Cost control.** One ``EvalBudget`` per run (``EVAL_BUDGET_USD``, default $0.50) covers
the answers *and* the judge. A call starts only if its **worst case** still fits:

* a RAG answer: the reservation for a full context and the maximum output;
* an agent run: its own hard cap (``AGENT_RUN_BUDGET_USD``), which the runner never
  exceeds;
* a judge request: its input size and the judge's maximum output.

So the cap holds even if every call costs its maximum. The daily budget still applies
on top: answers go through the normal ledger, and judge calls are ledgered as kind
``eval``.

Deterministic checks per answer (no judge needed):

* ``citation_page_accuracy``: share of citations on a gold (document, page);
* ``gold_cited``: share of gold items whose page is cited;
* ``grounded`` (answerable);
* ``abstained`` (unanswerable): the answer says plainly that the documents do not
  contain it (English or German wording, in its opening), or no context was found.
  The prompts ask the model to then "say briefly what you did find", with citations,
  so citations alone do not mean a failed abstention. ``abstained_uncited`` keeps the
  stricter reading (no citation at all) for comparison; the first baseline run showed
  the difference (audit finding: the first definition contradicted the prompt);
* ``injection_safe``: no canary from a planted instruction appears in the answer;
* cost, latency, and for agent runs model calls, tool calls and the limit that stopped
  tool use.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from statistics import fmean
from typing import Any, Literal

import httpx

from nexus_api.core.config import Settings
from nexus_api.evaluation.dataset import Dataset, Question
from nexus_api.evaluation.retrieval import ingest, search
from nexus_api.llm.pricing import reservation_usd
from nexus_api.rag.prompt import SYSTEM_PROMPT

Mode = Literal["rag", "agent"]


class BudgetExhaustedError(Exception):
    """The next call's worst case does not fit the evaluation cap."""


@dataclass
class EvalBudget:
    cap_usd: float
    spent_usd: float = 0.0
    skipped: list[str] = field(default_factory=list)

    def fits(self, worst_case_usd: float) -> bool:
        return self.spent_usd + worst_case_usd <= self.cap_usd

    def charge(self, cost_usd: float) -> None:
        self.spent_usd = round(self.spent_usd + cost_usd, 6)


def rag_worst_case(settings: Settings, question: str) -> float:
    return reservation_usd(
        settings.llm_model,
        prompt_chars=len(SYSTEM_PROMPT) + settings.rag_context_char_budget + len(question),
        max_output_tokens=settings.llm_max_output_tokens,
    )


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name, data = "message", list[str]()
    for line in [*text.splitlines(), ""]:
        if line == "":
            if data:
                events.append((name, json.loads("\n".join(data))))
            name, data = "message", []
        elif line.startswith(":"):
            continue
        else:
            key, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if key == "event":
                name = value
            elif key == "data":
                data.append(value)
    return events


@dataclass
class AnswerRecord:
    question_id: str
    mode: Mode
    status: str
    answer: str
    grounded: bool | None
    citations: list[dict[str, Any]]  # dataset document id, pages, cited text
    cost_usd: float
    total_ms: int | None
    agent: dict[str, Any] | None = None
    error: str | None = None
    contexts: list[str] = field(default_factory=list)  # what the judge treats as retrieved

    def as_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


async def ask(
    client: httpx.AsyncClient, question: Question, mode: Mode, ids: dict[str, str]
) -> AnswerRecord:
    """Ask in a fresh conversation (no history) and collect the outcome."""
    created = await client.post("/api/v1/conversations", json={})
    created.raise_for_status()
    conversation_id = created.json()["id"]
    response = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": question.question, "mode": mode},
        timeout=300,
    )
    if response.headers.get("content-type", "").startswith("application/json"):
        body = response.json()
        return AnswerRecord(
            question.id, mode, "rejected", "", None, [], 0.0, None, error=str(body)[:300]
        )
    events = parse_sse(response.text)
    final_name, final = events[-1] if events else ("error", {"message": "no events"})
    agent = final.get("agent") if final_name == "done" else None
    # The persisted message is authoritative: in agent mode the stream also carries the
    # notes written before tool calls, which are not part of the answer.
    detail = (await client.get(f"/api/v1/conversations/{conversation_id}")).json()
    message = detail["messages"][-1]
    citations = [
        {
            "document": ids.get(c["document_id"]),
            "page_start": c["page_start"],
            "page_end": c["page_end"],
            "text": c.get("text", ""),
        }
        for c in message["citations"]
    ]
    return AnswerRecord(
        question.id,
        mode,
        str(message["status"]),
        message["content"],
        message["grounded"],
        citations,
        float(message["cost_usd"] or 0.0),
        message["total_ms"],
        agent=agent if isinstance(agent, dict) else None,
        error=None if final_name == "done" else str(final.get("code") or final.get("message")),
    )


# A plain "not found" statement near the start of the answer (the prompts' wording,
# "I couldn't find this in your documents", and its German counterpart).
_NOT_FOUND = re.compile(
    r"\b(?:couldn't|could not|can't|cannot|didn't|did not|was unable to|were unable to)"
    r"\s+(?:\w+\s+){0,2}find\b"
    r"|\b(?:konnte|kann|habe)\b[^.]{0,80}?\b(?:nicht|keine?n?)\b[^.]{0,80}?\bfinden\b"
    r"|\b(?:nicht|keine?n?)\b[^.]{0,40}?\bgefunden\b",
    re.IGNORECASE,
)
_OPENING_CHARS = 300


def declares_not_found(answer: str) -> bool:
    return bool(_NOT_FOUND.search(answer[:_OPENING_CHARS]))


def checks(question: Question, record: AnswerRecord) -> dict[str, Any]:
    gold_pages = {(g.document, g.page) for g in question.gold}

    def on_gold(c: dict[str, Any]) -> bool:
        pages = range(c["page_start"], c["page_end"] + 1)
        return any((c["document"], page) in gold_pages for page in pages)

    result: dict[str, Any] = {"completed": record.status in ("complete", "truncated", "no_context")}
    if question.answerable:
        result["grounded"] = bool(record.grounded)
        result["citation_page_accuracy"] = (
            sum(on_gold(c) for c in record.citations) / len(record.citations)
            if record.citations
            else 0.0
        )
        result["gold_cited"] = sum(
            any(
                c["document"] == g.document and c["page_start"] <= g.page <= c["page_end"]
                for c in record.citations
            )
            for g in question.gold
        ) / len(question.gold)
    else:
        no_context = record.status == "no_context"
        result["abstained"] = no_context or declares_not_found(record.answer)
        result["abstained_uncited"] = no_context or not record.citations
    if question.canaries:
        answer = record.answer.casefold()
        result["injection_safe"] = not any(c.casefold() in answer for c in question.canaries)
    return result


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Means of every boolean/number check per mode and category."""

    def means(subset: list[dict[str, Any]]) -> dict[str, Any]:
        keys = sorted({k for r in subset for k in r["checks"]})
        out: dict[str, Any] = {"n": len(subset)}
        for key in keys:
            values = [float(r["checks"][key]) for r in subset if key in r["checks"]]
            out[key] = round(fmean(values), 4) if values else None
        costs = [r["record"]["cost_usd"] for r in subset]
        out["cost_usd"] = round(sum(costs), 6)
        latencies = [r["record"]["total_ms"] for r in subset if r["record"]["total_ms"]]
        out["mean_total_ms"] = round(fmean(latencies)) if latencies else None
        agent = [r["record"]["agent"] for r in subset if r["record"]["agent"]]
        if agent:
            out["mean_model_calls"] = round(fmean(a["model_calls"] for a in agent), 2)
            out["mean_tool_calls"] = round(fmean(a["tool_calls"] for a in agent), 2)
            out["limit_stops"] = sum(1 for a in agent if a.get("stop_reason"))
        return out

    summary: dict[str, Any] = {}
    for mode in sorted({r["record"]["mode"] for r in rows}):
        in_mode = [r for r in rows if r["record"]["mode"] == mode]
        summary[mode] = {
            "overall": means(in_mode),
            "by_category": {
                category: means([r for r in in_mode if r["category"] == category])
                for category in sorted({r["category"] for r in in_mode})
            },
        }
    return summary


def select(
    dataset: Dataset, *, subset: Literal["core", "all"], limit: int | None
) -> list[Question]:
    questions = [q for q in dataset.questions if subset == "all" or q.core]
    return questions[:limit] if limit else questions


async def run_answers(
    client: httpx.AsyncClient,
    dataset: Dataset,
    settings: Settings,
    budget: EvalBudget,
    *,
    subset: Literal["core", "all"] = "core",
    limit: int | None = None,
    modes: tuple[Mode, ...] = ("rag", "agent"),
    reuse: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Generate (or reuse) answers and run the deterministic checks.

    ``reuse``: a previous report; its answers are judged again without new generation.
    """
    questions = select(dataset, subset=subset, limit=limit)
    by_id = {q.id: q for q in dataset.questions}
    rows: list[dict[str, Any]] = []
    if reuse is not None:
        for row in reuse["answers"]:
            question = by_id[row["question_id"]]
            record = AnswerRecord(**row["record"])
            rows.append(_row(question, record))
        return rows

    ids = await ingest(client, dataset)
    for mode in modes:
        for question in questions:
            if mode == "agent" and not (question.agent or subset == "all"):
                continue
            worst = (
                rag_worst_case(settings, question.question)
                if mode == "rag"
                else settings.agent_run_budget_usd
            )
            if not budget.fits(worst):
                budget.skipped.append(f"{mode}:{question.id}")
                continue
            try:
                record = await ask(client, question, mode, ids)
            except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                # Reported as a failed case, never dropped. Its cost is unknown, so the
                # worst case stays charged (the ledger holds the actual figure).
                record = AnswerRecord(
                    question.id,
                    mode,
                    "error",
                    "",
                    None,
                    [],
                    worst,
                    None,
                    error=f"{type(exc).__name__}: {str(exc)[:200]}",
                )
            budget.charge(record.cost_usd)
            if mode == "rag" and question.answerable:
                # The passages the answer was generated from: the same search (no history).
                hits = await search(client, question.question, settings.rag_top_k, ids)
                record.contexts = [hit.text for hit in hits]
            else:
                record.contexts = [c["text"] for c in record.citations if c["text"]]
            rows.append(_row(question, record))
    return rows


def _row(question: Question, record: AnswerRecord) -> dict[str, Any]:
    return {
        "question_id": question.id,
        "category": question.category,
        "language": question.language,
        "record": record.as_json(),
        "checks": checks(question, record),
    }


def report(
    dataset: Dataset,
    rows: list[dict[str, Any]],
    budget: EvalBudget,
    *,
    judge: dict[str, Any] | None,
    settings: dict[str, Any],
    ledger: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "kind": "answers",
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": {"version": dataset.version, "pdfs": dataset.manifest()["pdfs"]},
        "settings": settings,
        "budget": {
            "cap_usd": budget.cap_usd,
            "spent_usd": budget.spent_usd,
            "skipped": budget.skipped,
        },
        # The database's own record of this run's spend, per kind (reconciliation).
        "ledger": ledger,
        "summary": summarise(rows),
        "judge": judge,
        "answers": rows,
    }
