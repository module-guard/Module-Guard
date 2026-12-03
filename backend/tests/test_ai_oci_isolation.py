"""Explicit local OCI integration test; no Terraform or model API calls."""

import os
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.services.ai_oci_test_isolation import IsolationError, OCIProbeIsolation


@pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI integration only")
def test_oci_runtime_isolates_and_stops_escaped_descendants():
    runtime = Path("/usr/local/bin/docker")
    sandbox = OCIProbeIsolation(
        executable=runtime, image="module-guard-api:latest", app_environment="test"
    )
    job = uuid4()
    container = sandbox.create_tree_probe(job)
    try:
        with pytest.raises(IsolationError):
            sandbox.inspect(container, uuid4())
        other = OCIProbeIsolation(
            executable=runtime, image="module-guard-api:latest", app_environment="test"
        )
        with pytest.raises(IsolationError):
            other.kill_and_remove(container, job)
        sandbox.start(container, job)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            assert sandbox.inspect(container, job)["running"]
            process_list = sandbox._run(["top", container, "-eo", "pid,ppid,sid"])
            if len(process_list.splitlines()) >= 4:
                break
            time.sleep(0.1)
        assert len(process_list.splitlines()) >= 4
        assert len({line.split()[2] for line in process_list.splitlines()[1:]}) >= 2
    finally:
        sandbox.kill_and_remove(container, job)
    with pytest.raises(IsolationError):
        sandbox.inspect(container, job)


def test_oci_experiment_rejects_production():
    with pytest.raises(IsolationError):
        OCIProbeIsolation(
            executable=Path("/usr/local/bin/docker"),
            image="module-guard-api:latest",
            app_environment="production",
        )


def register_and_approve(sandbox, jobs, owner, job, container):
    from uuid import UUID

    state = sandbox.inspect(container, job)
    supervisor = UUID(sandbox.owner)
    jobs.register_test_oci(
        owner,
        job,
        container,
        supervisor,
        state["image_id"],
        runtime_id=sandbox.runtime_identity(),
    )
    with jobs.factory() as session:
        from app.models.ai_worker_job import AIWorkerJob

        record = session.get(AIWorkerJob, str(job))
        assert record.oci_container_id == container and record.oci_phase == "REGISTERED"
    jobs.approve_test_oci(owner, job, container, supervisor)


def finalize_and_assert(
    jobs, sandbox, budget, owner, job, container, *, simulate_crash=False, allow_nonzero=False
):
    from concurrent.futures import ThreadPoolExecutor
    from uuid import UUID

    from app.models.ai_worker_job import AIWorkerJob
    from app.services.ai_oci_test_finalizer import FinalizerError, OCIProbeFinalizer
    from app.services.ai_worker_lease import LeaseError

    with jobs.factory() as session:
        row = session.get(AIWorkerJob, str(job))
        worker, fence = UUID(row.lease_owner), UUID(row.fence)
    finalizer = OCIProbeFinalizer(jobs.factory, sandbox)
    with pytest.raises(FinalizerError):
        finalizer.finalize(uuid4(), job, worker, fence)
    with pytest.raises(FinalizerError):
        finalizer.finalize(owner, job, worker, uuid4())
    assert budget.usage(owner)["active"] == 1
    if simulate_crash:
        from unittest.mock import patch

        from sqlalchemy import update

        if simulate_crash == "before_delete":
            real_run = sandbox._run

            def crash_before_delete(args):
                if args[0] == "rm":
                    raise RuntimeError("test crash")
                return real_run(args)

            with patch.object(sandbox, "_run", side_effect=crash_before_delete):
                with pytest.raises(RuntimeError):
                    finalizer.finalize(owner, job, worker, fence)
        else:
            with patch.object(finalizer, "_complete", side_effect=RuntimeError("test crash")):
                with pytest.raises(RuntimeError):
                    finalizer.finalize(owner, job, worker, fence)
        with jobs.factory.begin() as session:
            saved = session.get(AIWorkerJob, str(job))
            assert saved.oci_exit_verified_at
            assert saved.lease_until == 0
            assert (saved.oci_deleted_at is None) == (simulate_crash == "before_delete")
            session.execute(
                update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(oci_cleanup_until=0)
            )
        assert budget.usage(owner)["active"] == 1
        with pytest.raises(LeaseError):
            jobs.heartbeat(job, worker, fence)
        assert sandbox.exists(container) == (simulate_crash == "before_delete")
    from unittest.mock import patch

    with patch.object(sandbox, "_run", wraps=sandbox._run) as runtime_calls:
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(finalizer.finalize, owner, job, worker, fence) for _ in range(2)]
            assert [call.result() for call in calls] == ["COMPLETED", "COMPLETED"]
        if allow_nonzero:
            assert any(call.args[0][0] == "stop" for call in runtime_calls.call_args_list)
    assert finalizer.finalize(owner, job, worker, fence) == "COMPLETED"
    assert jobs.get(owner, job)["status"] == "COMPLETED"
    assert budget.usage(owner)["active"] == 0
    with jobs.factory() as session:
        row = session.get(AIWorkerJob, str(job))
        assert row.oci_exit_verified_at and row.oci_deleted_at and row.oci_runtime_id
        assert row.oci_slot_released and isinstance(row.oci_exit_code, int)
        assert row.oci_cleanup_result == "COMPLETED"
        if not allow_nonzero:
            assert row.oci_exit_code == 0
    assert not sandbox.exists(container)


def reject_missing_container(jobs, sandbox, budget, owner, job, container):
    from uuid import UUID

    from app.models.ai_worker_job import AIWorkerJob
    from app.services.ai_oci_test_finalizer import FinalizerError, OCIProbeFinalizer

    with jobs.factory() as session:
        row = session.get(AIWorkerJob, str(job))
        worker, fence = UUID(row.lease_owner), UUID(row.fence)
    sandbox.kill_and_remove(container, job)
    with pytest.raises(FinalizerError):
        OCIProbeFinalizer(jobs.factory, sandbox).finalize(owner, job, worker, fence)
    assert jobs.get(owner, job)["status"] == "UNKNOWN"
    assert budget.usage(owner)["active"] == 1
    with jobs.factory() as session:
        row = session.get(AIWorkerJob, str(job))
        assert not row.oci_slot_released and row.oci_deleted_at is None
        assert row.oci_cleanup_result == "UNCONFIRMED"


def reject_crash_after_delete_without_evidence(jobs, sandbox, budget, owner, job, container):
    from unittest.mock import patch
    from uuid import UUID

    from sqlalchemy import update

    from app.models.ai_worker_job import AIWorkerJob
    from app.services.ai_oci_test_finalizer import FinalizerError, OCIProbeFinalizer

    with jobs.factory() as session:
        row = session.get(AIWorkerJob, str(job))
        worker, fence = UUID(row.lease_owner), UUID(row.fence)
    finalizer = OCIProbeFinalizer(jobs.factory, sandbox)
    original = finalizer._write

    def interrupted(*args, **values):
        if "oci_deleted_at" in values:
            raise RuntimeError("test crash after OCI deletion")
        return original(*args, **values)

    with patch.object(finalizer, "_write", side_effect=interrupted):
        with pytest.raises(RuntimeError):
            finalizer.finalize(owner, job, worker, fence)
    assert not sandbox.exists(container)
    with jobs.factory.begin() as session:
        row = session.get(AIWorkerJob, str(job))
        assert row.oci_exit_verified_at and row.oci_deleted_at is None
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(oci_cleanup_until=0)
        )
    with pytest.raises(FinalizerError):
        finalizer.finalize(owner, job, worker, fence)
    assert jobs.get(owner, job)["status"] == "UNKNOWN"
    assert budget.usage(owner)["active"] == 1


def run_automatic_supervisor(settings, jobs, budget, owner, job, sandbox, container, mode):
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from uuid import UUID

    from sqlalchemy import update

    from app.models.ai_worker_job import AIWorkerJob
    from app.services.ai_oci_test_finalizer import FinalizerError, OCIProbeFinalizer
    from app.services.ai_worker_lease import LeaseError
    from app.utils.subprocess import ProcessRunner

    with jobs.factory.begin() as session:
        row = session.get(AIWorkerJob, str(job))
        worker, fence = UUID(row.lease_owner), UUID(row.fence)
        if mode == "auto_expired":
            session.execute(
                update(AIWorkerJob)
                .where(AIWorkerJob.id == str(job))
                .values(
                    lease_until=0,
                    oci_cleanup_token=str(uuid4()),
                    oci_cleanup_until=0,
                )
            )
    root = Path(__file__).resolve().parents[1]
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": os.environ.get("HOME", ""),
        "PYTHONPATH": str(root),
        "APP_ENVIRONMENT": "test",
        "DATABASE_URL": settings.database_url,
        "SNAPSHOT_ROOT": str(settings.snapshot_root),
    }
    if os.getenv("DOCKER_HOST"):
        env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]

    def start(crash=False, after_evidence=False):
        args = [
            sys.executable,
            "-m",
            "app.services.ai_oci_test_supervisor",
            "--test-oci",
            "--docker",
            "/usr/local/bin/docker",
            "--idle-exit-seconds",
            "1",
        ]
        if crash:
            args.append("--test-crash-before-cleanup")
        if after_evidence:
            args.append("--test-crash-after-exit-evidence")
        return ProcessRunner().run(args, cwd=root, timeout=45, env=env, output_limit=10000)

    if mode == "auto_missing":
        sandbox.kill_and_remove(container, job)
    if mode == "auto_cancel":  # cancel raised after the result committed: completion wins
        jobs.request_cancel(owner, job)
    if mode == "auto_cleanup_crash":
        assert start(after_evidence=True).returncode != 0
        with jobs.factory.begin() as session:
            row = session.get(AIWorkerJob, str(job))
            assert row.oci_exit_verified_at and row.oci_deleted_at is None
            assert row.lease_until == 0 and row.oci_cleanup_token
            stale_token = UUID(row.oci_cleanup_token)
            session.execute(
                update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(oci_cleanup_until=0)
            )
        with pytest.raises(FinalizerError):
            OCIProbeFinalizer(jobs.factory, sandbox)._write(job, stale_token, oci_exit_code=999)
        assert budget.usage(owner)["active"] == 1
    if mode == "auto_restart":
        assert start(crash=True).returncode != 0
        assert jobs.get(owner, job)["status"] == "RUNNING"
        assert budget.usage(owner)["active"] == 1
    if mode == "auto_race":
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: start(), range(2)))
        assert all(result.returncode == 0 for result in results)
    else:
        assert start().returncode == 0
    assert start().returncode == 0
    if mode == "auto_missing":
        assert jobs.get(owner, job)["status"] == "UNKNOWN"
        assert budget.usage(owner)["active"] == 1
        assert not sandbox.exists(container)
        with pytest.raises(LeaseError):
            jobs.claim(job, uuid4(), test_oci=True)
        return
    assert jobs.get(owner, job)["status"] == "COMPLETED"
    assert budget.usage(owner)["active"] == 0
    assert not sandbox.exists(container)
    with jobs.factory() as session:
        row = session.get(AIWorkerJob, str(job))
        assert row.oci_slot_released and row.oci_deleted_at and row.oci_exit_verified_at
    with pytest.raises(LeaseError):
        jobs.finish_result(job, worker, fence, {"total_tokens": 30}, 1)
    with pytest.raises(FinalizerError):
        OCIProbeFinalizer(jobs.factory, sandbox)._write(job, uuid4(), oci_deleted_at=None)


def assert_report_saved_while_container_running(sandbox, jobs, budget, owner, job, container):
    from app.models.ai_worker_job import AIWorkerJob

    deadline = time.monotonic() + 20
    phase = None
    while time.monotonic() < deadline:
        with jobs.factory() as session:
            phase = session.get(AIWorkerJob, str(job)).oci_phase
        if phase == "RESULT_SAVED":
            break
        time.sleep(0.05)
    assert phase == "RESULT_SAVED"
    assert jobs.get(owner, job)["status"] == "RUNNING"
    assert sandbox.inspect(container, job)["running"]
    assert budget.usage(owner)["active"] == 1


def verify_inflight_cancel(
    settings, tmp_path, client, scan, run, jobs, budget, owner, job, reservation, sandbox, worker
):
    """Cancel while the Worker is blocked inside the (fake) provider HTTP request."""
    from types import SimpleNamespace

    from app.services.ai_worker_lease import LeaseError
    from tests.test_ai_oci_termination import run_supervisor

    deadline = time.monotonic() + 30
    while budget.reservation(owner, reservation)["dispatch_state"] != "MAYBE_SENT":
        assert time.monotonic() < deadline, "Worker never reached the provider request"
        time.sleep(0.05)
    assert jobs.get(owner, job)["status"] == "RUNNING" and sandbox.inspect(worker, job)["running"]
    assert budget.reservation(owner, reservation)["input_used"] is None  # response still pending
    jobs.request_cancel(owner, job)
    ctx = SimpleNamespace(url=settings.database_url)
    assert run_supervisor(ctx, tmp_path).returncode == 0
    assert not sandbox.exists(worker)
    amount = budget.reservation(owner, reservation)["reserved_amount"]
    after = budget.reservation(owner, reservation)
    assert jobs.get(owner, job)["status"] == "CANCELLED"
    # Remote processing is unknowable: conservative full charge, slot freed exactly once.
    assert after["status"] == "UNKNOWN_CLOSED" and after["input_used"] is None
    usage = budget.usage(owner)
    assert (usage["active"], usage["reserved"], usage["spent"]) == (0, 0, amount)
    with pytest.raises(LeaseError):  # a late Worker heartbeat or result is fenced
        jobs.heartbeat(job, UUID_OF(jobs, job, "lease_owner"), UUID_OF(jobs, job, "fence"))
    with pytest.raises(LeaseError):
        jobs.claim(job, uuid4(), test_oci=True)
    assert run_supervisor(ctx, tmp_path).returncode == 0  # nothing is retried or re-sent
    again = budget.usage(owner)
    assert (again["active"], again["spent"]) == (0, amount)
    result = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
    assert result["status"] == "CANCELLED" and not result.get("report")


def UUID_OF(jobs, job, column):
    from uuid import UUID

    from app.models.ai_worker_job import AIWorkerJob

    with jobs.factory() as session:
        return UUID(getattr(session.get(AIWorkerJob, str(job)), column))


def verify_orphan_unapproved(
    settings, tmp_path, client, scan, run, jobs, budget, owner, job, reservation, sandbox, worker
):
    """A Worker container whose launcher died before registration cannot call the Provider."""
    from types import SimpleNamespace

    from app.services.ai_worker_lease import LeaseError
    from tests.test_ai_oci_orphans import expire
    from tests.test_ai_oci_termination import run_supervisor

    sandbox.start(worker, job)  # started although nothing was registered or approved
    assert sandbox.wait(worker, job) != 0  # claim refuses: the OCI phase is not APPROVED
    assert jobs.get(owner, job)["status"] == "QUEUED"
    assert (
        budget.reservation(owner, reservation)["dispatch_state"] == "NOT_SENT"
    )  # no Provider call
    assert sandbox.exists(worker)
    expire(jobs, job)
    ctx = SimpleNamespace(url=settings.database_url)
    assert run_supervisor(ctx, tmp_path).returncode == 0  # discovery at Supervisor start
    assert not sandbox.exists(worker)
    assert jobs.get(owner, job)["status"] == "CANCELLED"
    after = budget.reservation(owner, reservation)
    assert after["status"] == "RELEASED" and after["input_used"] is None
    usage = budget.usage(owner)
    assert (usage["active"], usage["reserved"], usage["spent"]) == (0, 0, 0)  # released once
    with pytest.raises(LeaseError):
        jobs.claim(job, uuid4(), test_oci=True)
    assert run_supervisor(ctx, tmp_path).returncode == 0  # nothing re-run or re-released
    assert budget.usage(owner)["active"] == 0
    result = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
    assert result["status"] == "CANCELLED" and not result.get("report")


def verify_broker_flow(
    mode, *, settings, tmp_path, url, network, dbname, client, scan, run, jobs, budget, owner, job,
    reservation, sandbox,
):  # fmt: skip
    """Supervisor -> Broker -> OCI Worker -> DB, with Docker reachable only by the broker."""
    import secrets
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import update

    from app.models.ai_worker_job import AIWorkerJob
    from tests.test_ai_oci_broker import (
        BrokerProc,
        base_config,
        build_worker_image,
        run_broker_supervisor,
    )
    from tests.test_ai_oci_orphans import expire

    sup_a, sup_b = str(uuid4()), str(uuid4())
    keys = {sup_a: secrets.token_hex(32), sup_b: secrets.token_hex(32)}
    slow = mode in ("broker_restart", "broker_cancel", "broker_timeout")
    config = base_config(
        image_id=build_worker_image(), pg_url=url, net=network,
        snapshot_root=settings.snapshot_root, observe_seconds=3,
        worker_database_url=f"postgresql+psycopg://postgres@{dbname}/ai48",
        fake_delay_seconds=8 if slow else 0,
    )  # fmt: skip
    proc = BrokerProc(config, keys).start()

    def row():
        with jobs.factory() as session:
            r = session.get(AIWorkerJob, str(job))
            return SimpleNamespace(**{k: getattr(r, k) for k in (
                "status", "oci_phase", "oci_slot_released", "oci_exit_verified_at",
                "oci_deleted_at", "oci_nonce", "oci_start_hash", "fence", "oci_test_owner",
                "oci_cleanup_result")})  # fmt: skip

    def wait_for(condition, what, seconds=90):
        deadline = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < deadline, f"timed out waiting for {what}"
            time.sleep(0.1)

    def supervise(supervisor=sup_a, **kw):
        return run_broker_supervisor(proc, supervisor, url, tmp_path, **kw)

    def gone():
        return (
            sandbox._run(
                ["ps", "-a", "-q", "--no-trunc", "--filter", f"label=moduleguard.test-job={job}"]
            )
            == ""
        )

    def assert_completed():
        r = row()
        assert r.status == "COMPLETED" and r.oci_slot_released and r.oci_nonce
        assert r.oci_exit_verified_at and r.oci_deleted_at and gone()
        assert r.oci_start_hash is None and r.fence  # the start secret was consumed by the claim
        after = budget.reservation(owner, reservation)
        assert after["status"] == "SETTLED"
        usage = budget.usage(owner)
        assert (usage["active"], usage["reserved"]) == (0, 0) and usage["spent"] > 0
        result = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
        assert result["status"] == "COMPLETED" and result["total_tokens"] == 30
        assert result["report"]["analysis_mode"] == "FAKE_HTTP_TEST_ONLY"
        assert result["report"]["risks"][0]["evidence_status"] == "VERIFIED"

    def assert_ended(label, run_status, reservation_status, charged):
        r = row()
        assert (r.status, r.oci_phase) == ("CANCELLED", label) and r.oci_slot_released and gone()
        assert r.oci_exit_verified_at and r.oci_deleted_at
        assert budget.reservation(owner, reservation)["status"] == reservation_status
        usage = budget.usage(owner)
        assert (usage["active"], usage["reserved"]) == (0, 0)
        assert (usage["spent"] > 0) == charged
        result = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
        assert result["status"] == run_status and not result.get("report")

    try:
        if mode == "broker_orphan":
            client_a = proc.client(sup_a)  # the launcher: intent, create ... and then it dies
            nonce = jobs.begin_test_oci_intent(
                owner, job, UUID(sup_a), client_a.approved_image_id(), client_a.runtime_identity(),
                intent_seconds=3600,
            )  # fmt: skip
            made = client_a.create_worker(job, nonce)
            assert sandbox.exists(made["container_id"]) and row().oci_phase == "INTENT"
            expire(jobs, job)
            assert supervise(launch=False, idle=2).returncode == 0
            assert_ended("ORPHANED", "CANCELLED", "RELEASED", False)
            assert supervise(launch=False, idle=2).returncode == 0  # nothing re-released
            assert budget.usage(owner)["active"] == 0
            return
        if mode == "broker_forged_identity":
            client_a = proc.client(sup_a)
            image, runtime_id = client_a.approved_image_id(), client_a.runtime_identity()
            nonce = jobs.begin_test_oci_intent(
                owner, job, UUID(sup_a), image, runtime_id, intent_seconds=3600
            )  # fmt: skip
            made = client_a.create_worker(job, nonce)
            jobs.register_test_oci(
                owner, job, made["container_id"], UUID(sup_a), image, runtime_id=runtime_id,
                nonce=nonce, start_hash=made["start_hash"],
            )  # fmt: skip
            client_a.approve(job, made["container_id"])
            with jobs.factory.begin() as session:  # the registered identity no longer matches
                session.execute(
                    update(AIWorkerJob)
                    .where(AIWorkerJob.id == str(job))
                    .values(oci_start_hash="f" * 64)
                )
            client_a.start(made["container_id"], job)  # the Worker starts, but cannot claim
            assert int(sandbox._run(["wait", made["container_id"]])) != 0  # exits pre-Provider
            assert row().status == "QUEUED" and row().fence is None
            after = budget.reservation(owner, reservation)
            assert after["dispatch_state"] == "NOT_SENT" and after["input_used"] is None
            expire(jobs, job)  # approved but never claimed: the deadline reclaims it
            assert supervise(launch=False, idle=2).returncode == 0
            assert_ended("TIMED_OUT", "TIMED_OUT", "RELEASED", False)
            return
        jobs.designate_test_oci(owner, job)  # explicit: only designated jobs are launched
        if mode == "broker_full":
            assert supervise().returncode == 0
            assert_completed()
            assert supervise().returncode == 0  # idempotent: nothing launched or settled twice
            assert_completed()
        elif mode == "broker_supervisor_restart":
            assert supervise(extra=["--test-crash-before-cleanup"]).returncode != 0  # SIGKILL
            r = row()
            assert (r.status, r.oci_phase, r.oci_slot_released) == (
                "RUNNING",
                "RESULT_SAVED",
                False,
            )
            assert budget.usage(owner)["active"] == 1  # result saved, slot still held
            assert supervise(launch=False).returncode == 0  # a restarted Supervisor finishes it
            assert_completed()
        elif mode == "broker_two_supervisors":
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda s: supervise(s), (sup_a, sup_b)))
            assert all(x.returncode == 0 for x in results)
            assert row().oci_test_owner in (sup_a, sup_b)  # exactly one identity won the intent
            assert_completed()
        elif mode == "broker_restart":
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(supervise, idle=6)
                wait_for(lambda: row().status == "RUNNING", "Worker claim")
                proc.kill()  # the broker crashes while the Worker is mid-request
                wait_for(lambda: row().oci_phase == "RESULT_SAVED", "result saved")
                time.sleep(3)  # broker still down: the Supervisor must neither finalize nor give up
                r = row()
                assert (r.status, r.oci_slot_released) == ("RUNNING", False)
                assert budget.usage(owner)["active"] == 1 and r.oci_exit_verified_at is None
                proc.start()
                assert future.result(120).returncode == 0
            assert_completed()
        elif mode in ("broker_cancel", "broker_timeout"):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(supervise, idle=4)
                wait_for(
                    lambda: budget.reservation(owner, reservation)["dispatch_state"] == "MAYBE_SENT",
                    "request in flight",
                )  # fmt: skip
                if mode == "broker_cancel":
                    jobs.request_cancel(owner, job)
                else:
                    expire(jobs, job)
                assert future.result(120).returncode == 0
            amount = budget.reservation(owner, reservation)["reserved_amount"]
            assert_ended(
                "CANCELLED" if mode == "broker_cancel" else "TIMED_OUT",
                "CANCELLED" if mode == "broker_cancel" else "TIMED_OUT",
                "UNKNOWN_CLOSED", True,
            )  # fmt: skip
            assert budget.usage(owner)["spent"] == amount  # unknown remote work: charged in full
            with pytest.raises(Exception):
                jobs.claim(job, uuid4(), test_oci=True)
    finally:
        proc.stop()
        for leftover in sandbox._run(  # whatever happened above, no Worker of this job survives
            ["ps", "-a", "-q", "--no-trunc", "--filter", f"label=moduleguard.test-job={job}"]
        ).split():
            sandbox._run(["rm", "-f", leftover])


@pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI integration only")
@pytest.mark.parametrize(
    "missing",
    [
        False,
        True,
        "running",
        "stop_crash",
        "delete_crash",
        "auto_expired",
        "auto_restart",
        "auto_race",
        "auto_missing",
        "auto_cancel",
        "auto_cleanup_crash",
    ],
)
def test_oci_worker_fake_http_saves_result(stack, sessions, settings, tmp_path, missing):
    from uuid import UUID

    from app.ai.context import load_context
    from app.ai.storage import RunStore
    from app.services.ai_budget import AIBudgetService
    from app.services.ai_worker_lease import AILeaseStore
    from tests.conftest import publish, sign_in

    # The test-only bind mount must be traversable by the container's host UID.
    from tests.test_ai_oci_sqlite_sharing import require_coherent_sqlite_bind_mount

    # Host and container share one SQLite file by bind mount; skip where that is not coherent.
    require_coherent_sqlite_bind_mount(tmp_path)
    tmp_path.chmod(0o755)
    client = stack()
    owner = sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    scan = UUID(created["scan_id"])
    with sessions() as session:
        context = load_context(session, scan, owner, client.scans.snapshot_store)
    model = "gpt-5-mini-2025-08-07"
    budget = AIBudgetService(sessions)
    budget.create_account(owner, budget_limit=10000, request_limit=2, active_limit=1)
    with sessions.begin() as session:
        run = RunStore(session).create(
            owner_id=owner,
            scan_id=scan,
            module_id=context.module_id,
            version_id=context.version_id,
            source_digest=context.digest,
            key="a" * 64,
            provider="test-fake",
            model=model,
            prompt_version="1",
            harness_version="1",
            validation_version="1",
        )
    reservation = budget.reserve(
        owner_id=owner,
        run_id=run,
        request_key="oci-fake",
        model=model,
        input_limit=100,
        output_limit=30,
    )
    jobs = AILeaseStore(sessions)
    job = jobs.enqueue(owner, run, reservation)
    sandbox = OCIProbeIsolation(
        executable=Path("/usr/local/bin/docker"),
        image="module-guard-api:latest",
        app_environment="test",
    )
    container = sandbox.create_sqlite_worker_probe(
        job, tmp_path, observe_seconds=10 if missing == "running" else 3
    )
    try:
        # Starting without registration/approval must fail before the provider is called.
        sandbox.start(container, job)
        assert sandbox.wait(container, job) != 0
        assert jobs.get(owner, job)["status"] == "QUEUED"
        assert budget.reservation(owner, reservation)["dispatch_state"] == "NOT_SENT"
        register_and_approve(sandbox, jobs, owner, job, container)
        sandbox.start(container, job)
        assert_report_saved_while_container_running(sandbox, jobs, budget, owner, job, container)
        if missing not in (
            "running",
            "auto_expired",
            "auto_restart",
            "auto_cancel",
            "auto_cleanup_crash",
        ):
            # Docker Desktop shared filesystems do not provide reliable cross-VM
            # SQLite locks; race the supervisors only after the container exits.
            assert sandbox.wait(container, job) == 0
            assert not sandbox.inspect(container, job)["running"]
        assert jobs.get(owner, job)["status"] == "RUNNING"
        assert budget.reservation(owner, reservation)["status"] == "SETTLED"
        assert budget.usage(owner)["active"] == 1
        if missing in (
            "auto_expired",
            "auto_restart",
            "auto_race",
            "auto_missing",
            "auto_cancel",
            "auto_cleanup_crash",
        ):
            run_automatic_supervisor(
                settings, jobs, budget, owner, job, sandbox, container, missing
            )
        elif missing is True:
            reject_missing_container(jobs, sandbox, budget, owner, job, container)
        elif missing == "delete_crash":
            reject_crash_after_delete_without_evidence(jobs, sandbox, budget, owner, job, container)
        else:
            finalize_and_assert(
                jobs,
                sandbox,
                budget,
                owner,
                job,
                container,
                simulate_crash="before_delete" if missing == "stop_crash" else missing is False,
                allow_nonzero=missing == "running",
            )
        result = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
        assert result["status"] == (
            "UNKNOWN"
            if missing is True or missing in ("delete_crash", "auto_missing")
            else "COMPLETED"
        )
        assert result["report"]["analysis_mode"] == "FAKE_HTTP_TEST_ONLY"
        assert result["report"]["risks"][0]["evidence_status"] == "VERIFIED"
        assert result["total_tokens"] == 30
    finally:
        if sandbox.exists(container):
            sandbox.kill_and_remove(container, job)


@pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI integration only")
@pytest.mark.parametrize(
    "missing",
    [
        False,
        True,
        "running",
        "stop_crash",
        "delete_crash",
        "auto_expired",
        "auto_restart",
        "auto_race",
        "auto_missing",
        "auto_cancel",
        "auto_cleanup_crash",
        "inflight_cancel",
        "orphan_unapproved",
        "broker_full",
        "broker_supervisor_restart",
        "broker_two_supervisors",
        "broker_restart",
        "broker_cancel",
        "broker_timeout",
        "broker_orphan",
        "broker_forged_identity",
    ],
)
def test_oci_postgres_worker_fake_http_saves_result(tmp_path, report, monkeypatch, missing):
    from uuid import UUID

    from alembic.config import Config
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from alembic import command
    from app.ai.context import load_context
    from app.ai.storage import RunStore
    from app.core.config import Settings
    from app.main import create_app
    from app.services.ai_budget import AIBudgetService
    from app.services.ai_worker_lease import AILeaseStore
    from app.services.publish_service import PublishService
    from app.services.scan_service import ScanService
    from app.uploads.secrets import SecretInspector
    from tests.conftest import (
        MODULE,
        FakeCheckovSecrets,
        FixtureScanner,
        NeverCollect,
        RepoCollector,
        publish,
        sign_in,
    )

    tmp_path.chmod(0o755)
    sandbox = OCIProbeIsolation(
        executable=Path("/usr/local/bin/docker"),
        image="module-guard-api:latest",
        app_environment="test",
    )
    network = "mg-ai48-" + uuid4().hex
    dbname = network + "-db"
    sandbox._run(["network", "create", "--internal", network])
    db = None
    worker = None
    engine = None
    job = None
    try:
        db = sandbox._run(
            [
                "run",
                "-d",
                "--network",
                "bridge",
                "--name",
                dbname,
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e",
                "POSTGRES_DB=ai48",
                "-p",
                "127.0.0.1::5432",
                "postgres:16-alpine",
            ]
        )
        sandbox._run(["network", "connect", network, db])
        port = int(sandbox._run(["port", db, "5432/tcp"]).rsplit(":", 1)[1])
        url = f"postgresql+psycopg://postgres@127.0.0.1:{port}/ai48"
        engine = create_engine(url)
        deadline = time.monotonic() + 30
        while True:
            try:
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        monkeypatch.setenv("DATABASE_URL", url)
        root = Path(__file__).resolve().parents[1]
        config = Config(str(root / "alembic.ini"))
        config.set_main_option("script_location", str(root / "alembic"))
        command.upgrade(config, "head")
        settings = Settings(
            database_url=url,
            app_environment="development",
            workspace_root=tmp_path / "workspace",
            snapshot_root=tmp_path / "snapshots",
            upload_root=tmp_path / "uploads",
            _env_file=None,
        )
        sessions = sessionmaker(engine, expire_on_commit=False)
        publisher = PublishService(
            sessions,
            settings,
            collector=RepoCollector(MODULE),
            inspector=SecretInspector(settings, FakeCheckovSecrets(())),
        )
        scanner = ScanService(sessions, settings, NeverCollect(), FixtureScanner(report))
        with TestClient(
            create_app(settings, sessions, scanner, publish_service=publisher)
        ) as client:
            client.scans = scanner
            owner = sign_in(client, sessions)
            created, _ = publish(client, visibility="PRIVATE")
            scan = UUID(created["scan_id"])
            with sessions() as session:
                context = load_context(session, scan, owner, scanner.snapshot_store)
            model = "gpt-5-mini-2025-08-07"
            budget = AIBudgetService(sessions)
            budget.create_account(owner, budget_limit=10000, request_limit=2, active_limit=1)
            with sessions.begin() as session:
                run = RunStore(session).create(
                    owner_id=owner,
                    scan_id=scan,
                    module_id=context.module_id,
                    version_id=context.version_id,
                    source_digest=context.digest,
                    key="b" * 64,
                    provider="test-fake",
                    model=model,
                    prompt_version="1",
                    harness_version="1",
                    validation_version="1",
                )
            reservation = budget.reserve(
                owner_id=owner,
                run_id=run,
                request_key="oci-pg-fake",
                model=model,
                input_limit=100,
                output_limit=30,
            )
            jobs = AILeaseStore(sessions)
            job = jobs.enqueue(owner, run, reservation)
            if isinstance(missing, str) and missing.startswith("broker_"):
                verify_broker_flow(
                    missing, settings=settings, tmp_path=tmp_path, url=url, network=network,
                    dbname=dbname, client=client, scan=scan, run=run, jobs=jobs, budget=budget,
                    owner=owner, job=job, reservation=reservation, sandbox=sandbox,
                )  # fmt: skip
                return
            nonce = None
            if missing == "orphan_unapproved":
                # Launch contract: record the intent BEFORE docker create; the nonce labels it.
                nonce = jobs.begin_test_oci_intent(
                    owner, job, UUID(sandbox.owner), sandbox.local_image_id(),
                    sandbox.runtime_identity(), intent_seconds=3600,
                )  # fmt: skip
            worker = sandbox.create_postgres_worker_probe(
                job,
                tmp_path,
                network,
                dbname,
                observe_seconds=10 if missing == "running" else 3,
                fake_delay_seconds=8 if missing == "inflight_cancel" else 0,
                nonce=nonce,
            )
            if missing == "orphan_unapproved":
                verify_orphan_unapproved(
                    settings, tmp_path, client, scan, run, jobs, budget, owner, job, reservation,
                    sandbox, worker,
                )  # fmt: skip
                return
            sandbox.start(worker, job)
            assert sandbox.wait(worker, job) != 0
            assert jobs.get(owner, job)["status"] == "QUEUED"
            assert budget.reservation(owner, reservation)["dispatch_state"] == "NOT_SENT"
            register_and_approve(sandbox, jobs, owner, job, worker)
            sandbox.start(worker, job)
            if missing == "inflight_cancel":
                verify_inflight_cancel(
                    settings, tmp_path, client, scan, run, jobs, budget, owner, job, reservation,
                    sandbox, worker,
                )  # fmt: skip
                return
            assert_report_saved_while_container_running(sandbox, jobs, budget, owner, job, worker)
            if missing not in (
                "running",
                "auto_expired",
                "auto_restart",
                "auto_race",
                "auto_cancel",
                "auto_cleanup_crash",
            ):
                assert sandbox.wait(worker, job) == 0
                assert not sandbox.inspect(worker, job)["running"]
            assert jobs.get(owner, job)["status"] == "RUNNING"
            assert budget.reservation(owner, reservation)["status"] == "SETTLED"
            assert budget.usage(owner)["active"] == 1
            if missing in (
                "auto_expired",
                "auto_restart",
                "auto_race",
                "auto_missing",
                "auto_cancel",
                "auto_cleanup_crash",
            ):
                run_automatic_supervisor(
                    settings, jobs, budget, owner, job, sandbox, worker, missing
                )
            elif missing is True:
                reject_missing_container(jobs, sandbox, budget, owner, job, worker)
            elif missing == "delete_crash":
                reject_crash_after_delete_without_evidence(
                    jobs, sandbox, budget, owner, job, worker
                )
            else:
                finalize_and_assert(
                    jobs,
                    sandbox,
                    budget,
                    owner,
                    job,
                    worker,
                    simulate_crash="before_delete" if missing == "stop_crash" else False,
                    allow_nonzero=missing == "running",
                )
            result = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
            assert result["status"] == (
                "UNKNOWN"
                if missing is True or missing in ("delete_crash", "auto_missing")
                else "COMPLETED"
            )
            assert result["report"]["analysis_mode"] == "FAKE_HTTP_TEST_ONLY"
            assert result["report"]["risks"][0]["evidence_status"] == "VERIFIED"
            assert result["total_tokens"] == 30
    finally:
        if worker is not None and sandbox.exists(worker):
            sandbox.kill_and_remove(worker, job)
        if engine is not None:
            engine.dispose()
        if db is not None:
            sandbox._run(["rm", "-f", db])
        sandbox._run(["network", "rm", network])
