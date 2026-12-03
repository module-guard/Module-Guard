"""Actual OS child executes fake analysis against a real database."""

import os
import sys
from pathlib import Path
from uuid import UUID

import pytest

from app.ai.context import load_context
from app.ai.storage import RunStore
from app.services.ai_budget import AIBudgetService
from app.services.ai_worker_lease import AILeaseStore
from app.utils.subprocess import ProcessRunner
from tests.conftest import publish, sign_in


def test_child_runs_harness_persists_result_and_settles(stack, sessions, settings):
    client = stack()
    exercise_process_flow(client, sessions, settings)


def test_two_supervisor_processes_run_one_job(stack, sessions, settings):
    client = stack()
    exercise_process_flow(client, sessions, settings, supervisor_count=2)


def test_supervisor_restart_does_not_repeat_live_worker(stack, sessions, settings):
    exercise_process_flow(stack(), sessions, settings, supervisor_count=-1)


@pytest.mark.skipif(sys.platform != "linux", reason="pidfd identity is Linux-only")
@pytest.mark.parametrize("fake_http", [False, True])
def test_supervisor_restart_tracks_and_cancels_orphan(stack, sessions, settings, fake_http):
    exercise_process_flow(stack(), sessions, settings, supervisor_count=-2, fake_http=fake_http)


def test_supervisor_runs_openai_provider_with_fake_http(stack, sessions, settings):
    exercise_process_flow(stack(), sessions, settings, supervisor_count=1, fake_http=True)


def exercise_process_flow(client, sessions, settings, supervisor_count=0, fake_http=False):
    from uuid import uuid4

    identity = uuid4().hex[:12]
    owner = sign_in(client, sessions, login=f"ai{identity}", github_id=int(identity, 16))
    created, _ = publish(client, visibility="PRIVATE")
    scan = UUID(created["scan_id"])
    with sessions() as session:
        ctx = load_context(session, scan, owner, client.scans.snapshot_store)
        module_id, version_id, digest = ctx.module_id, ctx.version_id, ctx.digest
    model = "gpt-5-mini-2025-08-07"
    budget = AIBudgetService(sessions)
    budget.create_account(owner, budget_limit=10000, request_limit=3, active_limit=1)
    with sessions.begin() as session:
        run = RunStore(session).create(
            owner_id=owner,
            scan_id=scan,
            module_id=module_id,
            version_id=version_id,
            source_digest=digest,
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
        request_key="fake-worker",
        model=model,
        input_limit=100,
        output_limit=30,
    )
    jobs = AILeaseStore(sessions)
    job = jobs.enqueue(owner, run, reservation)
    root = Path(__file__).resolve().parents[2]
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(root),
        "LANG": "C.UTF-8",
        "APP_ENVIRONMENT": "test",
        "DATABASE_URL": settings.database_url,
        "SNAPSHOT_ROOT": str(settings.snapshot_root),
    }
    if supervisor_count in (-1, -2):
        import tempfile
        import time

        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "worker.pid"
            crashed = ProcessRunner().run(
                [
                    sys.executable,
                    "-m",
                    "app.services.ai_persistent_supervisor",
                    "--test-fake",
                    *(["--test-openai-http"] if fake_http else []),
                    "--test-fake-delay",
                    "8",
                    "--test-worker-pid-file",
                    str(pid_file),
                    "--test-crash-after",
                    "2",
                    "--idle-exit-seconds",
                    "30",
                ],
                cwd=root,
                timeout=15,
                env=env,
                output_limit=10000,
            )
            assert crashed.returncode != 0 and pid_file.exists()
            worker_pid = int(pid_file.read_text())
            os.kill(worker_pid, 0)  # Read-only existence check; never signal by stale PID.
            assert jobs.get(owner, job)["status"] == "RUNNING"
            # Starting the child can take longer than the supervisor crash delay under CI load.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if budget.reservation(owner, reservation)["dispatch_state"] == "MAYBE_SENT":
                    break
                time.sleep(0.05)
            assert budget.reservation(owner, reservation)["dispatch_state"] == "MAYBE_SENT"
            if supervisor_count == -2:
                import select
                from concurrent.futures import ThreadPoolExecutor

                from app.models.ai_worker_job import AIWorkerJob
                from app.services.ai_process_identity import (
                    ProcessIdentity,
                    current_identity,
                    open_verified,
                )

                with sessions() as session:
                    stored = session.get(AIWorkerJob, str(job))
                    assert stored.process_pid == worker_pid
                    assert stored.process_host == current_identity().host
                    assert stored.process_start and stored.supervisor_id and stored.fence
                    identity = ProcessIdentity(
                        stored.process_host,
                        stored.process_boot,
                        stored.process_pid,
                        stored.process_start,
                    )
                observed_fd = open_verified(identity)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(
                        ProcessRunner().run,
                        [
                            sys.executable,
                            "-m",
                            "app.services.ai_persistent_supervisor",
                            "--test-fake",
                            "--idle-exit-seconds",
                            "3",
                        ],
                        cwd=root,
                        timeout=15,
                        env=env,
                        output_limit=10000,
                    )
                    time.sleep(1)
                    jobs.request_cancel(owner, job)
                    restarted = future.result(timeout=10)
                assert restarted.returncode == 0
                assert select.select([observed_fd], [], [], 1)[0] == [observed_fd]
                os.close(observed_fd)
                assert jobs.get(owner, job)["status"] == "UNKNOWN"
                assert budget.reservation(owner, reservation)["status"] == "UNKNOWN"
                assert budget.usage(owner)["active"] == 1
                assert (
                    client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()["status"] == "UNKNOWN"
                )
                return
            restarted = ProcessRunner().run(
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
                env=env,
                output_limit=10000,
            )
            assert restarted.returncode == 0
            assert jobs.get(owner, job)["status"] == "RUNNING"
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and jobs.get(owner, job)["status"] == "RUNNING":
                time.sleep(0.05)
    elif supervisor_count:
        from concurrent.futures import ThreadPoolExecutor

        def launch(_):
            return ProcessRunner().run(
                [
                    sys.executable,
                    "-m",
                    "app.services.ai_persistent_supervisor",
                    "--test-fake",
                    *(["--test-openai-http"] if fake_http else []),
                    "--max-workers",
                    "1",
                    "--idle-exit-seconds",
                    "1",
                ],
                cwd=root,
                timeout=30,
                env=env,
                output_limit=10000,
            )

        with ThreadPoolExecutor(max_workers=supervisor_count) as pool:
            results = list(pool.map(launch, range(supervisor_count)))
        assert all(result.returncode == 0 for result in results)
    else:
        result = ProcessRunner().run(
            [sys.executable, "-m", "app.services.ai_worker", "--test-fake", "--job-id", str(job)],
            cwd=root,
            timeout=30,
            env=env,
            output_limit=10000,
        )
        assert result.returncode == 0, result.stdout
    assert jobs.get(owner, job)["status"] == "COMPLETED"
    assert budget.reservation(owner, reservation)["status"] == "SETTLED"
    data = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
    assert data["status"] == "COMPLETED"
    assert data["report"]["analysis_mode"] == (
        "FAKE_HTTP_TEST_ONLY" if fake_http else "FAKE_TEST_ONLY"
    )
    assert data["report"]["risks"][0]["evidence_status"] == "VERIFIED"
    assert data["total_tokens"] == 30
    assert data["report"]["tool_calls"] == ["get_resource"]
    assert budget.reservation(owner, reservation)["input_used"] == 20
    assert budget.reservation(owner, reservation)["output_used"] == 10
    assert budget.usage(owner)["request_count"] == 1


@pytest.mark.postgres
@pytest.mark.parametrize(
    "supervisor_count",
    [
        0,
        2,
        -1,
        pytest.param(
            -2,
            marks=pytest.mark.skipif(
                sys.platform != "linux", reason="pidfd identity is Linux-only"
            ),
        ),
        "fake_http",
        pytest.param(
            "fake_http_restart",
            marks=pytest.mark.skipif(
                sys.platform != "linux", reason="pidfd identity is Linux-only"
            ),
        ),
        "http_supervisor_cancel",
        "http_supervisor_timeout",
        "cancel",
        "timeout",
        "timeout_before_dispatch",
        "restart",
        "supervisor_cancel",
        "supervisor_timeout",
        "supervisor_timeout_before_dispatch",
    ],
)
def test_postgres_child_runs_harness_persists_result_and_settles(
    tmp_path, report, supervisor_count
):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.config import Settings
    from app.main import create_app
    from app.services.publish_service import PublishService
    from app.services.scan_service import ScanService
    from app.uploads.secrets import SecretInspector
    from tests.conftest import (
        MODULE,
        FakeCheckovSecrets,
        FixtureScanner,
        NeverCollect,
        RepoCollector,
    )

    settings = Settings(
        database_url=os.environ["TEST_DATABASE_URL"],
        app_environment="development",
        workspace_root=tmp_path / "workspace",
        snapshot_root=tmp_path / "snapshots",
        upload_root=tmp_path / "uploads",
        _env_file=None,
    )
    engine = create_engine(settings.database_url)
    sessions = sessionmaker(engine, expire_on_commit=False)
    publisher = PublishService(
        sessions,
        settings,
        collector=RepoCollector(MODULE),
        inspector=SecretInspector(settings, FakeCheckovSecrets(())),
    )
    scanner = ScanService(sessions, settings, NeverCollect(), FixtureScanner(report))
    try:
        with TestClient(
            create_app(settings, sessions, scanner, publish_service=publisher)
        ) as client:
            client.scans = scanner
            if isinstance(supervisor_count, int):
                exercise_process_flow(client, sessions, settings, supervisor_count=supervisor_count)
            elif supervisor_count == "fake_http":
                exercise_process_flow(
                    client, sessions, settings, supervisor_count=1, fake_http=True
                )
            else:
                exercise_termination(client, sessions, settings, tmp_path, supervisor_count)
    finally:
        engine.dispose()


@pytest.mark.parametrize("termination", ["cancel", "timeout", "timeout_before_dispatch", "restart"])
def test_cancel_or_timeout_reaps_and_conservatively_reconciles(
    stack, sessions, settings, tmp_path, termination
):
    exercise_termination(stack(), sessions, settings, tmp_path, termination)


@pytest.mark.parametrize(
    "termination",
    [
        "supervisor_cancel",
        "supervisor_timeout",
        "supervisor_timeout_before_dispatch",
        "http_supervisor_cancel",
        "http_supervisor_timeout",
    ],
)
def test_persistent_supervisor_terminates_worker(stack, sessions, settings, tmp_path, termination):
    exercise_termination(stack(), sessions, settings, tmp_path, termination)


def exercise_termination(client, sessions, settings, tmp_path, termination):
    fake_http = termination.startswith("http_")
    termination = termination.removeprefix("http_")
    through_supervisor = termination.startswith("supervisor_")
    termination = termination.removeprefix("supervisor_")
    import time
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4

    from app.core.exceptions import ScanTimeoutError
    from app.services.ai_budget import BudgetError
    from app.services.ai_worker_supervisor import supervise_test_job

    identity = uuid4().hex[:12]
    owner = sign_in(client, sessions, login=f"ai{identity}", github_id=int(identity, 16))
    created, _ = publish(client, visibility="PRIVATE")
    scan = UUID(created["scan_id"])
    with sessions() as session:
        ctx = load_context(session, scan, owner, client.scans.snapshot_store)
        module_id, version_id, digest = ctx.module_id, ctx.version_id, ctx.digest
    model = "gpt-5-mini-2025-08-07"
    budget = AIBudgetService(sessions)
    budget.create_account(owner, budget_limit=10000, request_limit=3, active_limit=1)
    with sessions.begin() as session:
        run = RunStore(session).create(
            owner_id=owner,
            scan_id=scan,
            module_id=module_id,
            version_id=version_id,
            source_digest=digest,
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
        request_key="cancel-test",
        model=model,
        input_limit=100,
        output_limit=30,
    )
    jobs = AILeaseStore(sessions)
    job = jobs.enqueue(owner, run, reservation)
    pid_file = tmp_path / "worker.pid"
    test_settings = settings.model_copy(update={"app_environment": "test"})
    with ThreadPoolExecutor(max_workers=1) as pool:
        if through_supervisor:
            root = Path(__file__).resolve().parents[2]
            env = {
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(root),
                "LANG": "C.UTF-8",
                "APP_ENVIRONMENT": "test",
                "DATABASE_URL": settings.database_url,
                "SNAPSHOT_ROOT": str(settings.snapshot_root),
            }
            future = pool.submit(
                ProcessRunner().run,
                [
                    sys.executable,
                    "-m",
                    "app.services.ai_persistent_supervisor",
                    "--test-fake",
                    *(["--test-openai-http"] if fake_http else []),
                    "--test-worker-pid-file",
                    str(pid_file),
                    "--test-fake-delay",
                    "0" if termination == "timeout_before_dispatch" else "10",
                    "--test-pre-dispatch-delay",
                    "10" if termination == "timeout_before_dispatch" else "0",
                    "--test-worker-timeout",
                    "20" if termination == "cancel" else "5",
                    "--idle-exit-seconds",
                    "1",
                ],
                cwd=root,
                timeout=30,
                env=env,
                output_limit=10000,
            )
        elif termination == "restart":
            from uuid import uuid4

            root = Path(__file__).resolve().parents[2]
            env = {
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(root),
                "LANG": "C.UTF-8",
                "APP_ENVIRONMENT": "test",
                "DATABASE_URL": settings.database_url,
                "SNAPSHOT_ROOT": str(settings.snapshot_root),
                "AI_TEST_FAKE_DELAY_SECONDS": "10",
                "AI_TEST_WORKER_PID_FILE": str(pid_file),
            }
            future = pool.submit(
                ProcessRunner().run,
                [
                    sys.executable,
                    "-m",
                    "app.services.ai_worker",
                    "--test-fake",
                    "--job-id",
                    str(job),
                    "--worker-id",
                    str(uuid4()),
                ],
                cwd=root,
                timeout=5,
                env=env,
                output_limit=10000,
            )
        else:
            future = pool.submit(
                supervise_test_job,
                test_settings,
                sessions,
                job,
                timeout=5 if termination != "cancel" else 20,
                fake_delay=0 if termination == "timeout_before_dispatch" else 10,
                pre_dispatch_delay=10 if termination == "timeout_before_dispatch" else 0,
                pid_file=pid_file,
            )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            expected_state = (
                "NOT_SENT" if termination == "timeout_before_dispatch" else "MAYBE_SENT"
            )
            if (
                pid_file.exists()
                and jobs.get(owner, job)["status"] == "RUNNING"
                and budget.reservation(owner, reservation)["dispatch_state"] == expected_state
            ):
                break
            time.sleep(0.02)
        assert (
            pid_file.exists()
            and budget.reservation(owner, reservation)["dispatch_state"] == expected_state
        )
        if termination == "cancel":
            jobs.request_cancel(owner, job)
            result = future.result(timeout=8)
            assert result.returncode == 0 if through_supervisor else result.returncode != 0
        elif through_supervisor:
            assert future.result(timeout=12).returncode == 0
        else:
            with pytest.raises(ScanTimeoutError):
                future.result(timeout=8)
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    if termination == "restart":
        from uuid import uuid4

        from sqlalchemy import update

        from app.models.ai_worker_job import AIWorkerJob
        from app.services.ai_worker_lease import LeaseError

        # Simulate a new supervisor observing an expired lease after the child died.
        with sessions.begin() as session:
            session.execute(
                update(AIWorkerJob).where(AIWorkerJob.id == str(job)).values(lease_until=0)
            )
        jobs = AILeaseStore(sessions)
        jobs.mark_expired_unknown(job)
        with pytest.raises(LeaseError):
            jobs.claim(job, uuid4())
    assert jobs.get(owner, job)["status"] == "UNKNOWN"
    state = budget.reservation(owner, reservation)
    if termination == "timeout_before_dispatch":
        assert state["status"] == "RESERVED" and state["settled_amount"] == 0
        assert budget.usage(owner)["active"] == 1
    else:
        assert state["status"] == "UNKNOWN" and state["settled_amount"] == state["reserved_amount"]
        assert budget.usage(owner)["active"] == 1
    saved = client.get(f"/api/scans/{scan}/ai-analyses/{run}").json()
    assert saved["status"] == "UNKNOWN"
    if termination != "timeout_before_dispatch":
        with pytest.raises(BudgetError):
            budget.settle(owner_id=owner, reservation_id=reservation, outcome="UNKNOWN")
