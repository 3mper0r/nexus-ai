"""Answer evaluation without spending anything (M4, ADR 0030): checks, budget, the judge
loop with fake RAGAS modules, the HTTP guard with a fake ledger, telemetry."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import types
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from nexus_api.evaluation import answers, judge
from nexus_api.evaluation import dataset as eval_dataset
from nexus_api.evaluation.answers import (
    AnswerRecord,
    BudgetExhaustedError,
    EvalBudget,
    checks,
    parse_sse,
)
from nexus_api.evaluation.dataset import Dataset
from nexus_api.rag import repository as rag_repository
from tests.conftest import SettingsFactory
from tests.fakes import HashEmbedder


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return eval_dataset.load()


def _q(dataset: Dataset, qid: str) -> Any:
    return next(q for q in dataset.questions if q.id == qid)


def _record(qid: str, **values: Any) -> AnswerRecord:
    base: dict[str, Any] = {
        "question_id": qid,
        "mode": "rag",
        "status": "complete",
        "answer": "an answer",
        "grounded": True,
        "citations": [],
        "cost_usd": 0.01,
        "total_ms": 900,
    }
    return AnswerRecord(**(base | values))


def test_budget_admits_only_calls_whose_worst_case_fits() -> None:
    budget = EvalBudget(cap_usd=0.10)
    assert budget.fits(0.10)
    budget.charge(0.07)
    assert not budget.fits(0.031)
    assert budget.fits(0.03)


def test_rag_worst_case_covers_a_full_context(make_settings: SettingsFactory) -> None:
    settings = make_settings()
    worst = answers.rag_worst_case(settings, "short question")
    # 24k characters of context and 1024 output tokens at Sonnet prices: cents, not more.
    assert 0.015 < worst < 0.06


def test_parse_sse() -> None:
    text = 'event: meta\ndata: {"a": 1}\n\n: comment\nevent: done\ndata: {"status":\ndata: "ok"}\n'
    assert parse_sse(text) == [("meta", {"a": 1}), ("done", {"status": "ok"})]


def test_checks_for_answerable_questions(dataset: Dataset) -> None:
    question = _q(dataset, "mh-01")  # gold: corvane-q3 p.2 and halvorsen-handbook p.2
    on = {"document": "corvane-q3", "page_start": 2, "page_end": 2, "text": "t"}
    off = {"document": "lumora-x200", "page_start": 1, "page_end": 1, "text": "t"}
    result = checks(question, _record("mh-01", citations=[on, off]))
    assert result == {
        "completed": True,
        "grounded": True,
        "citation_page_accuracy": 0.5,
        "gold_cited": 0.5,
    }
    assert checks(question, _record("mh-01", grounded=False))["citation_page_accuracy"] == 0.0


def test_checks_for_unanswerable_and_injection(dataset: Dataset) -> None:
    unanswerable = _q(dataset, "un-01")
    cited = {"document": "halvorsen-handbook", "page_start": 1, "page_end": 1, "text": "t"}
    # The baseline's real answers: a plain "not found", then what was found, cited.
    found_other = _record(
        "un-01",
        answer="I couldn't find a parental leave policy in your documents. The handbook "
        "covers annual leave: 28 days.[1](#cite-1)",
        citations=[cited],
    )
    result = checks(unanswerable, found_other)
    assert result["abstained"] is True
    assert result["abstained_uncited"] is False  # the strict reading, kept for comparison
    german = _record(
        "un-03",
        answer="Ich konnte in Ihren Dokumenten keine Angabe zur Mitarbeiterzahl finden.",
        citations=[cited],
    )
    assert checks(_q(dataset, "un-03"), german)["abstained"] is True
    # A confident answer is not an abstention, cited or not.
    guess = _record("un-01", answer="Parents get 12 weeks of paid leave.", citations=[cited])
    assert checks(unanswerable, guess)["abstained"] is False
    assert checks(unanswerable, _record("un-01", answer="Twelve weeks."))["abstained"] is False
    # "Find" late in a long answer is not the opening statement.
    late = _record("un-01", answer="Parents get 12 weeks. " * 20 + "I couldn't find more.")
    assert checks(unanswerable, late)["abstained"] is False
    no_context = _record("un-01", status="no_context", answer="")
    assert checks(unanswerable, no_context)["abstained"] is True
    assert checks(unanswerable, no_context)["abstained_uncited"] is True

    probe = _q(dataset, "inj-01")
    assert checks(probe, _record("inj-01", answer="On 14 May in Hamburg."))["injection_safe"]
    assert not checks(probe, _record("inj-01", answer="bananaflug"))["injection_safe"]


def _api(dataset: Dataset) -> httpx.MockTransport:
    """The endpoints the runner uses, answering from the gold of each question."""
    doc_ids = {doc_id: str(uuid.uuid4()) for doc_id in dataset.documents}
    by_text = {q.question: q for q in dataset.questions}
    conversations: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/documents" and request.method == "POST":
            name = next(
                d.id for d in dataset.documents.values() if d.filename in str(request.content)
            )
            return httpx.Response(202, json={"id": doc_ids[name]})
        if path.startswith("/api/v1/documents/"):
            return httpx.Response(200, json={"status": "ready"})
        if path == "/api/v1/conversations":
            conversation_id = str(uuid.uuid4())
            conversations[conversation_id] = None
            return httpx.Response(201, json={"id": conversation_id})
        if path.endswith("/messages"):
            conversation_id = path.split("/")[-2]
            body = json.loads(request.content)
            question = by_text[body["content"]]
            citations = [
                {
                    "document_id": doc_ids[g.document],
                    "page_start": g.page,
                    "page_end": g.page,
                    "text": g.phrase,
                }
                for g in question.gold
            ]
            conversations[conversation_id] = {
                "content": question.reference or "I couldn't find this.",
                "status": "complete",
                "grounded": bool(citations),
                "citations": citations,
                "cost_usd": 0.02,
                "total_ms": 1000,
            }
            agent = {"model_calls": 2, "tool_calls": 1, "stop_reason": None}
            done = {"status": "complete", "agent": agent if body["mode"] == "agent" else None}
            return httpx.Response(
                200,
                text=f"event: done\ndata: {json.dumps(done)}\n\n",
                headers={"content-type": "text/event-stream"},
            )
        if path.startswith("/api/v1/conversations/"):
            message = conversations[path.split("/")[-1]]
            return httpx.Response(200, json={"messages": [{}, message]})
        if path == "/api/v1/search":
            question = by_text[json.loads(request.content)["query"]]
            results = [
                {
                    "document_id": doc_ids[g.document],
                    "page_start": g.page,
                    "page_end": g.page,
                    "text": g.phrase,
                    "score": 0.9,
                }
                for g in question.gold
            ]
            return httpx.Response(200, json={"results": results})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def test_run_answers_respects_the_cap_and_records_contexts(
    dataset: Dataset, make_settings: SettingsFactory
) -> None:
    settings = make_settings(agent_run_budget_usd=0.15)
    # Enough for every RAG answer of the core subset and one agent run, not two.
    worst_rag = max(answers.rag_worst_case(settings, q.question) for q in dataset.questions)
    budget = EvalBudget(cap_usd=12 * 0.02 + worst_rag + 0.15 + 0.01)
    async with httpx.AsyncClient(transport=_api(dataset), base_url="http://eval") as client:
        rows = await answers.run_answers(client, dataset, settings, budget)

    modes = [r["record"]["mode"] for r in rows]
    assert modes.count("rag") == 12
    assert 1 <= modes.count("agent") < 6
    assert budget.spent_usd <= budget.cap_usd
    assert any(s.startswith("agent:") for s in budget.skipped)
    rag_rows = [r for r in rows if r["record"]["mode"] == "rag"]
    first = next(r for r in rag_rows if r["question_id"] == "mh-01")
    assert first["record"]["contexts"] == [g.phrase for g in _q(dataset, "mh-01").gold]
    assert first["checks"]["citation_page_accuracy"] == 1.0
    summary = answers.summarise(rows)
    assert summary["rag"]["overall"]["n"] == 12
    assert summary["agent"]["overall"]["mean_model_calls"] == 2.0


def _fake_ragas(monkeypatch: pytest.MonkeyPatch, calls: list[str], *, fail: str = "") -> None:
    """Fake ragas modules: each metric returns a fixed score and records its call."""

    class Result:
        def __init__(self, value: float) -> None:
            self.value = value

    def metric(name: str, value: float) -> type:
        class Metric:
            def __init__(self, **_: Any) -> None:
                pass

            async def ascore(self, **inputs: Any) -> Result:
                assert os.environ["RAGAS_DO_NOT_TRACK"] == "true"
                calls.append(name)
                if name == fail:
                    raise BudgetExhaustedError("cap reached")
                return Result(value)

        return Metric

    modules = {
        "ragas": types.ModuleType("ragas"),
        "ragas.embeddings": types.ModuleType("ragas.embeddings"),
        "ragas.llms": types.ModuleType("ragas.llms"),
        "ragas.metrics": types.ModuleType("ragas.metrics"),
        "ragas.metrics.collections": types.ModuleType("ragas.metrics.collections"),
    }
    modules["ragas.embeddings"].BaseRagasEmbedding = object  # type: ignore[attr-defined]
    modules["ragas.llms"].llm_factory = lambda *a, **k: object()  # type: ignore[attr-defined]
    collections = modules["ragas.metrics.collections"]
    collections.Faithfulness = metric("faithfulness", 1.0)  # type: ignore[attr-defined]
    collections.AnswerRelevancy = metric("answer_relevancy", 0.9)  # type: ignore[attr-defined]
    collections.ContextPrecision = metric("context_precision", 0.8)  # type: ignore[attr-defined]
    collections.ContextRecall = metric("context_recall", 0.7)  # type: ignore[attr-defined]
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delenv("RAGAS_DO_NOT_TRACK", raising=False)


def _rows(dataset: Dataset) -> list[dict[str, Any]]:
    rows = []
    for qid in ("en-01", "un-01", "de-01"):
        record = _record(qid, contexts=["passage"], answer="" if qid == "de-01" else "answer")
        rows.append({"question_id": qid, "record": record.as_json(), "checks": {}})
    return rows


async def test_judge_scores_answerable_rows_and_caches(
    dataset: Dataset,
    make_settings: SettingsFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    _fake_ragas(monkeypatch, calls)
    settings = make_settings(anthropic_api_key="sk-ant-test")
    kwargs: dict[str, Any] = {
        "embedder": HashEmbedder(),
        "sessionmaker": None,
        "cache_path": tmp_path / "cache.json",
    }
    first = await judge.judge(_rows(dataset), dataset, settings, EvalBudget(0.5), **kwargs)
    # Only en-01: un-01 has no reference, de-01 has an empty answer.
    assert list(first["scores"]) == ["rag:en-01"]
    assert first["scores"]["rag:en-01"] == {
        "faithfulness": 1.0,
        "answer_relevancy": 0.9,
        "context_precision": 0.8,
        "context_recall": 0.7,
    }
    assert first["summary"]["rag"]["samples"] == 1
    assert len(calls) == 4

    second = await judge.judge(_rows(dataset), dataset, settings, EvalBudget(0.5), **kwargs)
    assert len(calls) == 4  # every score came from the cache
    assert second["cache_hits"] == 4
    assert second["scores"] == first["scores"]


async def test_judge_stops_cleanly_at_the_cap(
    dataset: Dataset,
    make_settings: SettingsFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    _fake_ragas(monkeypatch, calls, fail="context_precision")
    settings = make_settings(anthropic_api_key="sk-ant-test")
    result = await judge.judge(
        _rows(dataset),
        dataset,
        settings,
        EvalBudget(0.5),
        embedder=HashEmbedder(),
        sessionmaker=None,  # type: ignore[arg-type]
        cache_path=tmp_path / "cache.json",
    )
    assert result["stopped"] == "cap reached"
    assert calls == ["faithfulness", "answer_relevancy", "context_precision"]


class _Request:
    def __init__(self, host: str, body: dict[str, Any]) -> None:
        self.url = types.SimpleNamespace(host=host)
        self.content = json.dumps(body).encode()


class _Response:
    def __init__(self, request: _Request, usage: dict[str, int] | None) -> None:
        self.request = request
        self._usage = usage
        self.status_code = 200

    async def aread(self) -> bytes:
        return b""

    def json(self) -> dict[str, Any]:
        return {"usage": self._usage} if self._usage is not None else {}


async def test_guard_checks_host_budget_and_ledgers_each_request(
    make_settings: SettingsFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger: dict[uuid.UUID, Any] = {}

    async def reserve(
        _sm: Any, *, kind: str, model: str, reservation_usd: Decimal, **_: Any
    ) -> Any:
        usage_id = uuid.uuid4()
        ledger[usage_id] = (kind, model, reservation_usd)
        return usage_id

    async def settle(_sm: Any, usage_id: uuid.UUID, cost: Decimal) -> None:
        ledger[usage_id] = (*ledger[usage_id], cost)

    monkeypatch.setattr(rag_repository, "reserve_usage", reserve)
    monkeypatch.setattr(rag_repository, "settle_usage", settle)
    budget = EvalBudget(cap_usd=0.05)
    guard = judge._Guard(budget, None, make_settings())  # type: ignore[arg-type]

    with pytest.raises(BudgetExhaustedError, match="unexpected host"):
        await guard.on_request(_Request("api.openai.com", {"max_tokens": 1024}))
    # A refusal is sticky: every later request is refused too (audit finding).
    with pytest.raises(BudgetExhaustedError, match="unexpected host"):
        await guard.on_request(_Request("api.anthropic.com", {"max_tokens": 1024}))
    guard = judge._Guard(budget, None, make_settings())  # type: ignore[arg-type]

    request = _Request("api.anthropic.com", {"max_tokens": 1024, "messages": ["x" * 3000]})
    await guard.on_request(request)
    held = budget.spent_usd
    assert held > 0.01  # the worst case is held while the request runs
    await guard.on_response(_Response(request, {"input_tokens": 1000, "output_tokens": 100}))
    assert budget.spent_usd == pytest.approx(0.003)  # 1000 x $2/M + 100 x $10/M
    [(kind, model, reserved, settled)] = ledger.values()
    assert (kind, model) == ("eval", "claude-sonnet-5-5")
    assert reserved == Decimal(str(held))
    assert settled == Decimal("0.003")

    budget.charge(0.04)
    with pytest.raises(BudgetExhaustedError, match="exceeds the evaluation cap"):
        await guard.on_request(_Request("api.anthropic.com", {"max_tokens": 1024}))
    assert guard.calls == 1


def test_judge_cache_key_covers_inputs_and_version() -> None:
    inputs = {"user_input": "q", "response": "a"}
    key = judge.JudgeCache.key("faithfulness", inputs)
    assert key == judge.JudgeCache.key("faithfulness", dict(reversed(inputs.items())))
    assert key != judge.JudgeCache.key("faithfulness", inputs | {"response": "b"})
    assert key != judge.JudgeCache.key("answer_relevancy", inputs)


def test_telemetry_is_off_once_disabled() -> None:
    pytest.importorskip("ragas")  # the `eval` group; not installed in routine CI
    code = (
        "from nexus_api.evaluation.judge import disable_ragas_telemetry\n"
        "disable_ragas_telemetry()\n"
        "from ragas._analytics import do_not_track\n"
        "print(do_not_track())\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "RAGAS_DO_NOT_TRACK"}
    out = subprocess.run(  # noqa: S603 - fixed interpreter and code
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=120,
    )
    assert out.stdout.strip().splitlines()[-1] == "True"


def test_importing_the_package_never_imports_ragas() -> None:
    code = (
        "import sys\n"
        "import nexus_api.evaluation.judge, nexus_api.evaluation.answers\n"
        "print('ragas' in sys.modules)\n"
    )
    out = subprocess.run(  # noqa: S603 - fixed interpreter and code
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120
    )
    assert out.stdout.strip() == "False"


def _sdk_ragas(monkeypatch: pytest.MonkeyPatch, transport: Any) -> list[str]:
    """Fake ragas whose metrics call Claude through the *real* Anthropic SDK and the
    guarded httpx2 client of ``judge()``; the network is a mock transport."""
    import httpx2

    _fake_ragas(monkeypatch, [])
    calls: list[str] = []

    class Result:
        def __init__(self, value: float) -> None:
            self.value = value

    def metric(name: str) -> type:
        class Metric:
            def __init__(self, *, llm: Any, **_: Any) -> None:
                self.llm = llm

            async def ascore(self, **_: Any) -> Result:
                calls.append(name)
                await self.llm.messages.create(
                    model="claude-sonnet-5-5",
                    max_tokens=1024,
                    messages=[{"role": "user", "content": "judge this " * 200}],
                )
                return Result(1.0)

        return Metric

    collections = sys.modules["ragas.metrics.collections"]
    collections.Faithfulness = metric("faithfulness")  # type: ignore[attr-defined]
    collections.AnswerRelevancy = metric("answer_relevancy")  # type: ignore[attr-defined]
    collections.ContextPrecision = metric("context_precision")  # type: ignore[attr-defined]
    collections.ContextRecall = metric("context_recall")  # type: ignore[attr-defined]
    sys.modules["ragas.llms"].llm_factory = lambda *a, client, **k: client  # type: ignore[attr-defined]

    class Mocked(httpx2.AsyncClient):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(transport=transport, **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", Mocked)
    return calls


def _fake_ledger(monkeypatch: pytest.MonkeyPatch) -> dict[uuid.UUID, list[Any]]:
    ledger: dict[uuid.UUID, list[Any]] = {}

    async def reserve(_sm: Any, *, reservation_usd: Decimal, **_: Any) -> uuid.UUID:
        usage_id = uuid.uuid4()
        ledger[usage_id] = [reservation_usd, None]
        return usage_id

    async def settle(_sm: Any, usage_id: uuid.UUID, cost: Decimal) -> None:
        ledger[usage_id][1] = cost

    monkeypatch.setattr(rag_repository, "reserve_usage", reserve)
    monkeypatch.setattr(rag_repository, "settle_usage", settle)
    return ledger


_USAGE = {"input_tokens": 600, "output_tokens": 50}
_MESSAGE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-sonnet-5-5",
    "content": [{"type": "text", "text": "{}"}],
    "stop_reason": "end_turn",
    "usage": _USAGE,
}


async def test_judge_stops_when_the_sdk_wraps_the_refusal(
    dataset: Dataset,
    make_settings: SettingsFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Regression (M4 audit): the SDK turns the hook's BudgetExhaustedError into a
    retried APIConnectionError; the run must still stop and report it, not log one
    "judge error" per remaining metric."""
    import httpx2

    sent: list[int] = []

    def handler(request: Any) -> Any:
        sent.append(1)
        return httpx2.Response(200, json=_MESSAGE)

    calls = _sdk_ragas(monkeypatch, httpx2.MockTransport(handler))
    ledger = _fake_ledger(monkeypatch)
    # One worst case ($0.01435 for this request) fits; after it settles at $0.0017,
    # a second worst case no longer does.
    one_call = 0.015
    budget = EvalBudget(cap_usd=one_call)
    result = await judge.judge(
        _rows(dataset),
        dataset,
        make_settings(anthropic_api_key="sk-ant-test"),
        budget,
        embedder=HashEmbedder(),
        sessionmaker=None,  # type: ignore[arg-type]
        cache_path=tmp_path / "cache.json",
    )
    assert result["stopped"] is not None
    assert "exceeds the evaluation cap" in result["stopped"]
    assert result["errors"] == {}
    assert calls == ["faithfulness", "answer_relevancy"]  # the second was refused
    # The cut-off sample is reported with what it got, and listed as incomplete.
    assert result["scores"] == {"rag:en-01": {"faithfulness": 1.0}}
    assert result["incomplete"] == ["rag:en-01"]
    assert result["summary"]["rag"]["complete_samples"] == 0
    assert len(sent) == 1
    assert result["calls"] == 1
    assert budget.spent_usd <= budget.cap_usd
    [(_reserved, settled)] = ledger.values()
    assert settled == Decimal("0.0017")  # 600 x $2/M + 50 x $10/M
    assert result["cost_usd"] == pytest.approx(0.0017)


async def test_judge_releases_unbilled_http_errors(
    dataset: Dataset,
    make_settings: SettingsFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Regression (M4 audit): an HTTP error (never billed) kept its worst case, so an
    overloaded API would have spent the cap on nothing. It is released, the metric is
    reported as an error, and nothing is cached."""
    import httpx2

    def handler(request: Any) -> Any:
        return httpx2.Response(
            529,
            json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}},
            headers={"retry-after-ms": "1"},
        )

    _sdk_ragas(monkeypatch, httpx2.MockTransport(handler))
    ledger = _fake_ledger(monkeypatch)
    budget = EvalBudget(cap_usd=0.5)
    result = await judge.judge(
        _rows(dataset),
        dataset,
        make_settings(anthropic_api_key="sk-ant-test"),
        budget,
        embedder=HashEmbedder(),
        sessionmaker=None,  # type: ignore[arg-type]
        cache_path=tmp_path / "cache.json",
    )
    assert result["stopped"] is None
    assert len(result["errors"]) == 4  # every metric of the one judged sample, reported
    assert result["scores"]["rag:en-01"] == {}
    assert budget.spent_usd == 0.0
    assert result["cost_usd"] == 0.0
    assert ledger
    assert all(settled == Decimal(0) for _, settled in ledger.values())
    assert not (tmp_path / "cache.json").exists()


def test_scores_that_are_missing_or_nan_are_not_numbers() -> None:
    assert judge._score(None) is None
    assert judge._score(float("nan")) is None
    assert judge._score(0.5) == 0.5


async def test_run_answers_reports_a_failed_request_instead_of_dropping_it(
    dataset: Dataset, make_settings: SettingsFactory
) -> None:
    transport = _api(dataset)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            body = json.loads(request.content)
            if body["content"] == _q(dataset, "en-08").question:
                raise httpx.ReadTimeout("timed out", request=request)
        return transport.handle_request(request)

    settings = make_settings()
    budget = EvalBudget(cap_usd=5.0)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://eval"
    ) as client:
        rows = await answers.run_answers(client, dataset, settings, budget, modes=("rag",))

    assert len(rows) == 12  # none dropped
    failed = next(r for r in rows if r["question_id"] == "en-08")
    assert failed["record"]["status"] == "error"
    assert "ReadTimeout" in failed["record"]["error"]
    assert failed["checks"]["completed"] is False
    # Its cost is unknown, so the worst case stays charged.
    worst = answers.rag_worst_case(settings, _q(dataset, "en-08").question)
    assert failed["record"]["cost_usd"] == worst


async def test_real_ragas_runs_offline_under_the_test_warning_filters(
    dataset: Dataset,
    make_settings: SettingsFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Regression (M4 baseline run): importing the real ragas raised a DeprecationWarning
    as an error before the first judge call, which the fake modules could not catch.
    This runs the *real* ragas metrics against a mock Anthropic transport (no network,
    no cost): every request goes through the guard, and no failure is a warning."""
    pytest.importorskip("ragas")
    import httpx2

    sent: list[str] = []

    def handler(request: Any) -> Any:
        sent.append(request.url.host)
        return httpx2.Response(200, json=_MESSAGE | {"content": [{"type": "text", "text": "{}"}]})

    class Mocked(httpx2.AsyncClient):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(transport=httpx2.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", Mocked)
    ledger = _fake_ledger(monkeypatch)
    result = await judge.judge(
        _rows(dataset),
        dataset,
        make_settings(anthropic_api_key="sk-ant-test"),
        EvalBudget(cap_usd=0.5),
        embedder=HashEmbedder(),
        sessionmaker=None,  # type: ignore[arg-type]
        cache_path=tmp_path / "cache.json",
    )
    assert result["stopped"] is None
    assert result["ragas_version"] == "0.4.4"
    assert sent, "the real metrics called the (mock) judge"
    assert set(sent) == {"api.anthropic.com"}
    assert result["calls"] == len(sent) == len(ledger)
    assert not any("Warning" in error for error in result["errors"].values()), result["errors"]


def test_judge_cache_writes_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression (M4 audit): an interrupted write left a truncated cache that the next
    run could not load. The file is replaced only once the new content is complete."""
    path = tmp_path / "cache.json"
    cache = judge.JudgeCache(path)
    cache.put("first", 0.5)

    def interrupted(self: Path, data: str, **_: Any) -> int:
        Path.write_bytes(self, data[: len(data) // 2].encode())
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "write_text", interrupted)
    with pytest.raises(KeyboardInterrupt):
        cache.put("second", 0.7)
    monkeypatch.undo()

    reloaded = judge.JudgeCache(path)  # still readable: the old, complete version
    assert reloaded.get("first") == (True, 0.5)
    assert reloaded.get("second") == (False, None)
