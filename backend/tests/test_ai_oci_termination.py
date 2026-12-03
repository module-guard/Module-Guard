"""OCI cancel/timeout termination. No Terraform, no model API; Docker only when explicitly enabled.

DB-state tests use a fake runtime and run on SQLite (or PostgreSQL when
AI_LEASE_TEST_DATABASE_URL is set). Real-container tests need AI_OCI_INTEGRATION=1
and always use a private PostgreSQL container, never a shared SQLite file.
"""

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.ai.storage import runs
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_test_isolation import IsolationError, OCIProbeIsolation
from app.services.ai_oci_test_terminator import OCIProbeTerminator, TerminationError
from app.services.ai_worker_lease import LeaseError, lease_condition
from app.utils.subprocess import ProcessRunner

pytest_plugins = ["tests.test_ai_worker_lease"]
DOCKER = Path("/usr/local/bin/docker")
IMAGE_ID = "sha256:" + "b" * 64
RUNTIME_ID = "c" * 64
oci = pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI only")


class FakeRuntime:
    """Mirrors the OCIProbeIsolation calls the terminator makes."""

    def __init__(self, supervisor, container, *, fail=None):
        self.owner = str(supervisor)
        self.container, self.fail = container, fail
        self.running, self.deleted, self.calls = True, False, []

    def runtime_identity(self):
        return RUNTIME_ID

    def inspect(self, container, job):
        if container != self.container or self.deleted or self.fail == "identity":
            raise IsolationError("owner")
        return {
            "running": self.running,
            "image_id": IMAGE_ID,
            "status": "running" if self.running else "exited",
            "exit_code": 137,
        }

    def _run(self, args):
        self.calls.append(args[0])
        if args[0] in ("stop", "kill") and self.fail != "stuck":
            self.running = False
        if args[0] == "rm":
            if self.fail == "rm":
                raise IsolationError("rm")
            self.deleted = self.fail != "ghost"
        return ""

    def exists(self, container, job=None):
        return not self.deleted

    def stop(self, container, job, grace=2):
        self._run(["stop", "--time", str(grace), container])

    def kill(self, container, job):
        self._run(["kill", "--signal", "KILL", container])

    def remove(self, container, job):
        self._run(["rm", container])


@pytest.fixture(params=["sqlite", "postgres"])
def db_mode(request, monkeypatch):
    if request.param == "postgres":  # private PostgreSQL container; skipped unless OCI is enabled
        monkeypatch.setenv("AI_LEASE_TEST_DATABASE_URL", request.getfixturevalue("pg_url"))
    return request.param


@pytest.fixture
def running(db_mode, prepared):
    store, owner, job, reservation, budget, _ = prepared
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    supervisor, worker, container = uuid4(), uuid4(), uuid4().hex + uuid4().hex
    store.register_test_oci(owner, job, container, supervisor, IMAGE_ID, runtime_id=RUNTIME_ID)
    store.approve_test_oci(owner, job, container, supervisor, timeout_seconds=600)
    fence = store.claim(job, worker, test_oci=True)

    class Ctx:
        pass

    c = Ctx()
    c.store, c.owner, c.job, c.reservation, c.budget = store, owner, job, reservation, budget
    c.worker, c.fence, c.supervisor, c.container, c.run_id = (
        worker,
        fence,
        supervisor,
        container,
        run_id,
    )
    c.fenced = lambda s: lease_condition(s, job, worker, fence, owner, reservation)  # noqa: E731
    return c


def row(c):
    with c.store.factory() as session:
        job = session.get(AIWorkerJob, str(c.job))
        run = session.execute(
            select(runs.c.status, runs.c.error_code).where(runs.c.id == str(c.run_id))
        ).one()
        return job, run


def assert_terminated(c, label, *, reservation, spent, reserved=0):
    job, run = row(c)
    assert (job.status, job.oci_phase, job.oci_cleanup_result) == ("CANCELLED", label, label)
    assert job.oci_slot_released and job.oci_exit_verified_at and job.oci_deleted_at
    assert job.oci_cleanup_token is None and run.status == label
    assert c.budget.reservation(c.owner, c.reservation)["status"] == reservation
    usage = c.budget.usage(c.owner)
    assert (usage["active"], usage["spent"], usage["reserved"]) == (0, spent, reserved)


def test_cancel_before_send_refunds_and_is_idempotent(running):
    c = running
    runtime = FakeRuntime(c.supervisor, c.container)
    c.store.request_cancel(c.owner, c.job)
    terminator = OCIProbeTerminator(c.store.factory, runtime)
    assert terminator.terminate(c.owner, c.job, "CANCELLED") == "TERMINATED"
    assert_terminated(c, "CANCELLED", reservation="RELEASED", spent=0)
    assert terminator.terminate(c.owner, c.job, "CANCELLED") == "BUSY"
    assert_terminated(c, "CANCELLED", reservation="RELEASED", spent=0)
    assert runtime.calls.count("rm") == 1
    with pytest.raises(LeaseError):  # late Worker writes are fenced
        c.store.heartbeat(c.job, c.worker, c.fence)
    with pytest.raises(LeaseError):
        c.store.finish_result(c.job, c.worker, c.fence, {"total_tokens": 15}, 1)


def test_cancel_after_send_charges_in_full_and_frees_only_slot(running):
    c = running
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.store.request_cancel(c.owner, c.job)
    OCIProbeTerminator(c.store.factory, FakeRuntime(c.supervisor, c.container)).terminate(
        c.owner, c.job, "CANCELLED"
    )
    amount = c.budget.reservation(c.owner, c.reservation)["reserved_amount"]
    assert_terminated(c, "CANCELLED", reservation="UNKNOWN_CLOSED", spent=amount)


def test_timeout_requires_expired_deadline_and_is_not_cancel(running):
    c = running
    terminator = OCIProbeTerminator(c.store.factory, FakeRuntime(c.supervisor, c.container))
    assert terminator.terminate(c.owner, c.job, "TIMED_OUT") == "BUSY"  # deadline not reached
    assert terminator.terminate(c.owner, c.job, "CANCELLED") == "BUSY"  # nobody cancelled
    assert row(c)[0].status == "RUNNING" and c.budget.usage(c.owner)["active"] == 1
    with c.store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_deadline=0)
        )
    assert terminator.terminate(c.owner, c.job, "TIMED_OUT") == "TERMINATED"
    assert_terminated(c, "TIMED_OUT", reservation="RELEASED", spent=0)
    assert row(c)[1].error_code == "JOB_TIMEOUT"


def test_cancel_after_result_saved_does_not_override_completion(running):
    """Result-first: the committed result is the completion point; cancel cannot undo it."""
    from app.services.ai_oci_test_finalizer import OCIProbeFinalizer

    c = running
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.budget.record_usage(
        owner_id=c.owner, reservation_id=c.reservation, input_used=10, output_used=5, fence=c.fenced
    )
    c.store.finish_result(c.job, c.worker, c.fence, {"total_tokens": 15}, 1)
    spent = c.budget.usage(c.owner)["spent"]
    c.store.request_cancel(c.owner, c.job)
    runtime = FakeRuntime(c.supervisor, c.container)
    assert (
        OCIProbeTerminator(c.store.factory, runtime).terminate(c.owner, c.job, "CANCELLED")
        == "BUSY"
    )
    assert row(c)[0].status == "RUNNING" and "stop" not in runtime.calls
    assert (
        OCIProbeFinalizer(c.store.factory, runtime).finalize(c.owner, c.job, c.worker, c.fence)
        == "COMPLETED"
    )
    job, run = row(c)
    assert (job.status, run.status) == ("COMPLETED", "COMPLETED") and job.oci_slot_released
    usage = c.budget.usage(c.owner)
    assert (usage["active"], usage["spent"]) == (0, spent)  # settled once, slot freed once


def test_cancel_first_fences_late_worker_heartbeat_and_result(running):
    """Cancel-first, with the Worker holding a stale read taken before the cancel committed."""
    c = running
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.budget.record_usage(
        owner_id=c.owner, reservation_id=c.reservation, input_used=10, output_used=5, fence=c.fenced
    )
    read_done, cancel_done, seen = threading.Event(), threading.Event(), {}

    def worker():
        seen["before"] = c.store.get(c.owner, c.job)["cancel_requested"]
        read_done.set()
        assert cancel_done.wait(30)
        for name, call in (
            ("heartbeat", lambda: c.store.heartbeat(c.job, c.worker, c.fence)),
            (
                "result",
                lambda: c.store.finish_result(c.job, c.worker, c.fence, {"total_tokens": 15}, 1),
            ),
        ):
            try:
                call()
                seen[name] = "ACCEPTED"
            except LeaseError:
                seen[name] = "REJECTED"

    thread = threading.Thread(target=worker)
    thread.start()
    assert read_done.wait(30)
    c.store.request_cancel(c.owner, c.job)  # commits strictly between the Worker's read and writes
    cancel_done.set()
    thread.join(30)
    assert seen == {"before": False, "heartbeat": "REJECTED", "result": "REJECTED"}
    job, run = row(c)
    assert job.cancel_requested and job.oci_phase != "RESULT_SAVED" and run.status == "RUNNING"
    OCIProbeTerminator(c.store.factory, FakeRuntime(c.supervisor, c.container)).terminate(
        c.owner, c.job, "CANCELLED"
    )
    amount = c.budget.reservation(c.owner, c.reservation)["reserved_amount"]
    assert_terminated(c, "CANCELLED", reservation="UNKNOWN_CLOSED", spent=amount)
    assert row(c)[0].lease_until == 0 and c.budget.usage(c.owner)["active"] == 0


def test_cancel_and_result_race_has_exactly_one_outcome(running):
    """Whichever commits first wins; the other side is refused and the ledger stays consistent."""
    from app.services.ai_oci_test_finalizer import OCIProbeFinalizer

    c = running
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.budget.record_usage(
        owner_id=c.owner, reservation_id=c.reservation, input_used=10, output_used=5, fence=c.fenced
    )
    c.store.request_cancel(c.owner, c.job)  # intent recorded; fenced predicates now decide

    def finish():
        try:
            c.store.finish_result(c.job, c.worker, c.fence, {"total_tokens": 15}, 1)
            return "SAVED"
        except LeaseError:
            return "REJECTED"

    # With cancel_requested already committed the Worker can never win:
    assert finish() == "REJECTED"
    assert row(c)[0].oci_phase != "RESULT_SAVED"
    OCIProbeTerminator(c.store.factory, FakeRuntime(c.supervisor, c.container)).terminate(
        c.owner, c.job, "CANCELLED"
    )
    assert finish() == "REJECTED"  # and still cannot after termination
    amount = c.budget.reservation(c.owner, c.reservation)["reserved_amount"]
    assert_terminated(c, "CANCELLED", reservation="UNKNOWN_CLOSED", spent=amount)
    from app.services.ai_oci_test_finalizer import FinalizerError

    with pytest.raises(FinalizerError):  # a Finalizer cannot resurrect a cancelled job
        OCIProbeFinalizer(c.store.factory, FakeRuntime(c.supervisor, c.container)).finalize(
            c.owner, c.job, c.worker, c.fence
        )
    assert row(c)[0].status == "CANCELLED" and c.budget.usage(c.owner)["active"] == 0


def test_concurrent_cancel_and_result_commit_one_consistent_outcome(running):
    """Unordered start (barrier): both orders are legal, mixed outcomes are not."""
    from app.services.ai_oci_test_finalizer import OCIProbeFinalizer

    c = running
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.budget.record_usage(
        owner_id=c.owner, reservation_id=c.reservation, input_used=10, output_used=5, fence=c.fenced
    )
    barrier = threading.Barrier(2)

    def finish():
        barrier.wait(30)
        try:
            c.store.finish_result(c.job, c.worker, c.fence, {"total_tokens": 15}, 1)
            return "SAVED"
        except LeaseError:
            return "REJECTED"

    def cancel():
        barrier.wait(30)
        c.store.request_cancel(c.owner, c.job)
        return OCIProbeTerminator(
            c.store.factory, FakeRuntime(c.supervisor, c.container)
        ).terminate(c.owner, c.job, "CANCELLED")

    with ThreadPoolExecutor(max_workers=2) as pool:
        saved, terminated = (f.result(60) for f in (pool.submit(finish), pool.submit(cancel)))
    if saved == "SAVED":  # completion committed first: cancel must not claim it
        assert terminated == "BUSY" and row(c)[0].oci_phase == "RESULT_SAVED"
        assert (
            OCIProbeFinalizer(c.store.factory, FakeRuntime(c.supervisor, c.container)).finalize(
                c.owner, c.job, c.worker, c.fence
            )
            == "COMPLETED"
        )
        assert c.budget.reservation(c.owner, c.reservation)["status"] == "SETTLED"
        assert row(c)[0].status == "COMPLETED"
    else:  # cancel committed first: the result was fenced out
        assert terminated == "TERMINATED"
        amount = c.budget.reservation(c.owner, c.reservation)["reserved_amount"]
        assert_terminated(c, "CANCELLED", reservation="UNKNOWN_CLOSED", spent=amount)
    assert c.budget.usage(c.owner)["active"] == 0 and c.budget.usage(c.owner)["reserved"] == 0


@pytest.mark.parametrize("fail", ["stuck", "rm", "ghost", "identity"])
def test_unconfirmed_termination_is_unknown_and_keeps_slot(running, fail):
    c = running
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.store.request_cancel(c.owner, c.job)
    runtime = FakeRuntime(c.supervisor, c.container, fail=fail)
    terminator = OCIProbeTerminator(c.store.factory, runtime)
    with pytest.raises(TerminationError):
        terminator.terminate(c.owner, c.job, "CANCELLED")
    job, run = row(c)
    assert job.status == "UNKNOWN" and not job.oci_slot_released and run.status == "UNKNOWN"
    assert c.budget.usage(c.owner)["active"] == 1  # slot kept, nothing refunded
    assert c.budget.reservation(c.owner, c.reservation)["status"] == "UNKNOWN"
    assert terminator.terminate(c.owner, c.job, "CANCELLED") == "BUSY"  # never re-driven
    if fail == "identity":
        assert "stop" not in runtime.calls and "kill" not in runtime.calls


def test_crash_then_stale_token_is_fenced_and_new_claim_resumes(running):
    c = running
    c.store.request_cancel(c.owner, c.job)
    runtime = FakeRuntime(c.supervisor, c.container)
    terminator = OCIProbeTerminator(c.store.factory, runtime)
    first, second = uuid4(), uuid4()
    assert terminator._claim(c.owner, c.job, "CANCELLED", first)
    assert not terminator._claim(c.owner, c.job, "CANCELLED", second)  # token still live
    with c.store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_cleanup_until=0)
        )
    assert terminator._claim(c.owner, c.job, "CANCELLED", second)
    with pytest.raises(TerminationError):
        terminator._write(c.job, first, oci_exit_code=1)
    with pytest.raises(TerminationError):
        terminator._complete(c.owner, c.job, first, "CANCELLED")
    assert c.budget.usage(c.owner)["active"] == 1


def test_wrong_owner_cannot_claim(running):
    c = running
    c.store.request_cancel(c.owner, c.job)
    other = OCIProbeTerminator(c.store.factory, FakeRuntime(uuid4(), c.container))
    assert other.terminate(c.owner, c.job, "CANCELLED") == "BUSY"
    assert (
        OCIProbeTerminator(c.store.factory, FakeRuntime(c.supervisor, c.container)).terminate(
            uuid4(), c.job, "CANCELLED"
        )
        == "BUSY"
    )
    assert row(c)[0].status == "RUNNING"


def test_two_terminators_have_one_winner(running):
    c = running
    c.store.request_cancel(c.owner, c.job)
    runtimes = [FakeRuntime(c.supervisor, c.container) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        out = list(
            pool.map(
                lambda r: OCIProbeTerminator(c.store.factory, r).terminate(
                    c.owner, c.job, "CANCELLED"
                ),
                runtimes,
            )
        )
    assert sorted(out) == ["BUSY", "TERMINATED"]
    assert_terminated(c, "CANCELLED", reservation="RELEASED", spent=0)


# ----------------------------- real containers + private PostgreSQL -----------------------------


@pytest.fixture(scope="module")
def pg_url():
    if os.getenv("AI_OCI_INTEGRATION") != "1":
        pytest.skip("explicit OCI only")
    from sqlalchemy import create_engine, text

    sandbox = OCIProbeIsolation(
        executable=DOCKER, image="module-guard-api:latest", app_environment="test"
    )
    name = "mg-ai48-" + uuid4().hex + "-db"
    cid = sandbox._run(
        ["run", "-d", "--name", name, "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
         "-e", "POSTGRES_DB=ai48", "-p", "127.0.0.1::5432", "postgres:16-alpine"]
    )  # fmt: skip
    try:
        port = int(sandbox._run(["port", cid, "5432/tcp"]).splitlines()[0].rsplit(":", 1)[1])
        url = f"postgresql+psycopg://postgres@127.0.0.1:{port}/ai48"
        engine, deadline = create_engine(url), time.monotonic() + 40
        while True:
            try:
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        engine.dispose()
        yield url
    finally:
        sandbox._run(["rm", "-f", "-v", cid])


@pytest.fixture
def pg(pg_url, monkeypatch):
    monkeypatch.setenv("AI_LEASE_TEST_DATABASE_URL", pg_url)
    return pg_url


@pytest.fixture
def sandbox():
    return OCIProbeIsolation(
        executable=DOCKER, image="module-guard-api:latest", app_environment="test"
    )


@pytest.fixture
def live(pg, prepared, sandbox):
    """A registered, claimed job backed by a real running container with escaped descendants."""
    store, owner, job, reservation, budget, url = prepared
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    container = sandbox.create_tree_probe(job)
    created = [container]
    worker, supervisor = uuid4(), UUID(sandbox.owner)
    try:
        image = sandbox.inspect(container, job)["image_id"]
        store.register_test_oci(
            owner, job, container, supervisor, image, runtime_id=sandbox.runtime_identity()
        )
        store.approve_test_oci(owner, job, container, supervisor, timeout_seconds=600)
        sandbox.start(container, job)
        fence = store.claim(job, worker, test_oci=True)
        deadline = time.monotonic() + 10
        while True:
            tree = sandbox._run(["top", container, "-eo", "pid,ppid,sid"]).splitlines()
            if len(tree) >= 4 and len({line.split()[2] for line in tree[1:]}) >= 2:
                break
            assert time.monotonic() < deadline
            time.sleep(0.1)

        class Ctx:
            pass

        c = Ctx()
        c.store, c.owner, c.job, c.reservation, c.budget, c.run_id = (
            store, owner, job, reservation, budget, run_id
        )  # fmt: skip
        c.worker, c.fence, c.supervisor, c.container, c.url = (
            worker,
            fence,
            supervisor,
            container,
            url,
        )
        c.sandbox = sandbox
        c.fenced = lambda s: lease_condition(s, job, worker, fence, owner, reservation)  # noqa: E731
        yield c
    finally:
        for item in created:
            if sandbox.exists(item):
                sandbox._run(["rm", "-f", item])


def run_supervisor(c, tmp_path, *, idle=1, timeout=60):
    root = Path(__file__).resolve().parents[1]
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": os.environ.get("HOME", ""),
        "PYTHONPATH": str(root),
        "APP_ENVIRONMENT": "test",
        "DATABASE_URL": c.url,
        "SNAPSHOT_ROOT": str(tmp_path / "snapshots"),
    }
    if os.getenv("DOCKER_HOST"):
        env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
    args = [sys.executable, "-m", "app.services.ai_oci_test_supervisor", "--test-oci",
            "--docker", str(DOCKER), "--idle-exit-seconds", str(idle)]  # fmt: skip
    return ProcessRunner().run(args, cwd=root, timeout=timeout, env=env, output_limit=10000)


def gone(c):
    return not c.sandbox.exists(c.container)


@oci
@pytest.mark.parametrize("sent", [False, True])
def test_real_cancel_kills_whole_container_and_settles(live, sent):
    c = live
    if sent:
        c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.store.request_cancel(c.owner, c.job)
    runtime = OCIProbeIsolation(
        executable=DOCKER, image="module-guard-api:latest", app_environment="test",
        test_owner=c.supervisor,
    )  # fmt: skip
    assert (
        OCIProbeTerminator(c.store.factory, runtime).terminate(c.owner, c.job, "CANCELLED")
        == "TERMINATED"
    )
    assert gone(c)  # leader, child and session-escaped grandchild all died with the container
    amount = c.budget.reservation(c.owner, c.reservation)["reserved_amount"]
    job, run = row(c)
    assert job.status == "CANCELLED" and job.oci_exit_code is not None and run.status == "CANCELLED"
    assert c.budget.reservation(c.owner, c.reservation)["status"] == (
        "UNKNOWN_CLOSED" if sent else "RELEASED"
    )
    assert c.budget.usage(c.owner)["spent"] == (amount if sent else 0)
    assert c.budget.usage(c.owner)["active"] == 0
    with pytest.raises(LeaseError):
        c.store.finish_result(c.job, c.worker, c.fence, {"total_tokens": 15}, 1)
    assert (
        OCIProbeTerminator(c.store.factory, runtime).terminate(c.owner, c.job, "CANCELLED")
        == "BUSY"
    )
    assert c.budget.usage(c.owner)["active"] == 0


@oci
def test_supervisor_cancel_after_restart_resumes_from_crashed_cleanup(live, tmp_path):
    c = live
    c.store.request_cancel(c.owner, c.job)
    runtime = OCIProbeIsolation(
        executable=DOCKER, image="module-guard-api:latest", app_environment="test",
        test_owner=c.supervisor,
    )  # fmt: skip
    terminator = OCIProbeTerminator(c.store.factory, runtime)
    original = terminator._write

    def die_after_exit_evidence(*args, **values):
        original(*args, **values)
        if "oci_exit_verified_at" in values:
            raise RuntimeError("supervisor killed")  # not caught: token stays held

    terminator._write = die_after_exit_evidence
    with pytest.raises(RuntimeError):
        terminator.terminate(c.owner, c.job, "CANCELLED")
    assert row(c)[0].status == "RUNNING" and c.budget.usage(c.owner)["active"] == 1
    assert c.sandbox.exists(c.container)  # stopped but not deleted, slot still held
    with c.store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_cleanup_until=0)
        )
    assert run_supervisor(c, tmp_path).returncode == 0  # restarted Supervisor resumes
    assert gone(c)
    assert_terminated(c, "CANCELLED", reservation="RELEASED", spent=0)


@oci
@pytest.mark.parametrize("when", ["already_expired", "while_supervisor_runs"])
def test_supervisor_enforces_db_deadline(live, tmp_path, when):
    c = live
    expire = update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_deadline=0)
    if when == "already_expired":
        with c.store.factory.begin() as session:
            session.execute(expire)
        assert run_supervisor(c, tmp_path).returncode == 0
    else:
        out = {}
        thread = threading.Thread(
            target=lambda: out.setdefault("r", run_supervisor(c, tmp_path, idle=3)), daemon=True
        )
        thread.start()
        time.sleep(2)  # supervisor is alive and polling; the deadline passes afterwards
        assert c.sandbox.exists(c.container) and row(c)[0].status == "RUNNING"
        with c.store.factory.begin() as session:
            session.execute(expire)
        thread.join(60)
        assert out["r"].returncode == 0
    assert gone(c)
    assert_terminated(c, "TIMED_OUT", reservation="RELEASED", spent=0)
    assert run_supervisor(c, tmp_path).returncode == 0  # nothing is re-run
    assert row(c)[0].status == "CANCELLED"


@oci
def test_two_real_supervisors_race_on_one_container(live, tmp_path):
    c = live
    c.store.request_cancel(c.owner, c.job)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run_supervisor(c, tmp_path), range(2)))
    assert all(r.returncode == 0 for r in results)
    assert gone(c)
    assert_terminated(c, "CANCELLED", reservation="RELEASED", spent=0)


@oci
def test_unverified_container_is_never_signalled(live, tmp_path):
    """A job pointing at a container whose job label differs must end UNKNOWN, unstopped."""
    c = live
    other = c.sandbox.create_tree_probe(uuid4())  # carries someone else's job label
    try:
        c.sandbox._run(["start", other])
        with c.store.factory.begin() as session:
            session.execute(
                update(AIWorkerJob)
                .where(AIWorkerJob.id == str(c.job))
                .values(oci_container_id=other)
            )
        c.store.request_cancel(c.owner, c.job)
        assert run_supervisor(c, tmp_path).returncode == 0
        assert row(c)[0].status == "UNKNOWN" and c.budget.usage(c.owner)["active"] == 1
        assert c.sandbox._run(["inspect", "--format", "{{.State.Running}}", other]) == "true"
        assert c.sandbox.exists(c.container)  # the real container is untouched as well
    finally:
        c.sandbox._run(["rm", "-f", other])
