"""DB-only cleanup fencing tests; no network, Terraform, or Docker execution."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.ai.storage import runs
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_test_finalizer import FinalizerError, OCIProbeFinalizer
from app.services.ai_worker_lease import LeaseError, lease_condition

pytest_plugins = ["tests.test_ai_worker_lease"]


@pytest.fixture
def result_saved(prepared):
    store, owner, job, reservation, budget, _ = prepared
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    supervisor, worker = uuid4(), uuid4()
    store.register_test_oci(
        owner, job, "a" * 64, supervisor, "sha256:" + "b" * 64, runtime_id="c" * 64
    )
    store.approve_test_oci(owner, job, "a" * 64, supervisor)
    fence = store.claim(job, worker, test_oci=True)
    predicate = lambda session: lease_condition(session, job, worker, fence, owner, reservation)  # noqa: E731
    budget.mark_dispatched(owner_id=owner, reservation_id=reservation, fence=predicate)
    budget.record_usage(
        owner_id=owner, reservation_id=reservation, input_used=10, output_used=5, fence=predicate
    )
    store.finish_result(job, worker, fence, {"total_tokens": 15}, 1)
    runtime = SimpleNamespace(owner=str(supervisor))
    return store, owner, job, worker, fence, budget, OCIProbeFinalizer(store.factory, runtime)


def test_cleanup_fence_invalidates_expired_worker_and_stale_cleanup(result_saved):
    store, owner, job, worker, fence, budget, finalizer = result_saved
    first, second = uuid4(), uuid4()
    with store.factory.begin() as session:
        session.execute(update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(lease_until=0))
    assert finalizer._claim(owner, job, worker, fence, first) == "CLAIMED"
    with pytest.raises(LeaseError):
        store.heartbeat(job, worker, fence)
    with store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(oci_cleanup_until=0)
        )
    assert finalizer._claim(owner, job, worker, fence, second) == "CLAIMED"
    with pytest.raises(FinalizerError):
        finalizer._write(job, first, oci_exit_code=0)
    assert budget.usage(owner)["active"] == 1


def test_two_cleanup_claimants_have_one_winner(result_saved):
    store, owner, job, worker, fence, budget, finalizer = result_saved
    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = list(
            executor.map(lambda _: finalizer._claim(owner, job, worker, fence, uuid4()), range(2))
        )
    assert sorted(claims) == ["BUSY", "CLAIMED"]
    assert budget.usage(owner)["active"] == 1
