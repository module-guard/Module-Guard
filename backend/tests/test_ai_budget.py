import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.ai.storage import RunStore
from app.core.database import Base
from app.services.ai_budget import AIBudgetService, BudgetError, estimate

MODEL = "gpt-5-mini-2025-08-07"


@pytest.fixture
def budget(tmp_path, monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 19)

    monkeypatch.setattr("app.services.ai_budget.date", FixedDate)
    url = os.getenv("AI_BUDGET_TEST_DATABASE_URL")
    engine = (
        create_engine(url)
        if url
        else create_engine(f"sqlite:///{tmp_path / 'budget.sqlite'}", connect_args={"timeout": 10})
    )
    Base.metadata.create_all(engine)
    yield AIBudgetService(sessionmaker(engine, expire_on_commit=False))
    engine.dispose()


def create_run(service, owner, model=MODEL):
    with service.factory.begin() as session:
        return RunStore(session).create(
            owner_id=owner,
            scan_id=uuid4(),
            module_id=uuid4(),
            version_id=uuid4(),
            source_digest="a" * 64,
            key="b" * 64,
            provider="test-budget",
            model=model,
            prompt_version="1",
            harness_version="1",
            validation_version="1",
        )


def reserve(service, owner, run, key):
    return service.reserve(
        owner_id=owner, run_id=run, request_key=key, model=MODEL, input_limit=100, output_limit=10
    )


def test_budget_reserve_settle_reopen_and_isolation(budget):
    alice, bob = uuid4(), uuid4()
    budget.create_account(alice, budget_limit=1000, request_limit=4, active_limit=2)
    budget.create_account(bob, budget_limit=1000, request_limit=4, active_limit=2)
    run_id = create_run(budget, alice)
    reservation = reserve(budget, alice, run_id, "request-1")
    with pytest.raises(BudgetError):
        reserve(budget, bob, create_run(budget, alice), "other-users-run")
    amount = estimate(MODEL, 100, 10)
    assert budget.usage(alice)["reserved"] == amount
    assert budget.usage(bob)["remaining"] == 1000
    # A fresh engine and session factory read the committed reservation.
    reopened = create_engine(budget.factory.kw["bind"].url)
    again = AIBudgetService(sessionmaker(reopened, expire_on_commit=False))
    assert again.usage(alice)["reserved"] == amount
    assert again.reservation_for_run(alice, run_id)["id"] == str(reservation)
    with pytest.raises(BudgetError):
        again.reservation_for_run(bob, run_id)
    assert again.reservation(alice, reservation)["dispatch_state"] == "NOT_SENT"
    with pytest.raises(BudgetError):
        again.reservation(bob, reservation)
    again.mark_dispatched(owner_id=alice, reservation_id=reservation)
    assert again.reservation(alice, reservation)["dispatch_state"] == "MAYBE_SENT"
    again.settle(
        owner_id=alice, reservation_id=reservation, outcome="KNOWN", input_used=40, output_used=5
    )
    state = budget.usage(alice)
    assert state["spent"] == 20 and state["reserved"] == 0 and state["active"] == 0
    with pytest.raises(BudgetError):
        again.settle(owner_id=alice, reservation_id=reservation, outcome="UNKNOWN")
    with pytest.raises(BudgetError):
        budget.settle(owner_id=bob, reservation_id=reservation, outcome="UNKNOWN")
    reopened.dispose()


def test_unknown_and_not_sent_settlement(budget):
    owner = uuid4()
    budget.create_account(owner, budget_limit=1000, request_limit=3, active_limit=2)
    unknown = reserve(budget, owner, create_run(budget, owner), "unknown")
    refund = reserve(budget, owner, create_run(budget, owner), "never-sent")
    budget.mark_dispatched(owner_id=owner, reservation_id=unknown)
    with pytest.raises(BudgetError):
        budget.mark_dispatched(owner_id=owner, reservation_id=unknown)
    with pytest.raises(BudgetError):
        budget.settle(owner_id=owner, reservation_id=unknown, outcome="NOT_SENT")
    budget.settle(owner_id=owner, reservation_id=unknown, outcome="UNKNOWN")
    budget.settle(owner_id=owner, reservation_id=refund, outcome="NOT_SENT")
    state = budget.usage(owner)
    assert state["spent"] == estimate(MODEL, 100, 10)
    assert state["active"] == 1
    budget.confirm_unknown_finished(owner_id=owner, reservation_id=unknown)
    with pytest.raises(BudgetError):
        budget.confirm_unknown_finished(owner_id=owner, reservation_id=unknown)
    state = budget.usage(owner)
    assert state["reserved"] == 0 and state["active"] == 0 and state["request_count"] == 2


def test_exhaustion_duplicate_and_invalid_usage(budget):
    owner = uuid4()
    budget.create_account(owner, budget_limit=1000, request_limit=2, active_limit=2)
    first = reserve(budget, owner, create_run(budget, owner), "same")
    with pytest.raises(BudgetError):
        reserve(budget, owner, create_run(budget, owner), "same")
    assert budget.usage(owner)["request_count"] == 1
    with pytest.raises(BudgetError):
        budget.settle(
            owner_id=owner, reservation_id=first, outcome="KNOWN", input_used=101, output_used=1
        )
    assert budget.usage(owner)["active"] == 1
    reserve(budget, owner, create_run(budget, owner), "second")
    with pytest.raises(BudgetError):
        reserve(budget, owner, create_run(budget, owner), "third")


def test_insufficient_budget_and_unknown_prices(budget):
    owner = uuid4()
    budget.create_account(owner, budget_limit=1, request_limit=2, active_limit=2)
    with pytest.raises(BudgetError):
        reserve(budget, owner, create_run(budget, owner), "no-money")
    assert budget.usage(owner)["request_count"] == 0
    with pytest.raises(BudgetError):
        estimate("unknown", 1, 1)
    with pytest.raises(BudgetError):
        estimate(MODEL, 1, 1, today=date(2026, 12, 11))
    with pytest.raises(BudgetError):
        estimate(MODEL, 400000, 1)


def test_run_model_mismatch_does_not_reserve(budget):
    owner = uuid4()
    budget.create_account(owner, budget_limit=1000, request_limit=2, active_limit=1)
    with pytest.raises(BudgetError):
        reserve(budget, owner, create_run(budget, owner, model="another-model"), "mismatch")
    assert budget.usage(owner)["reserved"] == 0


def test_concurrent_reservations_cannot_exceed_budget(budget):
    owner = uuid4()
    amount = estimate(MODEL, 100, 10)
    budget.create_account(owner, budget_limit=amount, request_limit=2, active_limit=2)
    run_ids = [create_run(budget, owner), create_run(budget, owner)]
    barrier = Barrier(2)

    def attempt(item):
        barrier.wait(timeout=5)
        try:
            reserve(budget, owner, item[1], f"request-{item[0]}")
            return "reserved"
        except BudgetError:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, enumerate(run_ids))) == ["denied", "reserved"]
    assert budget.usage(owner)["reserved"] == amount
    assert budget.usage(owner)["request_count"] == 1


def test_mock_provider_usage_and_failure_policy(budget):
    class MockProvider:
        def respond(self):
            return {"usage": {"input_tokens": 40, "output_tokens": 5}}

    owner = uuid4()
    budget.create_account(owner, budget_limit=1000, request_limit=3, active_limit=1)
    first = reserve(budget, owner, create_run(budget, owner), "provider-success")
    with pytest.raises(BudgetError):
        reserve(budget, owner, create_run(budget, owner), "concurrent")
    budget.mark_dispatched(owner_id=owner, reservation_id=first)
    usage = MockProvider().respond()["usage"]
    budget.settle(
        owner_id=owner,
        reservation_id=first,
        outcome="KNOWN",
        input_used=usage["input_tokens"],
        output_used=usage["output_tokens"],
    )
    timeout = reserve(budget, owner, create_run(budget, owner), "timeout")
    budget.mark_dispatched(owner_id=owner, reservation_id=timeout)
    budget.settle(owner_id=owner, reservation_id=timeout, outcome="UNKNOWN")
    with pytest.raises(BudgetError):
        reserve(budget, owner, create_run(budget, owner), "blocked-by-unknown")
    budget.confirm_unknown_finished(owner_id=owner, reservation_id=timeout)
    cancelled = reserve(budget, owner, create_run(budget, owner), "cancelled")
    budget.settle(owner_id=owner, reservation_id=cancelled, outcome="NOT_SENT")
    state = budget.usage(owner)
    assert state["spent"] == 20 + estimate(MODEL, 100, 10)
    assert state["request_count"] == 3 and state["active"] == 0
    with pytest.raises(BudgetError):
        reserve(budget, owner, create_run(budget, owner), "quota-exceeded")


def test_concurrent_duplicate_request_is_reserved_once(budget):
    owner = uuid4()
    budget.create_account(owner, budget_limit=10000, request_limit=10, active_limit=2)
    run_ids = [create_run(budget, owner), create_run(budget, owner)]
    barrier = Barrier(2)

    def attempt(run_id):
        barrier.wait(timeout=5)
        try:
            reserve(budget, owner, run_id, "same-idempotency-key")
            return "reserved"
        except BudgetError:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, run_ids)) == ["denied", "reserved"]
    assert budget.usage(owner)["request_count"] == 1
    assert budget.usage(owner)["reserved"] == estimate(MODEL, 100, 10)


def test_concurrent_settlement_charges_only_once(budget):
    owner = uuid4()
    budget.create_account(owner, budget_limit=1000, request_limit=2, active_limit=1)
    item = reserve(budget, owner, create_run(budget, owner), "settle-race")
    budget.mark_dispatched(owner_id=owner, reservation_id=item)
    barrier = Barrier(2)

    def settle_once(_):
        barrier.wait(timeout=5)
        try:
            budget.settle(
                owner_id=owner, reservation_id=item, outcome="KNOWN", input_used=40, output_used=5
            )
            return "settled"
        except BudgetError:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(settle_once, range(2))) == ["denied", "settled"]
    state = budget.usage(owner)
    assert state["spent"] == 20 and state["reserved"] == 0 and state["active"] == 0


def test_azure_price_requires_explicit_confirmed_profile(monkeypatch):
    monkeypatch.delenv("AZURE_AI_BILLING_PROFILE", raising=False)
    with pytest.raises(BudgetError):
        estimate("gpt-oss-120b", 1000, 1000, today=date(2026, 12, 10))
    monkeypatch.setenv("AZURE_AI_BILLING_PROFILE", "koreacentral-global-standard-2026-03-01")
    assert estimate("gpt-oss-120b", 1000, 1000, today=date(2026, 12, 10)) == 750
    with pytest.raises(BudgetError):
        estimate("gpt-oss-120b", 1000, 1000, today=date(2027, 1, 1))


def test_azure_booking_can_settle_when_profile_is_removed(budget, monkeypatch):
    owner = uuid4()
    monkeypatch.setenv("AZURE_AI_BILLING_PROFILE", "koreacentral-global-standard-2026-03-01")
    budget.create_account(owner, budget_limit=1000, request_limit=2, active_limit=1)
    run_id = create_run(budget, owner, model="gpt-oss-120b")
    reservation = budget.reserve(
        owner_id=owner,
        run_id=run_id,
        request_key="one",
        model="gpt-oss-120b",
        input_limit=1000,
        output_limit=1000,
    )
    budget.mark_dispatched(owner_id=owner, reservation_id=reservation)
    monkeypatch.delenv("AZURE_AI_BILLING_PROFILE")
    budget.settle(
        owner_id=owner, reservation_id=reservation, outcome="KNOWN", input_used=500, output_used=200
    )
    assert budget.usage(owner)["spent"] == 195
    assert budget.usage(owner)["active"] == 0
