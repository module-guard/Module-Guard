"""Linux identity checks only; no Terraform or external provider execution."""

import os
import sys
from dataclasses import replace
from uuid import uuid4

import pytest

from app.services.ai_process_identity import IdentityError, current_identity, open_verified
from app.services.ai_worker_lease import AILeaseStore, LeaseError

pytest_plugins = ["tests.test_ai_worker_lease"]


@pytest.mark.skipif(sys.platform != "linux", reason="pidfd identity is Linux-only")
def test_pidfd_identity_rejects_reused_pid_and_wrong_host():
    identity = current_identity()
    fd = open_verified(identity)
    os.close(fd)
    for changed in (
        replace(identity, start=identity.start + 1),
        replace(identity, host="different-host"),
        replace(identity, boot="different-boot"),
    ):
        with pytest.raises(IdentityError):
            open_verified(changed)


@pytest.mark.skipif(sys.platform != "linux", reason="pidfd identity is Linux-only")
def test_registration_is_fenced_and_persistent(prepared):
    from app.models.ai_worker_job import AIWorkerJob

    store, owner, job_id, _, _, _ = prepared
    worker, supervisor = uuid4(), uuid4()
    token = store.claim(job_id, worker)
    identity = current_identity()
    with pytest.raises(LeaseError):
        store.register_process(job_id, worker, uuid4(), supervisor, identity)
    store.register_process(job_id, worker, token, supervisor, identity)
    with store.factory() as session:
        job = session.get(AIWorkerJob, str(job_id))
        assert (job.process_pid, job.process_start, job.supervisor_id) == (
            identity.pid,
            identity.start,
            str(supervisor),
        )
        assert job.process_host == identity.host and job.process_boot == identity.boot
        assert job.lease_owner == str(worker) and job.fence == str(token)
        assert job.process_heartbeat is not None
    with pytest.raises(LeaseError):
        AILeaseStore(store.factory).register_process(job_id, worker, token, supervisor, identity)


@pytest.mark.skipif(sys.platform != "linux", reason="pidfd identity is Linux-only")
def test_unidentifiable_process_is_not_signalled_or_released(prepared):
    from sqlalchemy import update

    from app.ai.storage import runs
    from app.services.ai_process_recovery import TestProcessRecovery

    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)
    identity = replace(current_identity(), host="wrong-host")
    store.register_process(job, worker, token, uuid4(), identity)
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    store.request_cancel(owner, job)
    recovery = TestProcessRecovery(store.factory, uuid4())
    try:
        recovery.poll()
        assert not recovery.handles
        assert store.get(owner, job)["status"] == "RUNNING"
        assert budget.reservation(owner, reservation)["status"] == "RESERVED"
        assert budget.usage(owner)["active"] == 1
    finally:
        recovery.close()
