"""PAID answer evaluation (markers ``integration`` + ``model`` + ``llm`` + ``eval``; ADR 0030).

Only through ``make eval-answers`` (it sets ``EVAL_ANSWERS_CONFIRM=1``): real Claude
answers in RAG and agent mode over the evaluation corpus, deterministic checks, then the
RAGAS judge, all under one hard cap (``EVAL_BUDGET_USD``, default $0.50). The report is
always written (``EVAL_REPORT``), so a paid run never has to be repeated to read it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from nexus_api.core.config import Settings
from nexus_api.embeddings.base import Embedder
from nexus_api.evaluation import dataset as eval_dataset
from nexus_api.evaluation.answers import EvalBudget, Mode, report, run_answers
from nexus_api.evaluation.retrieval import write_report
from nexus_api.main import create_app
from tests.conftest import ClientFactory, wait_until_accepting
from tests.integration.harness import clean_chat_tables, fetch_value

pytestmark = [pytest.mark.integration, pytest.mark.model, pytest.mark.llm, pytest.mark.eval]

RESULTS = Path(__file__).resolve().parents[4] / "eval" / "results"


def _modes(name: str, default: str) -> tuple[Mode, ...]:
    raw = os.environ.get(name, default)
    modes = tuple(m.strip() for m in raw.split(",") if m.strip())
    assert set(modes) <= {"rag", "agent"}, raw
    return cast("tuple[Mode, ...]", modes)


LEDGER = """
SELECT COALESCE(json_agg(t), '[]')::text FROM (
  SELECT kind, count(*) AS rows,
         round(sum(COALESCE(cost_usd, reserved_cost_usd)), 6)::float AS usd,
         count(*) FILTER (WHERE cost_usd IS NULL) AS unsettled
  FROM llm_usage GROUP BY kind ORDER BY kind) t
"""


def _load(path: str) -> dict[str, Any]:
    report_data: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    return report_data


async def test_answer_evaluation(
    migrated_settings: Settings,
    client_for: ClientFactory,
    e5_embedder: Embedder,
    live_anthropic_api_key: SecretStr | None,
) -> None:
    if os.environ.get("EVAL_ANSWERS_CONFIRM") != "1":
        pytest.skip("paid: run through `make eval-answers`")
    if not live_anthropic_api_key:
        pytest.fail("ANTHROPIC_API_KEY is required for the answer evaluation")
    from nexus_api.evaluation.judge import judge  # needs the `eval` group

    settings = migrated_settings.model_copy(update={"anthropic_api_key": live_anthropic_api_key})
    subset = os.environ.get("EVAL_SUBSET", "core")
    assert subset in ("core", "all"), subset
    limit = int(os.environ["EVAL_LIMIT"]) if os.environ.get("EVAL_LIMIT") else None
    modes = _modes("EVAL_MODES", "rag,agent")
    judge_modes = _modes("EVAL_JUDGE_MODES", "rag")
    reuse_path = os.environ.get("EVAL_REUSE")
    reuse = _load(reuse_path) if reuse_path else None
    # Reusing a report continues that run: its spend counts against the same cap, so
    # answers plus judge never exceed EVAL_BUDGET_USD together.
    carried = float(reuse["budget"]["spent_usd"]) if reuse else 0.0
    budget = EvalBudget(cap_usd=settings.eval_budget_usd, spent_usd=carried)
    out = Path(os.environ.get("EVAL_REPORT") or RESULTS / "answers-latest.json")

    dataset = eval_dataset.load()
    if reuse is None:
        await clean_chat_tables(settings)
    app = create_app(settings, embedder=e5_embedder)
    rows: list[dict[str, Any]] = []
    judged: dict[str, Any] | None = None
    ledger: list[dict[str, Any]] = []
    try:
        async with client_for(app) as client:
            await wait_until_accepting(app)
            rows = await run_answers(
                client,
                dataset,
                settings,
                budget,
                subset=cast("Any", subset),
                limit=limit,
                modes=modes,
                reuse=reuse,
            )
            judged = await judge(
                rows,
                dataset,
                settings,
                budget,
                embedder=e5_embedder,
                sessionmaker=app.state.sessionmaker,
                cache_path=RESULTS / "judge-cache.json",
                modes=judge_modes,
            )
    finally:
        # The tables were emptied before the run, so the ledger is this run's spend.
        ledger = [row | {"run": "this"} for row in json.loads(await fetch_value(settings, LEDGER))]
        if reuse is not None:  # the reused answers' spend, from that run's ledger
            ledger = [row | {"run": "reused"} for row in reuse.get("ledger") or []] + ledger
        write_report(
            report(
                dataset,
                rows,
                budget,
                judge=judged,
                settings={
                    "model": settings.llm_model,
                    "effort": settings.llm_effort,
                    "agent_effort": settings.agent_effort,
                    "rag_top_k": settings.rag_top_k,
                    "chunk_tokens": settings.chunk_tokens,
                    "subset": subset,
                    "limit": limit,
                    "modes": list(modes),
                    "judge_modes": list(judge_modes),
                    "reused": reuse_path and Path(reuse_path).name,
                    "carried_over_usd": carried,
                },
                ledger=ledger,
            ),
            out,
        )
        await clean_chat_tables(settings)

    assert budget.spent_usd <= budget.cap_usd
    # The run's own accounting is conservative: it never shows less than the ledger.
    assert sum(k["usd"] for k in ledger) <= budget.spent_usd + 1e-6
    assert rows, "no answers were produced"
