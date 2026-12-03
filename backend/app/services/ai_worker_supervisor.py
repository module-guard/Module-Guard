"""Test-only subprocess supervisor using the project's bounded ProcessRunner."""

import os
import sys
from pathlib import Path
from uuid import UUID, uuid4

from app.core.config import Settings
from app.services.ai_worker_lease import AILeaseStore, LeaseError
from app.utils.subprocess import ProcessRunner


def supervise_test_job(
    settings: Settings,
    session_factory,
    job_id: UUID,
    *,
    timeout: int = 75,
    fake_delay: int = 0,
    pre_dispatch_delay: int = 0,
    pid_file: Path | None = None,
    supervisor_id: UUID | None = None,
    test_openai_http: bool = False,
):
    """Run one fake child; quarantine because descendant exit is unconfirmed."""
    if (
        settings.app_environment != "test"
        or not 1 <= timeout <= 120
        or not 0 <= fake_delay <= 20
        or not 0 <= pre_dispatch_delay <= 20
    ):
        raise ValueError("테스트 Worker 설정이 올바르지 않습니다.")
    worker_id = uuid4()
    root = Path(__file__).resolve().parents[2]
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(root),
        "LANG": "C.UTF-8",
        "APP_ENVIRONMENT": "test",
        "DATABASE_URL": settings.database_url,
        "SNAPSHOT_ROOT": str(settings.snapshot_root),
        "AI_TEST_FAKE_DELAY_SECONDS": str(fake_delay),
        "AI_TEST_PRE_DISPATCH_DELAY_SECONDS": str(pre_dispatch_delay),
    }
    if supervisor_id is not None:
        env["AI_TEST_SUPERVISOR_ID"] = str(supervisor_id)
    if pid_file is not None:
        env["AI_TEST_WORKER_PID_FILE"] = str(pid_file)
    args = [
        sys.executable,
        "-m",
        "app.services.ai_worker",
        "--test-fake",
        "--job-id",
        str(job_id),
        "--worker-id",
        str(worker_id),
    ]
    if test_openai_http:
        args.append("--test-openai-http")
    try:
        return ProcessRunner().run(args, cwd=root, timeout=timeout, env=env, output_limit=10000)
    finally:
        # Reaping the leader does not prove escaped descendants have exited.
        # The worker ID ensures a failed contender cannot quarantine another worker.
        try:
            AILeaseStore(session_factory).quarantine_unconfirmed(job_id, worker_id)
        except LeaseError:
            pass  # The child completed, or never acquired this job.
