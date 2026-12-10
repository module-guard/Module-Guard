"""Test-only discovery of OCI containers created before DB registration. Not a production broker.

Discovery is driven by the database: a launcher records an execution intent (job, nonce, expected
image and runtime) before `docker create`. Only after that intent expires may a Supervisor look for
containers carrying the owner, job AND nonce labels of that exact intent. It never enumerates or
touches containers that no open intent names.
"""

from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sqlalchemy import exists, select, update
from sqlalchemy.exc import IntegrityError

from app.ai.storage import runs
from app.models.ai_budget import AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_test_isolation import (
    IsolationError,
    OCIProbeIsolation,
    RuntimeUnavailable,
)
from app.services.ai_oci_test_terminator import ORPHAN_ADOPTED
from app.services.ai_worker_lease import _now

_FIELDS = (
    "id",
    "owner_id",
    "oci_nonce",
    "oci_test_owner",
    "oci_image_id",
    "oci_runtime_id",
)


class OCIOrphanRecovery:
    def __init__(
        self,
        factory,
        docker: Path | None,
        image="module-guard-api:latest",
        runtime_for=None,
        provider="test-fake",
    ):
        if provider not in {"test-fake", "azure"} or (provider == "azure" and runtime_for is None):
            raise ValueError("Unsupported OCI recovery provider.")
        self.provider = provider
        self.factory, self.docker, self.image = factory, docker, image
        self.runtime_for = runtime_for or self._direct_runtime

    def _direct_runtime(self, job):
        return OCIProbeIsolation(
            executable=self.docker,
            image=self.image,
            app_environment="test",
            test_owner=UUID(job["oci_test_owner"]),
        )

    def _intents(self):
        with self.factory() as session:
            rows = session.execute(
                select(AIWorkerJob, AIWorkerJob.oci_deadline <= _now(session))
                .join(runs, runs.c.id == AIWorkerJob.run_id)
                .where(
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.oci_phase == "INTENT",
                    AIWorkerJob.oci_container_id.is_(None),
                    runs.c.provider == self.provider,
                )
            ).all()
            return [({k: getattr(j, k) for k in _FIELDS}, bool(expired)) for j, expired in rows]

    def _adopt(self, job, container_id) -> bool:
        """One conditional UPDATE: register the verified container AND fence the launcher.

        cancel_requested=True makes a returning launcher's approval (and any Worker claim) fail;
        phase leaves INTENT so its registration fails too. Returns False if somebody else won.
        """
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == job["id"],
                    AIWorkerJob.owner_id == job["owner_id"],
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.oci_phase == "INTENT",
                    AIWorkerJob.oci_nonce == job["oci_nonce"],
                    AIWorkerJob.oci_test_owner == job["oci_test_owner"],
                    AIWorkerJob.oci_image_id == job["oci_image_id"],
                    AIWorkerJob.oci_runtime_id == job["oci_runtime_id"],
                    AIWorkerJob.oci_container_id.is_(None),
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.oci_deadline <= _now(session),
                    exists(
                        select(AIBudgetReservation.id).where(
                            AIBudgetReservation.id == AIWorkerJob.reservation_id,
                            AIBudgetReservation.status == "RESERVED",
                            AIBudgetReservation.dispatch_state == "NOT_SENT",
                        )
                    ),
                    exists(
                        select(runs.c.id).where(
                            runs.c.id == AIWorkerJob.run_id,
                            runs.c.owner_id == job["owner_id"],
                            runs.c.status == "RUNNING",
                        )
                    ),
                )
                .values(
                    oci_container_id=container_id,
                    oci_phase="REGISTERED",
                    cancel_requested=True,
                    oci_cleanup_result=ORPHAN_ADOPTED,
                )
            )
            return changed.rowcount == 1

    def _quarantine(self, job):
        """Unverifiable launch: manual investigation. Slot kept, no refund, nothing is touched."""
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == job["id"],
                    AIWorkerJob.owner_id == job["owner_id"],
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.oci_phase == "INTENT",
                    AIWorkerJob.oci_container_id.is_(None),
                )
                .values(status="UNKNOWN", oci_cleanup_result="ORPHAN_UNCONFIRMED")
            )
            if changed.rowcount == 1:
                session.execute(
                    update(runs)
                    .where(
                        runs.c.id == session.get(AIWorkerJob, job["id"]).run_id,
                        runs.c.owner_id == job["owner_id"],
                        runs.c.status == "RUNNING",
                    )
                    .values(
                        status="UNKNOWN",
                        error_code="OCI_ORPHAN_UNCONFIRMED",
                        finished_at=datetime.now(timezone.utc),
                    )
                )

    def recover(self) -> int:
        """Adopt verified orphans of expired intents; return how many intents are still open."""
        pending = 0
        for job, expired in self._intents():
            if not expired:
                pending += 1  # the launcher still has its window; never race it
                continue
            runtime = self.runtime_for(job)
            if runtime is None:  # an intent owned by another Supervisor identity: not ours
                continue
            try:
                if runtime.runtime_identity() != job["oci_runtime_id"]:
                    raise IsolationError("런타임이 일치하지 않습니다.")
                candidates = runtime.find_launch_candidates(UUID(job["id"]), UUID(job["oci_nonce"]))
                if len(candidates) != 1:  # none (never created) or ambiguous: do not guess
                    raise IsolationError("고아 컨테이너를 유일하게 식별할 수 없습니다.")
                state = runtime.inspect(candidates[0], UUID(job["id"]))
                if state["nonce"] != job["oci_nonce"] or state["image_id"] != job["oci_image_id"]:
                    raise IsolationError("고아 컨테이너의 nonce 또는 이미지가 일치하지 않습니다.")
                if not self._adopt(job, candidates[0]):
                    # Lost to the launcher or another Supervisor, or the job is inconsistent.
                    if any(j["id"] == job["id"] for j, _ in self._intents()):
                        raise IsolationError("고아 작업 상태가 일치하지 않습니다.")
            except RuntimeUnavailable:
                pending += 1  # cannot see the runtime right now: neither adopt nor give up
            except (IsolationError, IntegrityError):
                self._quarantine(job)
        return pending
