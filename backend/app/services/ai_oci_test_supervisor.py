"""Persistent, explicitly test-only OCI recovery; no Worker or API activation."""

import argparse
import os
import signal
import time
from pathlib import Path
from threading import Event
from uuid import UUID

from sqlalchemy import select

from app.ai.storage import runs
from app.core.config import Settings
from app.core.database import create_session_factory
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_broker_client import BrokerRuntime
from app.services.ai_oci_test_finalizer import FinalizerError, OCIProbeFinalizer
from app.services.ai_oci_test_isolation import (
    IsolationError,
    OCIProbeIsolation,
    RuntimeUnavailable,
)
from app.services.ai_oci_test_launcher import OCILauncher
from app.services.ai_oci_test_orphans import OCIOrphanRecovery
from app.services.ai_oci_test_terminator import OCIProbeTerminator, TerminationError, quarantine
from app.services.ai_worker_lease import _now


def recover_once(
    factory,
    docker: Path | None,
    *,
    crash_before_cleanup=False,
    crash_after_exit_evidence=False,
    runtime_for=None,
    provider="test-fake",
):
    """Read registered OCI jobs; never start or redispatch a model request."""
    with factory() as session:
        rows = session.execute(
            select(AIWorkerJob, runs.c.provider, AIWorkerJob.oci_deadline <= _now(session))
            .join(runs, runs.c.id == AIWorkerJob.run_id)
            .where(
                AIWorkerJob.oci_container_id.is_not(None),
                AIWorkerJob.status.in_(["QUEUED", "RUNNING"]),
                runs.c.provider == provider,
            )
        ).all()
        jobs = [
            {
                name: getattr(job, name)
                for name in (
                    "id",
                    "owner_id",
                    "lease_owner",
                    "fence",
                    "oci_test_owner",
                    "oci_container_id",
                    "oci_image_id",
                    "oci_runtime_id",
                    "oci_phase",
                    "oci_deleted_at",
                    "oci_exit_verified_at",
                    "cancel_requested",
                    "oci_cleanup_result",
                )
            }
            | {"timed_out": bool(expired)}
            for job, _provider, expired in rows
        ]
    for job in jobs:
        worker, fence = job["lease_owner"], job["fence"]
        try:
            runtime = (
                runtime_for(job)
                if runtime_for
                else OCIProbeIsolation(
                    executable=docker,
                    image="module-guard-api:latest",
                    app_environment="test",
                    test_owner=UUID(job["oci_test_owner"]),
                )
            )
            if runtime is None:  # another Supervisor identity's job: never ours to touch
                continue
            if not job["oci_runtime_id"] or runtime.runtime_identity() != job["oci_runtime_id"]:
                raise IsolationError("런타임 식별을 확인할 수 없습니다.")
            saved = job["oci_phase"] == "RESULT_SAVED"
            # A committed result wins over a later cancel or deadline: only the Finalizer
            # closes it. Before that, cancel/timeout fence the Worker and stop the container.
            reason = (
                None
                if saved
                else "ORPHANED"
                if job["oci_cleanup_result"] in ("ORPHAN_ADOPTED", "ORPHAN_IN_PROGRESS")
                else "TIMED_OUT"
                if job["oci_cleanup_result"] == "TIMEOUT_IN_PROGRESS"
                else "CANCELLED"
                if job["cancel_requested"]
                else "TIMED_OUT"
                if job["timed_out"]
                else None
            )
            if reason:
                # Verified container stop+delete; budget and slot move only on that evidence.
                OCIProbeTerminator(factory, runtime).terminate(
                    UUID(job["owner_id"]), UUID(job["id"]), reason
                )
                continue
            if saved and worker and fence:
                # Finalizer acquires the cleanup fence before touching OCI. A peer
                # may already have deleted the container and still be committing.
                if crash_before_cleanup:
                    os.kill(os.getpid(), signal.SIGKILL)
                finalizer = OCIProbeFinalizer(factory, runtime)
                if crash_after_exit_evidence:
                    original_write = finalizer._write

                    def crash_after_write(*args, **values):
                        original_write(*args, **values)
                        if "oci_exit_verified_at" in values:
                            os.kill(os.getpid(), signal.SIGKILL)

                    finalizer._write = crash_after_write
                finalizer.finalize(
                    UUID(job["owner_id"]), UUID(job["id"]), UUID(worker), UUID(fence)
                )
            elif job["oci_deleted_at"] is None:
                state = runtime.inspect(job["oci_container_id"], UUID(job["id"]))
                if state["image_id"] != job["oci_image_id"]:
                    raise IsolationError("이미지를 확인할 수 없습니다.")
            elif job["oci_exit_verified_at"] is None:
                raise IsolationError("종료 증거가 없습니다.")
        except RuntimeUnavailable:
            continue  # runtime unreachable: change nothing, retry on the next poll
        except (IsolationError, ValueError, TypeError):
            quarantine(factory, job["id"], job["owner_id"], worker, fence)
        except (FinalizerError, TerminationError):
            # Busy cleanup or a concurrent transition: subsequent polling rechecks.
            pass
    return len(jobs)


def run(
    settings,
    *,
    docker: Path | None = None,
    broker=None,
    launch=False,
    stop: Event,
    poll_seconds=0.25,
    idle_exit_seconds=None,
    crash_before_cleanup=False,
    crash_after_exit_evidence=False,
    provider="test-fake",
):
    # Exactly one runtime boundary: a direct Docker path (legacy test layer) or a broker client.
    if (broker is None) == (docker is None) or (launch and broker is None):
        raise ValueError("Docker 경로와 브로커 중 정확히 하나를 지정해야 합니다.")
    if provider not in {"test-fake", "azure"}:
        raise ValueError("Unsupported OCI provider.")
    if (
        (provider == "test-fake" and settings.app_environment != "test")
        or (provider == "azure" and (broker is None or docker is not None))
        or (docker is not None and not docker.is_absolute())
    ):
        raise ValueError("OCI Supervisor는 테스트 환경에서만 사용할 수 있습니다.")
    if not 0.05 <= poll_seconds <= 5 or (
        idle_exit_seconds is not None and not 0.1 <= idle_exit_seconds <= 30
    ):
        raise ValueError("OCI Supervisor 설정이 올바르지 않습니다.")
    factory = create_session_factory(settings.database_url)
    idle = time.monotonic()
    runtime_for = (
        (lambda job: broker if job["oci_test_owner"] == broker.owner else None) if broker else None
    )
    orphans = OCIOrphanRecovery(factory, docker, runtime_for=runtime_for, provider=provider)
    launcher = OCILauncher(factory, broker, provider=provider) if launch else None
    try:
        while not stop.is_set():
            # Orphan discovery runs first, from the first poll (i.e. at Supervisor start), so a
            # container created before DB registration is adopted before anything else acts.
            pending_intents = orphans.recover()
            launched = launcher.launch_pending() if launcher else 0
            if (
                recover_once(
                    factory,
                    docker,
                    crash_before_cleanup=crash_before_cleanup,
                    crash_after_exit_evidence=crash_after_exit_evidence,
                    runtime_for=runtime_for,
                    provider=provider,
                )
                or pending_intents
                or launched
                or (launcher and launcher.pending())
            ):
                idle = time.monotonic()
            elif idle_exit_seconds is not None and time.monotonic() - idle >= idle_exit_seconds:
                break
            stop.wait(poll_seconds)
    finally:
        factory.kw["bind"].dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-oci", action="store_true")
    parser.add_argument("--docker", type=Path)  # legacy direct-Docker test layer
    parser.add_argument("--broker-socket", type=Path)  # preferred: no Docker access at all
    parser.add_argument("--supervisor-id", type=UUID)
    parser.add_argument("--broker-key-file", type=Path)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--idle-exit-seconds", type=float)
    parser.add_argument("--test-crash-before-cleanup", action="store_true")
    parser.add_argument("--test-crash-after-exit-evidence", action="store_true")
    args = parser.parse_args()
    if not args.test_oci:
        parser.error("테스트 모드를 명시해야 합니다.")
    broker = None
    if args.broker_socket:
        if args.docker or not args.supervisor_id or not args.broker_key_file:
            parser.error(
                "브로커 모드는 --docker 없이 --supervisor-id와 --broker-key-file이 필요합니다."
            )
        key_file = args.broker_key_file
        if key_file.stat().st_mode & 0o077 or key_file.stat().st_uid != os.getuid():
            parser.error("키 파일은 소유자만 읽을 수 있어야 합니다(0600).")
        broker = BrokerRuntime(args.broker_socket, args.supervisor_id, key_file.read_text().strip())
    elif not args.docker or args.launch:
        parser.error(
            "--docker 또는 --broker-socket 중 하나가 필요하고 --launch는 브로커가 필요합니다."
        )
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    run(
        Settings(),
        docker=args.docker,
        broker=broker,
        launch=args.launch,
        stop=stop,
        idle_exit_seconds=args.idle_exit_seconds,
        crash_before_cleanup=args.test_crash_before_cleanup,
        crash_after_exit_evidence=args.test_crash_after_exit_evidence,
    )


if __name__ == "__main__":
    main()
