"""Budgeted harness integration with a fake provider; no network calls."""

import json
import os
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.ai.storage import RunStore
from app.core.database import Base
from app.services.ai_budget import AIBudgetService, BudgetError
from app.services.ai_budgeted_harness import BudgetedProvider, run_budgeted_analysis
from tests.test_ai_harness import context, risk

MODEL = "gpt-5-mini-2025-08-07"


class FakeGuardProvider:
    def __init__(self, finding):
        self.config = SimpleNamespace(model=MODEL, retries=0)
        self.finding = finding
        self.sent = 0

    def respond_with_guard(self, payload, timeout, guard):
        guard(20, payload["max_output_tokens"])
        self.sent += 1
        if self.sent == 1:
            output = [
                {
                    "type": "function_call",
                    "name": "get_neighbors",
                    "arguments": '{"node_id":"a","depth":1}',
                    "call_id": "call1",
                }
            ]
        else:
            output = [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(
                                {"summary": "Potential risk", "risks": [risk(self.finding)]}
                            ),
                        }
                    ],
                }
            ]
        return {
            "status": "completed",
            "usage": {"input_tokens": 20, "output_tokens": 5, "total_tokens": 25},
            "output": output,
        }


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 19)

    monkeypatch.setattr("app.services.ai_budget.date", FixedDate)
    ctx, finding = context(tmp_path)
    url = os.getenv("AI_BUDGET_TEST_DATABASE_URL")
    engine = create_engine(url or f"sqlite:///{tmp_path / 'ledger.db'}")
    Base.metadata.create_all(engine)
    budget = AIBudgetService(sessionmaker(engine, expire_on_commit=False))
    owner = uuid4()
    budget.create_account(owner, budget_limit=10000, request_limit=5, active_limit=1)
    with budget.factory.begin() as session:
        run = RunStore(session).create(
            owner_id=owner,
            scan_id=ctx.scan_id,
            module_id=ctx.module_id,
            version_id=ctx.version_id,
            source_digest=ctx.digest,
            key="a" * 64,
            provider="test",
            model=MODEL,
            prompt_version="1",
            harness_version="1",
            validation_version="1",
        )
    yield budget, owner, run, ctx, finding
    engine.dispose()


def make_reservation(budget, owner, run, input_limit, output_limit):
    return budget.reserve(
        owner_id=owner,
        run_id=run,
        request_key="request",
        model=MODEL,
        input_limit=input_limit,
        output_limit=output_limit,
    )


def test_budgeted_harness_accumulates_and_settles(prepared):
    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)
    provider = FakeGuardProvider(finding)
    report = run_budgeted_analysis(
        ctx,
        provider,
        budget,
        owner,
        reservation,
        run_id=run,
        max_output_tokens=20,
        max_total_tokens=1000,
    )
    assert report["risks"][0]["evidence_status"] == "VERIFIED"
    row = budget.reservation(owner, reservation)
    assert (row["input_used"], row["output_used"], row["status"]) == (40, 10, "SETTLED")
    assert budget.usage(owner)["reserved"] == 0
    assert budget.usage(owner)["spent"] == 30


def test_second_call_exceeding_input_budget_is_not_sent(prepared):
    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 30, 20)
    provider = FakeGuardProvider(finding)
    with pytest.raises(BudgetError):
        run_budgeted_analysis(
            ctx,
            provider,
            budget,
            owner,
            reservation,
            run_id=run,
            max_output_tokens=20,
            max_total_tokens=1000,
        )
    assert provider.sent == 1
    row = budget.reservation(owner, reservation)
    assert row["status"] == "UNKNOWN" and row["input_used"] == 20
    assert budget.usage(owner)["spent"] == row["reserved_amount"]
    assert budget.usage(owner)["active"] == 1


def test_second_worker_cannot_claim_same_reservation(prepared):
    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)
    first, second = FakeGuardProvider(finding), FakeGuardProvider(finding)
    BudgetedProvider(first, budget, owner, reservation).respond({"max_output_tokens": 10}, 1)
    with pytest.raises(BudgetError):
        BudgetedProvider(second, budget, owner, reservation).respond({"max_output_tokens": 10}, 1)
    assert first.sent == 1 and second.sent == 0


def test_openai_provider_fake_transport_budgeted_harness(prepared):
    import httpx

    from app.ai.provider import OpenAIConfig, OpenAIProvider

    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)
    fake = FakeGuardProvider(finding)
    paths = []

    def transport(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 20})
        payload = json.loads(request.content)
        return httpx.Response(200, json=fake.respond_with_guard(payload, 1, lambda *_: None))

    provider = OpenAIProvider(
        OpenAIConfig(MODEL, "fake-key", retries=0), transport=httpx.MockTransport(transport)
    )
    report = run_budgeted_analysis(
        ctx,
        provider,
        budget,
        owner,
        reservation,
        run_id=run,
        max_output_tokens=20,
        max_total_tokens=1000,
    )
    assert report["risks"][0]["evidence_status"] == "VERIFIED"
    assert paths == [
        "/v1/responses/input_tokens",
        "/v1/responses",
        "/v1/responses/input_tokens",
        "/v1/responses",
    ]
    assert budget.reservation(owner, reservation)["status"] == "SETTLED"


def test_missing_usage_settles_as_unknown(prepared):
    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)

    class MissingUsage(FakeGuardProvider):
        def respond_with_guard(self, payload, timeout, guard):
            guard(20, payload["max_output_tokens"])
            self.sent += 1
            return {"status": "completed", "output": []}

    from app.ai.provider import ProviderError

    with pytest.raises(ProviderError):
        run_budgeted_analysis(
            ctx,
            MissingUsage(finding),
            budget,
            owner,
            reservation,
            run_id=run,
            max_output_tokens=20,
            max_total_tokens=1000,
        )
    state = budget.reservation(owner, reservation)
    assert state["status"] == "UNKNOWN"
    assert state["settled_amount"] == state["reserved_amount"]


def test_mismatched_context_never_sends(prepared):
    from dataclasses import replace

    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)
    provider = FakeGuardProvider(finding)
    with pytest.raises(BudgetError):
        run_budgeted_analysis(
            replace(ctx, scan_id=uuid4()), provider, budget, owner, reservation, run_id=run
        )
    assert provider.sent == 0
    assert budget.reservation(owner, reservation)["dispatch_state"] == "NOT_SENT"


def test_openai_transport_second_generation_blocked_before_send(prepared):
    import httpx

    from app.ai.provider import OpenAIConfig, OpenAIProvider

    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 30, 20)
    fake, paths = FakeGuardProvider(finding), []

    def transport(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 20})
        return httpx.Response(
            200, json=fake.respond_with_guard(json.loads(request.content), 1, lambda *_: None)
        )

    provider = OpenAIProvider(
        OpenAIConfig(MODEL, "fake-key", retries=0), transport=httpx.MockTransport(transport)
    )
    with pytest.raises(BudgetError):
        run_budgeted_analysis(
            ctx,
            provider,
            budget,
            owner,
            reservation,
            run_id=run,
            max_output_tokens=20,
            max_total_tokens=1000,
        )
    assert paths == ["/v1/responses/input_tokens", "/v1/responses", "/v1/responses/input_tokens"]
    assert budget.reservation(owner, reservation)["status"] == "UNKNOWN"


def test_expired_model_cannot_start_call(prepared, monkeypatch):
    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)

    class ExpiredDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 11)

    monkeypatch.setattr("app.services.ai_budget.date", ExpiredDate)
    provider = FakeGuardProvider(finding)
    with pytest.raises(BudgetError):
        run_budgeted_analysis(ctx, provider, budget, owner, reservation, run_id=run)
    assert provider.sent == 0
    assert budget.reservation(owner, reservation)["dispatch_state"] == "NOT_SENT"


def test_provider_with_retries_is_rejected_before_dispatch(prepared):
    budget, owner, run, ctx, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)
    provider = FakeGuardProvider(finding)
    provider.config.retries = 1
    with pytest.raises(BudgetError):
        run_budgeted_analysis(ctx, provider, budget, owner, reservation, run_id=run)
    assert provider.sent == 0
    assert budget.reservation(owner, reservation)["dispatch_state"] == "NOT_SENT"


def test_two_workers_cannot_dispatch_same_reservation_concurrently(prepared):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    budget, owner, run, _, finding = prepared
    reservation = make_reservation(budget, owner, run, 100, 30)
    providers = [FakeGuardProvider(finding), FakeGuardProvider(finding)]
    barrier = Barrier(2)

    def attempt(provider):
        wrapper = BudgetedProvider(provider, budget, owner, reservation)
        barrier.wait(timeout=5)
        try:
            wrapper.respond({"max_output_tokens": 10}, 3)
            return "sent"
        except BudgetError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, providers)) == ["rejected", "sent"]
    assert sum(provider.sent for provider in providers) == 1
