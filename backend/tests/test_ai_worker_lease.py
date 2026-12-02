import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_budget import AIBudgetService
from app.services.ai_worker_lease import AILeaseStore, LeaseError
from app.utils.subprocess import ProcessRunner
from tests.test_ai_budget import create_run, reserve


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 19)

    monkeypatch.setattr("app.services.ai_budget.date", FixedDate)
    url = os.getenv("AI_LEASE_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'leases.sqlite'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    budget, owner = AIBudgetService(factory), uuid4()
    budget.create_account(owner, budget_limit=10000, request_limit=2, active_limit=1)
    run = create_run(budget, owner)
    reservation = reserve(budget, owner, run, "lease-test")
    store = AILeaseStore(factory)
    job = store.enqueue(owner, run, reservation)
    yield store, owner, job, reservation, budget, url
    engine.dispose()


def test_heartbeat_fence_expiry_never_reclaims(prepared):
    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)
    store.heartbeat(job, worker, token)
    assert "fence" not in store.get(owner, job)
    with pytest.raises(LeaseError):
        store.heartbeat(job, uuid4(), token)
    with store.factory.begin() as session:
        session.execute(update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(lease_until=0))
    with pytest.raises(LeaseError):
        store.finish(job, worker, token)
    store.mark_expired_unknown(job)
    assert store.get(owner, job)["status"] == "UNKNOWN"
    with pytest.raises(LeaseError):
        store.claim(job, uuid4())
    assert budget.reservation(owner, reservation)["status"] == "RESERVED"
    assert budget.usage(owner)["active"] == 1


def test_owner_cancel_blocks_completion(prepared):
    store, owner, job, *_ = prepared
    worker, outsider = uuid4(), uuid4()
    token = store.claim(job, worker)
    with pytest.raises(LeaseError):
        store.request_cancel(outsider, job)
    store.request_cancel(owner, job)
    assert store.get(owner, job)["cancel_requested"] is True
    with pytest.raises(LeaseError):
        store.finish(job, worker, token)


def test_two_os_processes_compete_for_same_job(prepared):
    store, owner, job, *_rest, url = prepared
    root = Path(__file__).resolve().parents[1]
    child = root / "tests" / "fixtures" / "ai_lease_claim_process.py"
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(root), "LANG": "C.UTF-8"}

    def attempt(_):
        result = ProcessRunner().run(
            [sys.executable, str(child), url, str(job), str(uuid4())],
            cwd=root,
            timeout=20,
            env=env,
            output_limit=10000,
        )
        assert result.returncode == 0
        return result.stdout.strip()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["CLAIMED", "REJECTED"]
    assert store.get(owner, job)["status"] == "RUNNING"


def test_process_runner_timeout_reaps_actual_child(tmp_path):
    from app.core.exceptions import ScanTimeoutError

    root = Path(__file__).resolve().parents[1]
    pid_file = tmp_path / "pid"
    child = root / "tests" / "fixtures" / "ai_lease_wait_process.py"
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(root), "LANG": "C.UTF-8"}
    with pytest.raises(ScanTimeoutError):
        ProcessRunner().run(
            [sys.executable, str(child), str(pid_file)],
            cwd=root,
            timeout=1,
            env=env,
            output_limit=10000,
        )
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_completion_requires_settlement_and_result(prepared):
    from app.services.ai_budget import BudgetError
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)
    with pytest.raises(LeaseError):
        store.finish(job, worker, token)
    with pytest.raises(BudgetError):
        budget.settle(owner_id=owner, reservation_id=reservation, outcome="NOT_SENT")
    fence = lambda session: lease_condition(session, job, worker, token, owner, reservation)  # noqa: E731
    budget.mark_dispatched(owner_id=owner, reservation_id=reservation, fence=fence)
    with pytest.raises(BudgetError):
        budget.settle(
            owner_id=owner, reservation_id=reservation, outcome="KNOWN", input_used=0, output_used=0
        )
    assert budget.usage(owner)["active"] == 1
    budget.record_usage(
        owner_id=owner, reservation_id=reservation, input_used=0, output_used=0, fence=fence
    )
    store.finish_result(job, worker, token, {"total_tokens": 0}, 1)
    assert store.get(owner, job)["status"] == "COMPLETED"


def test_fenced_result_and_settlement_are_atomic(prepared):
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)

    def fence(session):
        return lease_condition(session, job, worker, token, owner, reservation)

    budget.mark_dispatched(owner_id=owner, reservation_id=reservation, fence=fence)
    budget.record_usage(
        owner_id=owner, reservation_id=reservation, input_used=40, output_used=5, fence=fence
    )
    store.finish_result(job, worker, token, {"total_tokens": 45}, 10)
    assert store.get(owner, job)["status"] == "COMPLETED"
    assert budget.usage(owner)["spent"] == 20
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory() as session:
        # RunStore.get is scan-scoped; inspect the persisted run by its ID here.
        from sqlalchemy import select

        from app.ai.storage import runs

        row = session.execute(select(runs).where(runs.c.id == run_id)).mappings().one()
        assert row["status"] == "COMPLETED" and row["report"]["total_tokens"] == 45
    with pytest.raises(LeaseError):
        store.finish_result(job, worker, token, {"total_tokens": 45}, 10)


def test_expired_fence_cannot_record_or_finalize(prepared):
    from app.services.ai_budget import BudgetError
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)

    def fence(session):
        return lease_condition(session, job, worker, token, owner, reservation)

    budget.mark_dispatched(owner_id=owner, reservation_id=reservation, fence=fence)
    with store.factory.begin() as session:
        session.execute(update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(lease_until=0))
    with pytest.raises(BudgetError):
        budget.record_usage(
            owner_id=owner, reservation_id=reservation, input_used=1, output_used=1, fence=fence
        )
    with pytest.raises(LeaseError):
        store.finish_result(job, worker, token, {"total_tokens": 2}, 10)
    assert budget.reservation(owner, reservation)["status"] == "RESERVED"


def test_finalization_failure_rolls_back_everything(prepared):
    from sqlalchemy import select

    from app.ai.storage import runs
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)

    def fence(session):
        return lease_condition(session, job, worker, token, owner, reservation)

    budget.mark_dispatched(owner_id=owner, reservation_id=reservation, fence=fence)
    budget.record_usage(
        owner_id=owner, reservation_id=reservation, input_used=40, output_used=5, fence=fence
    )
    run_id = budget.reservation(owner, reservation)["run_id"]
    with pytest.raises(LeaseError):
        store.finish_result(job, worker, token, {"total_tokens": 44}, 10)
    assert store.get(owner, job)["status"] == "RUNNING"
    assert budget.reservation(owner, reservation)["status"] == "RESERVED"
    assert budget.usage(owner)["spent"] == 0
    with store.factory() as session:
        assert session.scalar(select(runs.c.status).where(runs.c.id == run_id)) == "RUNNING"


def test_expiry_after_dispatch_settles_unknown_without_releasing_slot(prepared):
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)

    def fence(session):
        return lease_condition(session, job, worker, token, owner, reservation)

    budget.mark_dispatched(owner_id=owner, reservation_id=reservation, fence=fence)
    with store.factory.begin() as session:
        session.execute(update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(lease_until=0))
    store.mark_expired_unknown(job)
    state = budget.reservation(owner, reservation)
    assert state["status"] == "UNKNOWN" and state["settled_amount"] == state["reserved_amount"]
    assert budget.usage(owner)["active"] == 1
    with pytest.raises(LeaseError):
        store.claim(job, uuid4())
    with pytest.raises(LeaseError):
        store.finish_result(job, worker, token, {"total_tokens": 0}, 1)


@pytest.mark.parametrize("dispatched", [False, True])
def test_supervisor_startup_quarantines_expired_without_reexecution(prepared, tmp_path, dispatched):
    from app.ai.storage import runs
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, url = prepared
    worker = uuid4()
    token = store.claim(job, worker)
    if dispatched:
        budget.mark_dispatched(
            owner_id=owner,
            reservation_id=reservation,
            fence=lambda session: lease_condition(session, job, worker, token, owner, reservation),
        )
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
        session.execute(update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(lease_until=0))
    root = Path(__file__).resolve().parents[1]
    result = ProcessRunner().run(
        [
            sys.executable,
            "-m",
            "app.services.ai_persistent_supervisor",
            "--test-fake",
            "--idle-exit-seconds",
            "1",
        ],
        cwd=root,
        timeout=15,
        env={
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(root),
            "LANG": "C.UTF-8",
            "APP_ENVIRONMENT": "test",
            "DATABASE_URL": url,
            "SNAPSHOT_ROOT": str(tmp_path),
        },
        output_limit=10000,
    )
    assert result.returncode == 0
    assert store.get(owner, job)["status"] == "UNKNOWN"
    state = budget.reservation(owner, reservation)
    assert state["status"] == ("UNKNOWN" if dispatched else "RESERVED")
    assert budget.usage(owner)["active"] == 1
    if dispatched:
        assert state["settled_amount"] == state["reserved_amount"]
    with pytest.raises(LeaseError):
        store.claim(job, uuid4())
    with pytest.raises(LeaseError):
        store.finish_result(job, worker, token, {"total_tokens": 0}, 1)


@pytest.mark.parametrize("dispatched", [False, True])
def test_unconfirmed_tree_quarantine_fences_and_preserves_slot(prepared, dispatched):
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)
    if dispatched:
        budget.mark_dispatched(
            owner_id=owner,
            reservation_id=reservation,
            fence=lambda session: lease_condition(session, job, worker, token, owner, reservation),
        )
    with pytest.raises(LeaseError):
        store.quarantine_unconfirmed(job, worker, token=uuid4())
    store.quarantine_unconfirmed(job, worker, token=token)
    state = budget.reservation(owner, reservation)
    assert state["status"] == ("UNKNOWN" if dispatched else "RESERVED")
    assert budget.usage(owner)["active"] == 1
    if dispatched:
        assert state["settled_amount"] == state["reserved_amount"]
    else:
        from app.services.ai_budget import BudgetError

        with pytest.raises(BudgetError):
            budget.settle(owner_id=owner, reservation_id=reservation, outcome="NOT_SENT")
        assert budget.usage(owner)["active"] == 1
    with pytest.raises(LeaseError):
        store.quarantine_unconfirmed(job, worker, token=token)
    with pytest.raises(LeaseError):
        store.finish_result(job, worker, token, {"total_tokens": 0}, 1)


def test_oci_approval_is_required_and_result_does_not_release_slot(prepared):
    from app.models.ai_worker_job import AIWorkerJob
    from app.services.ai_budget import BudgetError
    from app.services.ai_worker_lease import lease_condition

    store, owner, job, reservation, budget, _ = prepared
    worker, supervisor = uuid4(), uuid4()
    container, image = "a" * 64, "sha256:" + "b" * 64
    from app.ai.storage import runs

    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    store.register_test_oci(owner, job, container, supervisor, image)
    with pytest.raises(LeaseError):
        store.claim(job, worker)
    with pytest.raises(LeaseError):
        store.claim(job, worker, test_oci=True)
    with pytest.raises(LeaseError):
        store.approve_test_oci(owner, job, container, uuid4())
    store.approve_test_oci(owner, job, container, supervisor)
    token = store.claim(job, worker, test_oci=True)
    fence = lambda session: lease_condition(session, job, worker, token, owner, reservation)  # noqa: E731
    budget.mark_dispatched(owner_id=owner, reservation_id=reservation, fence=fence)
    budget.record_usage(
        owner_id=owner, reservation_id=reservation, input_used=10, output_used=5, fence=fence
    )
    store.finish_result(job, worker, token, {"total_tokens": 15}, 1)
    assert budget.reservation(owner, reservation)["status"] == "SETTLED"
    assert budget.usage(owner)["active"] == 1
    with store.factory() as session:
        from sqlalchemy import select

        from app.ai.storage import RunStore

        row = session.get(AIWorkerJob, str(job))
        assert row.oci_container_id == container and row.oci_phase == "RESULT_SAVED"
        saved_run = session.execute(select(runs).where(runs.c.id == str(run_id))).mappings().one()
        assert saved_run["status"] == "RUNNING"
        assert (
            RunStore(session).reusable(owner, saved_run["scan_id"], saved_run["input_key"]) is None
        )
    with pytest.raises(LeaseError):
        store.finish_result(job, worker, token, {"total_tokens": 15}, 1)
    with pytest.raises(BudgetError):
        budget.settle(
            owner_id=owner,
            reservation_id=reservation,
            outcome="KNOWN",
            input_used=10,
            output_used=5,
        )
    store.quarantine_unconfirmed(job, worker, token=token)
    assert store.get(owner, job)["status"] == "UNKNOWN"
    assert budget.usage(owner)["active"] == 1
    assert budget.reservation(owner, reservation)["status"] == "SETTLED"
