"""OCI orphan discovery and recovery. No Terraform and no model API.

DB-state tests use a fake runtime and run on SQLite (or PostgreSQL via AI_LEASE_TEST_DATABASE_URL).
Real-container tests need AI_OCI_INTEGRATION=1 and use a private PostgreSQL container; SQLite files
are never shared with containers here (unsupported on Docker Desktop, see ai-analysis.md).
"""

import os
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.ai.storage import runs
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_test_isolation import OCIProbeIsolation
from app.services.ai_oci_test_orphans import OCIOrphanRecovery
from app.services.ai_oci_test_terminator import OCIProbeTerminator, TerminationError
from app.services.ai_worker_lease import LeaseError
from tests.test_ai_oci_termination import IMAGE_ID, RUNTIME_ID, FakeRuntime, run_supervisor

pytest_plugins = ["tests.test_ai_oci_termination"]
DOCKER = Path("/usr/local/bin/docker")
START_HASH = "a" * 64  # stands in for sha256 of a broker-injected start secret
oci = pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI only")


def expire(store, job):
    with store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(oci_deadline=0)
        )


def close_open_intent(store, job):
    """The PostgreSQL database is shared by a module's tests: never leave an open intent behind."""
    with store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob)
            .where(AIWorkerJob.id == str(job), AIWorkerJob.oci_phase == "INTENT")
            .values(status="CANCELLED")
        )


def snapshot(c):
    with c.store.factory() as session:
        job = session.get(AIWorkerJob, str(c.job))
        run = session.execute(
            select(runs.c.status, runs.c.error_code).where(runs.c.id == str(c.run_id))
        ).one()
        return job, run


def assert_orphan_cleaned(c):
    job, run = snapshot(c)
    assert (job.status, job.oci_phase, job.oci_cleanup_result) == (
        "CANCELLED",
        "ORPHANED",
        "ORPHANED",
    )
    assert job.oci_slot_released and job.oci_exit_verified_at and job.oci_deleted_at
    assert (run.status, run.error_code) == ("CANCELLED", "OCI_ORPHAN")
    # Never sent: the whole reservation is released exactly once; nothing is charged.
    assert c.budget.reservation(c.owner, c.reservation)["status"] == "RELEASED"
    usage = c.budget.usage(c.owner)
    assert (usage["active"], usage["spent"], usage["reserved"]) == (0, 0, 0)


def assert_unknown_untouched(c):
    job, run = snapshot(c)
    assert (job.status, job.oci_cleanup_result) == ("UNKNOWN", "ORPHAN_UNCONFIRMED")
    assert run.status == "UNKNOWN" and not job.oci_slot_released and job.oci_container_id is None
    assert c.budget.usage(c.owner)["active"] == 1  # slot kept, nothing refunded
    assert c.budget.reservation(c.owner, c.reservation)["status"] == "RESERVED"


@pytest.fixture
def intent(db_mode, prepared):
    store, owner, job, reservation, budget, _ = prepared
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    supervisor = uuid4()
    nonce = store.begin_test_oci_intent(
        owner, job, supervisor, IMAGE_ID, RUNTIME_ID, intent_seconds=3600
    )
    yield SimpleNamespace(
        store=store, owner=owner, job=job, reservation=reservation, budget=budget, run_id=run_id,
        supervisor=supervisor, nonce=nonce, container=uuid4().hex + uuid4().hex,
        recovery=OCIOrphanRecovery(store.factory, DOCKER),
    )  # fmt: skip
    close_open_intent(store, job)


def intent_job(c):
    return next(j for j, _ in c.recovery._intents() if j["id"] == str(c.job))


def test_intent_job_is_not_startable_by_any_worker(intent):
    c = intent
    with pytest.raises(LeaseError):  # OCI Worker: needs a registered AND approved container
        c.store.claim(c.job, uuid4(), test_oci=True)
    with pytest.raises(LeaseError):  # plain Worker: an intent marks the job as OCI-managed
        c.store.claim(c.job, uuid4())
    with pytest.raises(LeaseError):  # approval needs a registered container first
        c.store.approve_test_oci(c.owner, c.job, c.container, c.supervisor)
    assert c.budget.reservation(c.owner, c.reservation)["dispatch_state"] == "NOT_SENT"


def test_registration_requires_the_recorded_intent(intent):
    c = intent
    kwargs = dict(runtime_id=RUNTIME_ID)
    with pytest.raises(LeaseError):  # legacy no-nonce registration cannot bypass an intent
        c.store.register_test_oci(c.owner, c.job, c.container, c.supervisor, IMAGE_ID, **kwargs)
    with pytest.raises(LeaseError):  # wrong nonce
        c.store.register_test_oci(
            c.owner,
            c.job,
            c.container,
            c.supervisor,
            IMAGE_ID,
            nonce=uuid4(),
            start_hash=START_HASH,
            **kwargs,
        )
    with pytest.raises(LeaseError):  # wrong image than the intent recorded
        c.store.register_test_oci(
            c.owner,
            c.job,
            c.container,
            c.supervisor,
            "sha256:" + "d" * 64,
            nonce=c.nonce,
            start_hash=START_HASH,
            **kwargs,
        )
    with pytest.raises(LeaseError):  # an intent registration must carry the start-secret hash
        c.store.register_test_oci(
            c.owner, c.job, c.container, c.supervisor, IMAGE_ID, nonce=c.nonce, **kwargs
        )
    c.store.register_test_oci(
        c.owner,
        c.job,
        c.container,
        c.supervisor,
        IMAGE_ID,
        nonce=c.nonce,
        start_hash=START_HASH,
        **kwargs,
    )
    with pytest.raises(LeaseError):  # the plain approval path can never approve an intent job
        c.store.approve_test_oci(c.owner, c.job, c.container, c.supervisor)
    approval = dict(
        container_id=c.container,
        supervisor_id=c.supervisor,
        nonce=c.nonce,
        image_id=IMAGE_ID,
        timeout_seconds=600,
    )
    for forged in (
        {"start_hash": "b" * 64},  # not the registered secret hash
        {"start_hash": START_HASH, "nonce": uuid4()},
        {"start_hash": START_HASH, "supervisor_id": uuid4()},
        {"start_hash": START_HASH, "container_id": uuid4().hex + uuid4().hex},
    ):
        with pytest.raises(LeaseError):
            c.store.approve_attested(c.owner, c.job, **{**approval, **forged})
    c.store.approve_attested(c.owner, c.job, **approval, start_hash=START_HASH)
    assert snapshot(c)[0].oci_phase == "APPROVED"
    secret = "c" * 64  # a Worker needs the secret, the nonce AND the container's own hostname
    with pytest.raises(LeaseError):
        c.store.claim_attested(
            c.job, uuid4(), secret=secret, nonce=c.nonce, container_prefix=c.container[:12]
        )


def test_adoption_waits_for_expiry_then_happens_once_and_fences_the_launcher(intent):
    c = intent
    assert c.recovery._adopt(intent_job(c), c.container) is False  # launcher's window still open
    expire(c.store, c.job)
    job_dict = intent_job(c)
    assert c.recovery._adopt(job_dict, c.container) is True
    assert c.recovery._adopt(job_dict, uuid4().hex + uuid4().hex) is False  # a second adopter loses
    job = snapshot(c)[0]
    assert (job.oci_phase, job.cancel_requested, job.oci_container_id) == (
        "REGISTERED",
        True,
        c.container,
    )
    assert not [j for j, _ in c.recovery._intents() if j["id"] == str(c.job)]  # no second adopter
    with pytest.raises(LeaseError):  # the returning launcher can neither register ...
        c.store.register_test_oci(
            c.owner,
            c.job,
            c.container,
            c.supervisor,
            IMAGE_ID,
            nonce=c.nonce,
            start_hash=START_HASH,
            runtime_id=RUNTIME_ID,
        )
    with pytest.raises(LeaseError):  # ... nor approve, nor start a Worker
        c.store.approve_test_oci(c.owner, c.job, c.container, c.supervisor)
    with pytest.raises(LeaseError):
        c.store.claim(c.job, uuid4(), test_oci=True)


def test_adopted_orphan_is_terminated_and_released_once(intent):
    c = intent
    terminator = OCIProbeTerminator(c.store.factory, FakeRuntime(c.supervisor, c.container))
    assert terminator.terminate(c.owner, c.job, "ORPHANED") == "BUSY"  # not adopted: no trigger
    expire(c.store, c.job)
    assert c.recovery._adopt(intent_job(c), c.container)
    assert terminator.terminate(c.owner, c.job, "ORPHANED") == "TERMINATED"
    assert_orphan_cleaned(c)
    assert terminator.terminate(c.owner, c.job, "ORPHANED") == "BUSY"
    assert_orphan_cleaned(c)  # no double release


def test_inconsistent_reservation_is_quarantined_not_adopted(intent):
    c = intent
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation)  # maybe sent
    expire(c.store, c.job)
    assert c.recovery._adopt(intent_job(c), c.container) is False
    c.recovery._quarantine(intent_job(c))
    job, run = snapshot(c)
    assert job.status == "UNKNOWN" and run.status == "UNKNOWN" and job.oci_container_id is None
    assert c.budget.usage(c.owner)["active"] == 1  # slot kept, no refund


def test_registered_jobs_are_never_orphan_candidates(intent):
    c = intent
    c.store.register_test_oci(
        c.owner,
        c.job,
        c.container,
        c.supervisor,
        IMAGE_ID,
        nonce=c.nonce,
        start_hash=START_HASH,
        runtime_id=RUNTIME_ID,
    )
    expire(c.store, c.job)
    assert not [j for j, _ in c.recovery._intents() if j["id"] == str(c.job)]
    stale = {
        "id": str(c.job), "owner_id": str(c.owner), "oci_nonce": str(c.nonce),
        "oci_test_owner": str(c.supervisor), "oci_image_id": IMAGE_ID, "oci_runtime_id": RUNTIME_ID,
    }  # fmt: skip
    assert c.recovery._adopt(stale, uuid4().hex + uuid4().hex) is False  # registered: not adoptable
    assert snapshot(c)[0].oci_phase == "REGISTERED" and not snapshot(c)[0].cancel_requested


# ----------------------------- real containers + private PostgreSQL -----------------------------


@pytest.fixture
def launch(pg, prepared, sandbox):
    """A job with a recorded intent whose launcher 'died' before registering anything."""
    store, owner, job, reservation, budget, url = prepared
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    supervisor = UUID(sandbox.owner)
    nonce = store.begin_test_oci_intent(
        owner, job, supervisor, sandbox.local_image_id(), sandbox.runtime_identity(),
        intent_seconds=3600,
    )  # fmt: skip
    c = SimpleNamespace(
        store=store, owner=owner, job=job, reservation=reservation, budget=budget, run_id=run_id,
        supervisor=supervisor, nonce=nonce, url=url, sandbox=sandbox, created=[],
        recovery=OCIOrphanRecovery(store.factory, DOCKER),
    )  # fmt: skip
    yield c
    for container in c.created:
        sandbox._run(["rm", "-f", container])
    close_open_intent(store, job)


def make(c, *, started=False, runtime=None, nonce="default", job=None):
    runtime = runtime or c.sandbox
    container = runtime.create_tree_probe(job or c.job, c.nonce if nonce == "default" else nonce)
    c.created.append(container)
    if started:
        c.sandbox._run(["start", container])
    return container


def present(c, container):
    return c.sandbox.exists(container)


def running_now(c, container):
    return c.sandbox._run(["inspect", "--format", "{{.State.Running}}", container]) == "true"


@oci
@pytest.mark.parametrize("started", [False, True])
def test_supervisor_finds_and_removes_unregistered_container(launch, tmp_path, started):
    c = launch
    container = make(
        c, started=started
    )  # launcher died here: created (maybe started), unregistered
    assert snapshot(c)[0].oci_container_id is None and present(c, container)
    expire(c.store, c.job)  # the launcher's registration window has passed
    assert run_supervisor(c, tmp_path).returncode == 0  # discovery runs from the Supervisor's start
    assert not present(c, container)  # runtime-confirmed gone, escaped descendants included
    assert_orphan_cleaned(c)
    again = run_supervisor(c, tmp_path)  # idempotent: nothing left to do, nothing re-released
    assert again.returncode == 0
    assert_orphan_cleaned(c)
    with pytest.raises(LeaseError):  # the dead launcher's job can never be started afterwards
        c.store.claim(c.job, uuid4(), test_oci=True)


@oci
def test_launcher_inside_its_window_is_never_raced(launch):
    c = launch
    container = make(c)
    assert c.recovery.recover() == 1  # open intent: counted, not touched
    assert present(c, container) and snapshot(c)[0].oci_phase == "INTENT"
    state = c.sandbox.inspect(container, c.job)
    c.store.register_test_oci(
        c.owner, c.job, container, c.supervisor, state["image_id"], nonce=c.nonce, start_hash=START_HASH,
        runtime_id=c.sandbox.runtime_identity(),
    )  # fmt: skip
    expire(c.store, c.job)
    assert c.recovery.recover() == 0  # registered in time: no longer an orphan candidate
    c.store.approve_attested(
        c.owner, c.job, container_id=container, supervisor_id=c.supervisor, nonce=c.nonce,
        image_id=state["image_id"], start_hash=START_HASH, timeout_seconds=600,
    )  # fmt: skip
    assert present(c, container) and snapshot(c)[0].oci_phase == "APPROVED"


@oci
def test_launcher_returning_after_adoption_is_fenced(launch, tmp_path):
    c = launch
    container = make(c)
    expire(c.store, c.job)
    assert c.recovery.recover() == 0
    assert snapshot(c)[0].oci_container_id == container  # adopted, not yet deleted
    with pytest.raises(LeaseError):
        c.store.register_test_oci(
            c.owner, c.job, container, c.supervisor, snapshot(c)[0].oci_image_id,
            nonce=c.nonce, start_hash=START_HASH, runtime_id=c.sandbox.runtime_identity(),
        )  # fmt: skip
    with pytest.raises(LeaseError):
        c.store.approve_attested(
            c.owner, c.job, container_id=container, supervisor_id=c.supervisor, nonce=c.nonce,
            image_id=snapshot(c)[0].oci_image_id, start_hash=START_HASH, timeout_seconds=600,
        )  # fmt: skip
    assert run_supervisor(c, tmp_path).returncode == 0
    assert not present(c, container)
    assert_orphan_cleaned(c)


@oci
def test_crash_before_container_creation_is_unknown_and_creates_nothing(launch, tmp_path):
    c = launch
    expire(c.store, c.job)
    assert run_supervisor(c, tmp_path).returncode == 0
    assert_unknown_untouched(c)
    assert c.sandbox.find_launch_candidates(c.job, c.nonce) == []  # the Supervisor created nothing
    assert run_supervisor(c, tmp_path).returncode == 0  # never retried or re-run
    assert_unknown_untouched(c)


@oci
def test_foreign_owner_container_is_never_touched(launch, tmp_path):
    c = launch
    other = OCIProbeIsolation(
        executable=DOCKER, image="module-guard-api:latest", app_environment="test"
    )  # a different owner label, same job and same nonce
    container = make(c, started=True, runtime=other)
    expire(c.store, c.job)
    assert run_supervisor(c, tmp_path).returncode == 0
    assert present(c, container) and running_now(c, container)
    assert_unknown_untouched(c)


@oci
def test_container_with_other_nonce_is_never_touched(launch, tmp_path):
    c = launch
    container = make(c, started=True, nonce=uuid4())
    expire(c.store, c.job)
    assert run_supervisor(c, tmp_path).returncode == 0
    assert present(c, container) and running_now(c, container)
    assert_unknown_untouched(c)


@oci
def test_image_mismatch_is_rejected_untouched(launch, tmp_path):
    c = launch
    container = make(c, started=True)
    with c.store.factory.begin() as session:  # the recorded intent names a different image
        session.execute(
            update(AIWorkerJob)
            .where(AIWorkerJob.id == str(c.job))
            .values(oci_image_id="sha256:" + "e" * 64)
        )
    expire(c.store, c.job)
    assert run_supervisor(c, tmp_path).returncode == 0
    assert present(c, container) and running_now(c, container)
    assert_unknown_untouched(c)


@oci
def test_runtime_mismatch_is_rejected_untouched(launch, tmp_path):
    c = launch
    container = make(c, started=True)
    with c.store.factory.begin() as session:  # intent was recorded on some other host/daemon
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_runtime_id="f" * 64)
        )
    expire(c.store, c.job)
    assert run_supervisor(c, tmp_path).returncode == 0
    assert present(c, container) and running_now(c, container)
    assert_unknown_untouched(c)


@oci
def test_ambiguous_candidates_are_all_left_alone(launch, tmp_path):
    c = launch
    first, second = make(c, started=True), make(c, started=True)
    expire(c.store, c.job)
    assert run_supervisor(c, tmp_path).returncode == 0
    assert running_now(c, first) and running_now(c, second)
    assert_unknown_untouched(c)


@oci
def test_possibly_sent_reservation_is_unknown_not_adopted(launch, tmp_path):
    c = launch
    container = make(c, started=True)
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation)  # unclear remote state
    expire(c.store, c.job)
    assert run_supervisor(c, tmp_path).returncode == 0
    job, run = snapshot(c)
    assert job.status == "UNKNOWN" and run.status == "UNKNOWN" and job.oci_container_id is None
    assert running_now(c, container)  # no signal to a container we cannot prove never sent
    usage = c.budget.usage(c.owner)
    assert usage["active"] == 1 and usage["reserved"] > 0  # no refund, slot kept
    assert run_supervisor(c, tmp_path).returncode == 0  # and no automatic re-run
    assert snapshot(c)[0].status == "UNKNOWN"


@oci
def test_two_supervisors_race_on_one_orphan(launch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    c = launch
    container = make(c, started=True)
    expire(c.store, c.job)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run_supervisor(c, tmp_path), range(2)))
    assert all(r.returncode == 0 for r in results)
    assert not present(c, container)
    assert_orphan_cleaned(c)  # released exactly once, not twice


@oci
def test_supervisor_dying_mid_cleanup_is_resumed_by_the_next_one(launch, tmp_path):
    c = launch
    container = make(c, started=True)
    expire(c.store, c.job)
    assert c.recovery.recover() == 0  # adopted by a first Supervisor ...
    runtime = OCIProbeIsolation(
        executable=DOCKER, image="module-guard-api:latest", app_environment="test",
        test_owner=c.supervisor,
    )  # fmt: skip
    terminator = OCIProbeTerminator(c.store.factory, runtime)
    original = terminator._write

    def die_after_exit_evidence(*args, **values):
        original(*args, **values)
        if "oci_exit_verified_at" in values:
            raise RuntimeError("supervisor killed")

    terminator._write = die_after_exit_evidence
    with pytest.raises(RuntimeError):  # ... which dies after stopping but before deleting
        terminator.terminate(c.owner, c.job, "ORPHANED")
    job = snapshot(c)[0]
    assert job.status == "QUEUED" and job.oci_exit_verified_at and not job.oci_deleted_at
    assert present(c, container) and c.budget.usage(c.owner)["active"] == 1
    stale = UUID(job.oci_cleanup_token)
    with c.store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_cleanup_until=0)
        )
    assert run_supervisor(c, tmp_path).returncode == 0  # a restarted Supervisor finishes the job
    assert not present(c, container)
    assert_orphan_cleaned(c)
    with pytest.raises(TerminationError):  # the dead Supervisor's token is fenced out
        terminator._write(c.job, stale, oci_exit_code=1)


def test_azure_orphan_recovery_is_provider_scoped_and_releases_once(intent):
    c = intent
    with c.store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(c.run_id)).values(provider="azure"))
    recovery = OCIOrphanRecovery(
        c.store.factory, None, runtime_for=lambda job: None, provider="azure"
    )
    assert not [job for job, _ in c.recovery._intents() if job["id"] == str(c.job)]
    expire(c.store, c.job)
    job = next(job for job, _ in recovery._intents() if job["id"] == str(c.job))
    assert recovery._adopt(job, c.container)
    terminator = OCIProbeTerminator(c.store.factory, FakeRuntime(c.supervisor, c.container))
    assert terminator.terminate(c.owner, c.job, "ORPHANED") == "TERMINATED"
    assert_orphan_cleaned(c)
    assert terminator.terminate(c.owner, c.job, "ORPHANED") == "BUSY"
