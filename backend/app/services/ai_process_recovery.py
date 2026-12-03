"""Conservative pidfd tracking for explicitly test-only, one-process workers."""

import os
import select
import signal
import time
from uuid import UUID

from sqlalchemy import select as query

from app.ai.storage import runs
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_process_identity import IdentityError, ProcessIdentity, open_verified
from app.services.ai_worker_lease import AILeaseStore, LeaseError, _now


class TestProcessRecovery:
    def __init__(self, factory, own_supervisor):
        self.factory = factory
        self.own_supervisor = str(own_supervisor)
        self.handles = {}

    def poll(self):
        # Only attach to registered test-fake workers, never arbitrary operating-system PIDs.
        with self.factory() as session:
            rows = (
                session.execute(
                    query(AIWorkerJob)
                    .join(runs, runs.c.id == AIWorkerJob.run_id)
                    .where(
                        AIWorkerJob.status == "RUNNING",
                        AIWorkerJob.oci_phase.is_(None),
                        AIWorkerJob.supervisor_id.is_not(None),
                        AIWorkerJob.supervisor_id != self.own_supervisor,
                        runs.c.provider == "test-fake",
                    )
                )
                .scalars()
                .all()
            )
            for job in rows:
                if job.id in self.handles:
                    continue
                try:
                    identity = ProcessIdentity(
                        job.process_host, job.process_boot, job.process_pid, job.process_start
                    )
                    fd = open_verified(identity)
                    self.handles[job.id] = (fd, job.lease_owner, job.fence, None)
                except (IdentityError, TypeError):
                    # No signal and no resource release when identity cannot be verified.
                    continue
        for job_id, (fd, owner, fence, signalled_at) in list(self.handles.items()):
            with self.factory() as session:
                job = session.get(AIWorkerJob, job_id)
                db_now = session.scalar(query(_now(session)))
                valid = (
                    job is not None
                    and job.status == "RUNNING"
                    and job.lease_owner == owner
                    and job.fence == fence
                    and job.lease_until is not None
                    and job.lease_until > db_now
                )
                cancel = valid and job.cancel_requested
            if select.select([fd], [], [], 0)[0]:
                if valid:
                    try:
                        AILeaseStore(self.factory).quarantine_unconfirmed(
                            UUID(job_id), UUID(owner), token=UUID(fence)
                        )
                    except LeaseError:
                        pass
                os.close(fd)
                del self.handles[job_id]
            elif not valid:
                os.close(fd)
                del self.handles[job_id]
            elif cancel:
                try:
                    if signalled_at is None:
                        signal.pidfd_send_signal(fd, signal.SIGTERM)
                        self.handles[job_id] = (fd, owner, fence, time.monotonic())
                    elif time.monotonic() - signalled_at >= 2:
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                except ProcessLookupError:
                    pass  # Readiness on the pidfd is checked on the next poll.

    def close(self):
        for fd, _, _, _ in self.handles.values():
            os.close(fd)
        self.handles.clear()
