"""Isolated persistent supervisor for explicitly synthetic test jobs only.

On supported Linux systems it can attach to a verified single-process test
worker using a pidfd. Expired jobs are quarantined, never retried.
"""

import argparse
import os
import signal
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Thread
from uuid import UUID, uuid4

from sqlalchemy import select

from app.ai.storage import runs
from app.core.config import Settings
from app.core.database import create_session_factory
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_worker_lease import AILeaseStore, LeaseError, _now
from app.services.ai_worker_supervisor import supervise_test_job


def run_test_supervisor(
    settings,
    *,
    stop: Event,
    max_workers=1,
    poll_seconds=0.25,
    idle_exit_seconds=None,
    test_fake_delay=0,
    test_pre_dispatch_delay=0,
    test_worker_timeout=75,
    test_worker_pid_file=None,
    test_openai_http=False,
):
    """Poll DB and supervise test-fake children; intentionally not production enabled."""
    if (
        settings.app_environment != "test"
        or not 1 <= max_workers <= 8
        or not 0.05 <= poll_seconds <= 5
        or not 0 <= test_fake_delay <= 20
        or not 0 <= test_pre_dispatch_delay <= 20
        or not 1 <= test_worker_timeout <= 120
    ):
        raise ValueError("테스트 Supervisor 설정이 올바르지 않습니다.")
    if idle_exit_seconds is not None and not 0.1 <= idle_exit_seconds <= 30:
        raise ValueError("대기 종료 설정이 올바르지 않습니다.")
    factory = create_session_factory(settings.database_url)
    leases = AILeaseStore(factory)
    supervisor_id = uuid4()
    from app.services.ai_process_identity import IdentityError, host_boot

    try:
        host_boot()
        identity_enabled = True
    except IdentityError:
        identity_enabled = False
    recovery = None
    if identity_enabled:
        from app.services.ai_process_recovery import TestProcessRecovery

        recovery = TestProcessRecovery(factory, supervisor_id)
    inflight = {}
    idle_since = time.monotonic()
    try:
        with ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="ai-supervisor"
        ) as pool:
            while not stop.is_set():
                if recovery is not None:
                    recovery.poll()
                for job_id, future in list(inflight.items()):
                    if future.done():
                        # Results may contain infrastructure detail. Do not log exception text.
                        try:
                            future.result()
                        except Exception:
                            pass
                        del inflight[job_id]
                with factory() as session:
                    expired = session.scalars(
                        select(AIWorkerJob.id)
                        .join(runs, runs.c.id == AIWorkerJob.run_id)
                        .where(
                            AIWorkerJob.status == "RUNNING",
                            AIWorkerJob.oci_phase.is_(None),
                            AIWorkerJob.lease_until <= _now(session),
                            runs.c.provider == "test-fake",
                        )
                        .limit(100)
                    ).all()
                for job_id in expired:
                    try:
                        leases.mark_expired_unknown(UUID(job_id))
                    except LeaseError:
                        pass  # Another supervisor or a finalizer won the race.
                with factory() as session:
                    query = (
                        select(AIWorkerJob.id)
                        .join(runs, runs.c.id == AIWorkerJob.run_id)
                        .where(
                            AIWorkerJob.status == "QUEUED",
                            AIWorkerJob.oci_phase.is_(None),
                            AIWorkerJob.cancel_requested.is_(False),
                            runs.c.provider == "test-fake",
                        )
                    )
                    if inflight:
                        query = query.where(AIWorkerJob.id.not_in(list(inflight)))
                    queued = (
                        session.scalars(
                            query.order_by(AIWorkerJob.id).limit(max_workers - len(inflight))
                        ).all()
                        if len(inflight) < max_workers
                        else []
                    )
                for job_id in queued:
                    inflight[job_id] = pool.submit(
                        supervise_test_job,
                        settings,
                        factory,
                        UUID(job_id),
                        fake_delay=test_fake_delay,
                        pre_dispatch_delay=test_pre_dispatch_delay,
                        timeout=test_worker_timeout,
                        pid_file=test_worker_pid_file,
                        supervisor_id=supervisor_id if identity_enabled else None,
                        test_openai_http=test_openai_http,
                    )
                if queued or inflight:
                    idle_since = time.monotonic()
                elif (
                    idle_exit_seconds is not None
                    and time.monotonic() - idle_since >= idle_exit_seconds
                ):
                    break
                stop.wait(poll_seconds)
    finally:
        if recovery is not None:
            recovery.close()
        factory.kw["bind"].dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-fake", action="store_true")
    parser.add_argument("--test-openai-http", action="store_true")
    parser.add_argument("--max-workers", type=int, default=1)
    parser.add_argument("--idle-exit-seconds", type=float)
    parser.add_argument("--test-fake-delay", type=int, default=0)
    parser.add_argument("--test-pre-dispatch-delay", type=int, default=0)
    parser.add_argument("--test-worker-timeout", type=int, default=75)
    parser.add_argument("--test-worker-pid-file", type=Path)
    parser.add_argument("--test-crash-after", type=float)
    args = parser.parse_args()
    if not args.test_fake:
        parser.error("실제 Provider Supervisor는 아직 활성화되지 않았습니다.")
    stop = Event()
    settings = Settings()
    if settings.app_environment != "test":
        parser.error("테스트 환경에서만 실행할 수 있습니다.")
    if args.test_crash_after is not None:
        if not 0.5 <= args.test_crash_after <= 20:
            parser.error("테스트 종료 시간이 올바르지 않습니다.")

        def crash():
            if not stop.wait(args.test_crash_after):
                os.kill(os.getpid(), signal.SIGKILL)

        Thread(target=crash, daemon=True).start()

    def shutdown(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    run_test_supervisor(
        settings,
        stop=stop,
        max_workers=args.max_workers,
        idle_exit_seconds=args.idle_exit_seconds,
        test_fake_delay=args.test_fake_delay,
        test_pre_dispatch_delay=args.test_pre_dispatch_delay,
        test_worker_timeout=args.test_worker_timeout,
        test_worker_pid_file=args.test_worker_pid_file,
        test_openai_http=args.test_openai_http,
    )


if __name__ == "__main__":
    main()
