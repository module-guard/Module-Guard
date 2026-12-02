"""Test-only OCI termination for cancelled or timed-out jobs; never a production broker."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update

from app.ai.storage import runs
from app.models.ai_budget import AIBudgetAccount, AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_test_isolation import IsolationError, RuntimeUnavailable
from app.services.ai_worker_lease import AILeaseStore, LeaseError, _now


class TerminationError(Exception):
    pass


# reason -> (in-progress marker, run error_code, final job phase/result label, run status)
REASONS = {
    "CANCELLED": ("CANCEL_IN_PROGRESS", "USER_CANCELLED", "CANCELLED", "CANCELLED"),
    "TIMED_OUT": ("TIMEOUT_IN_PROGRESS", "JOB_TIMEOUT", "TIMED_OUT", "TIMED_OUT"),
    "ORPHANED": ("ORPHAN_IN_PROGRESS", "OCI_ORPHAN", "ORPHANED", "CANCELLED"),
}
ORPHAN_ADOPTED = "ORPHAN_ADOPTED"
_OPEN = ["QUEUED", "RUNNING"]


def quarantine(factory, job_id, owner, worker, fence):
    """Fence an unconfirmed job as UNKNOWN; keeps the slot and never refunds."""
    if worker and fence:
        try:
            AILeaseStore(factory).quarantine_unconfirmed(
                UUID(job_id), UUID(worker), token=UUID(fence)
            )
        except LeaseError:
            pass
        return
    # Pre-claim uncertainty retains the entire reservation and active slot.
    with factory.begin() as session:
        changed = session.execute(
            update(AIWorkerJob)
            .where(
                AIWorkerJob.id == job_id,
                AIWorkerJob.owner_id == owner,
                AIWorkerJob.status == "QUEUED",
                AIWorkerJob.oci_container_id.is_not(None),
            )
            .values(status="UNKNOWN")
        )
        if changed.rowcount:
            job = session.get(AIWorkerJob, job_id)
            result = session.execute(
                update(runs)
                .where(
                    runs.c.id == job.run_id,
                    runs.c.owner_id == owner,
                    runs.c.status == "RUNNING",
                )
                .values(
                    status="UNKNOWN",
                    error_code="OCI_IDENTITY_UNCONFIRMED",
                    finished_at=datetime.now(timezone.utc),
                )
            )
            if result.rowcount != 1:
                raise TerminationError("분석 상태를 확인할 수 없습니다.")


class OCIProbeTerminator:
    """Fenced cancel/timeout: claim, verified stop, verified delete, then one DB transition."""

    def __init__(self, factory, runtime):
        self.factory = factory
        self.runtime = runtime

    def _claim(self, owner, job, reason, token):
        marker = REASONS[reason][0]
        with self.factory.begin() as session:
            now = _now(session)
            if reason == "CANCELLED":
                trigger = AIWorkerJob.cancel_requested.is_(True)
            elif reason == "TIMED_OUT":
                trigger = AIWorkerJob.oci_deadline <= now
            else:  # only a job whose container was adopted as a never-approved orphan
                trigger = AIWorkerJob.oci_cleanup_result.in_([ORPHAN_ADOPTED, marker])
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.owner_id == str(owner),
                    AIWorkerJob.oci_test_owner == self.runtime.owner,
                    AIWorkerJob.oci_container_id.is_not(None),
                    AIWorkerJob.status.in_(_OPEN),
                    AIWorkerJob.oci_slot_released.is_(False),
                    # A committed result is the completion point: only the Finalizer may close it.
                    AIWorkerJob.oci_phase != "RESULT_SAVED",
                    trigger,
                    or_(
                        AIWorkerJob.oci_cleanup_token.is_(None),
                        AIWorkerJob.oci_cleanup_until <= now,
                    ),
                )
                # lease_until=0 and cancel_requested fence every later Worker write.
                .values(
                    lease_until=0,
                    cancel_requested=True,
                    oci_cleanup_token=str(token),
                    oci_cleanup_until=now + 90,
                    oci_cleanup_result=marker,
                )
            )
            return changed.rowcount == 1

    def _snapshot(self, job, owner, token):
        with self.factory() as session:
            row = session.scalar(
                select(AIWorkerJob).where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.owner_id == str(owner),
                    AIWorkerJob.oci_test_owner == self.runtime.owner,
                    AIWorkerJob.oci_cleanup_token == str(token),
                    AIWorkerJob.oci_cleanup_until > _now(session),
                    AIWorkerJob.status.in_(_OPEN),
                )
            )
            if row is None:
                raise TerminationError("OCI 종료 권한이 만료됐습니다.")
            return {
                k: getattr(row, k)
                for k in (
                    "oci_container_id",
                    "oci_image_id",
                    "oci_runtime_id",
                    "oci_deleted_at",
                    "oci_exit_verified_at",
                    "lease_owner",
                    "fence",
                )
            }

    def _write(self, job, token, **values):
        with self.factory.begin() as session:
            result = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.status.in_(_OPEN),
                    AIWorkerJob.oci_cleanup_token == str(token),
                    AIWorkerJob.oci_cleanup_until > _now(session),
                )
                .values(**values, oci_cleanup_until=_now(session) + 90)
            )
            if result.rowcount != 1:
                raise TerminationError("OCI 종료 권한이 만료됐습니다.")

    def _complete(self, owner, job, token, reason):
        _, code, label, run_status = REASONS[reason]
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.owner_id == str(owner),
                    AIWorkerJob.oci_test_owner == self.runtime.owner,
                    AIWorkerJob.status.in_(_OPEN),
                    AIWorkerJob.oci_slot_released.is_(False),
                    AIWorkerJob.oci_exit_verified_at.is_not(None),
                    AIWorkerJob.oci_deleted_at.is_not(None),
                    AIWorkerJob.oci_cleanup_token == str(token),
                    AIWorkerJob.oci_cleanup_until > _now(session),
                )
                .values(
                    status="CANCELLED",
                    oci_phase=label,
                    oci_slot_released=True,
                    oci_cleanup_result=label,
                    oci_cleanup_token=None,
                    oci_cleanup_until=None,
                )
            )
            if changed.rowcount != 1:
                raise TerminationError("OCI 작업을 종료 완료로 기록할 수 없습니다.")
            row = session.get(AIWorkerJob, str(job))
            res = session.scalar(
                select(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == row.reservation_id,
                    AIBudgetReservation.owner_id == str(owner),
                )
                .with_for_update()
            )
            held = charge = 0  # reserved amount leaving the account, and amount now spent
            if res is not None and res.status == "RESERVED" and res.dispatch_state == "NOT_SENT":
                res.status, res.settled_amount, held = "RELEASED", 0, res.reserved_amount
            elif (
                res is not None and res.status == "RESERVED" and res.dispatch_state == "MAYBE_SENT"
            ):
                # Remote processing is unknowable: charge in full, free only the slot.
                res.status, res.settled_amount = "UNKNOWN_CLOSED", res.reserved_amount
                held = charge = res.reserved_amount
            else:
                raise TerminationError("예산 원장 상태를 확인할 수 없습니다.")
            account = session.execute(
                update(AIBudgetAccount)
                .where(
                    AIBudgetAccount.owner_id == str(owner),
                    AIBudgetAccount.active > 0,
                    AIBudgetAccount.reserved >= held,
                )
                .values(
                    active=AIBudgetAccount.active - 1,
                    reserved=AIBudgetAccount.reserved - held,
                    spent=AIBudgetAccount.spent + charge,
                )
            )
            run = session.execute(
                update(runs)
                .where(
                    runs.c.id == row.run_id,
                    runs.c.owner_id == str(owner),
                    runs.c.status == "RUNNING",
                )
                .values(status=run_status, error_code=code, finished_at=datetime.now(timezone.utc))
            )
            if account.rowcount != 1 or run.rowcount != 1:
                raise TerminationError("슬롯 또는 분석 상태가 일치하지 않습니다.")

    def terminate(self, owner: UUID, job: UUID, reason: str):
        """Return "TERMINATED" or "BUSY"; unconfirmed runtime state quarantines as UNKNOWN."""
        if reason not in REASONS:
            raise TerminationError("종료 사유가 올바르지 않습니다.")
        token = uuid4()
        if not self._claim(owner, job, reason, token):
            return "BUSY"
        row = None
        try:
            row = self._snapshot(job, owner, token)
            runtime_id = self.runtime.runtime_identity()
            if not row["oci_runtime_id"] or row["oci_runtime_id"] != runtime_id:
                raise IsolationError("런타임이 일치하지 않습니다.")
            container = row["oci_container_id"]
            if row["oci_deleted_at"] is None:
                state = self.runtime.inspect(container, job)
                if state["image_id"] != row["oci_image_id"]:
                    raise IsolationError("이미지가 일치하지 않습니다.")
                if state["running"]:
                    self._snapshot(job, owner, token)
                    # SIGTERM, then the runtime's SIGKILL after the grace period; a failed
                    # stop falls through to an explicit kill, and the final state is re-read.
                    try:
                        self.runtime.stop(container, job, 2)
                    except IsolationError:
                        pass
                    state = self.runtime.inspect(container, job)
                    if state["running"]:
                        try:
                            self.runtime.kill(container, job)
                        except IsolationError:
                            pass
                        state = self.runtime.inspect(container, job)
                # "created" never ran, so it holds no process; it is deleted below.
                if state["running"] or state["status"] not in {"exited", "dead", "created"}:
                    raise IsolationError("OCI 실행 종료를 확인할 수 없습니다.")
                self._write(
                    job,
                    token,
                    oci_runtime_id=runtime_id,
                    oci_exit_code=state["exit_code"],
                    oci_exit_verified_at=datetime.now(timezone.utc),
                )
                state = self.runtime.inspect(container, job)
                if state["running"] or state["image_id"] != row["oci_image_id"]:
                    raise IsolationError("OCI 실행 소유권을 확인할 수 없습니다.")
                self._snapshot(job, owner, token)
                self.runtime.remove(container, job)
                if self.runtime.exists(container, job):
                    raise IsolationError("OCI 실행 삭제를 확인할 수 없습니다.")
                self._write(job, token, oci_deleted_at=datetime.now(timezone.utc))
            elif row["oci_exit_verified_at"] is None:
                # Gone without stored exit evidence: absence alone proves nothing.
                raise IsolationError("OCI 종료 증거가 없습니다.")
            self._complete(owner, job, token, reason)
            return "TERMINATED"
        except RuntimeUnavailable:
            # Nothing was learned about the container: leave state and slot untouched. The cleanup
            # token simply expires and a later poll retries; no UNKNOWN, no refund, no release.
            raise TerminationError("OCI 런타임에 연결할 수 없어 나중에 다시 시도합니다.") from None
        except IsolationError:
            if row is not None:
                quarantine(self.factory, str(job), str(owner), row["lease_owner"], row["fence"])
            raise TerminationError("OCI 종료 또는 삭제를 확인할 수 없습니다.") from None
