"""Test-only OCI finalizer. Never mount the Docker socket into the API server."""

import time
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update

from app.ai.storage import runs
from app.models.ai_budget import AIBudgetAccount, AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_test_isolation import IsolationError, RuntimeUnavailable
from app.services.ai_worker_lease import _now


class FinalizerError(Exception):
    pass


class OCIProbeFinalizer:
    """Fenced test-only cleanup; no DB transaction spans runtime operations."""

    def __init__(self, factory, runtime):
        self.factory = factory
        self.runtime = runtime

    def _claim(self, owner, job, worker, fence, token):
        with self.factory.begin() as session:
            row = session.get(AIWorkerJob, str(job))
            if (
                row is None
                or row.owner_id != str(owner)
                or row.oci_test_owner != self.runtime.owner
            ):
                raise FinalizerError("OCI 작업의 소유권을 확인할 수 없습니다.")
            if row.lease_owner != str(worker) or row.fence != str(fence):
                raise FinalizerError("OCI 작업의 fencing 정보를 확인할 수 없습니다.")
            if row.status == "COMPLETED" and row.oci_slot_released:
                return "COMPLETED"
            if row.status != "RUNNING" or row.oci_phase != "RESULT_SAVED":
                raise FinalizerError("OCI 작업을 정리할 수 없는 상태입니다.")
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.owner_id == str(owner),
                    AIWorkerJob.lease_owner == str(worker),
                    AIWorkerJob.fence == str(fence),
                    AIWorkerJob.oci_test_owner == self.runtime.owner,
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.oci_phase == "RESULT_SAVED",
                    AIWorkerJob.oci_slot_released.is_(False),
                    select(AIBudgetReservation.id)
                    .where(
                        AIBudgetReservation.id == AIWorkerJob.reservation_id,
                        AIBudgetReservation.owner_id == str(owner),
                        AIBudgetReservation.status == "SETTLED",
                    )
                    .exists(),
                    select(runs.c.id)
                    .where(
                        runs.c.id == AIWorkerJob.run_id,
                        runs.c.owner_id == str(owner),
                        runs.c.status == "RUNNING",
                        runs.c.report.is_not(None),
                    )
                    .exists(),
                    or_(
                        AIWorkerJob.oci_cleanup_token.is_(None),
                        AIWorkerJob.oci_cleanup_until <= _now(session),
                    ),
                )
                .values(
                    lease_until=0,
                    oci_cleanup_token=str(token),
                    oci_cleanup_until=_now(session) + 90,
                    oci_cleanup_result="IN_PROGRESS",
                )
            )
            return "CLAIMED" if changed.rowcount == 1 else "BUSY"

    def _snapshot(self, job, token, owner, worker, fence):
        with self.factory() as session:
            row = session.scalar(
                select(AIWorkerJob).where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.owner_id == str(owner),
                    AIWorkerJob.lease_owner == str(worker),
                    AIWorkerJob.fence == str(fence),
                    AIWorkerJob.oci_test_owner == self.runtime.owner,
                    AIWorkerJob.oci_cleanup_token == str(token),
                    AIWorkerJob.oci_cleanup_until > _now(session),
                    AIWorkerJob.status == "RUNNING",
                )
            )
            if row is None:
                raise FinalizerError("OCI 정리 권한이 만료됐습니다.")
            return {
                k: getattr(row, k)
                for k in (
                    "oci_container_id",
                    "oci_image_id",
                    "oci_runtime_id",
                    "oci_deleted_at",
                    "oci_exit_verified_at",
                    "oci_exit_code",
                    "run_id",
                    "reservation_id",
                )
            }

    def _write(self, job, token, **values):
        with self.factory.begin() as session:
            result = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.oci_phase == "RESULT_SAVED",
                    AIWorkerJob.oci_cleanup_token == str(token),
                    AIWorkerJob.oci_cleanup_until > _now(session),
                )
                .values(**values, oci_cleanup_until=_now(session) + 90)
            )
            if result.rowcount != 1:
                raise FinalizerError("OCI 정리 권한이 만료됐습니다.")

    def _unknown(self, owner, job, token):
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.owner_id == str(owner),
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.oci_phase == "RESULT_SAVED",
                    AIWorkerJob.oci_cleanup_token == str(token),
                    AIWorkerJob.oci_cleanup_until > _now(session),
                )
                .values(
                    status="UNKNOWN",
                    oci_cleanup_token=None,
                    oci_cleanup_until=None,
                    oci_cleanup_result="UNCONFIRMED",
                )
            )
            if changed.rowcount == 1:
                row = session.get(AIWorkerJob, str(job))
                result = session.execute(
                    update(runs)
                    .where(
                        runs.c.id == row.run_id,
                        runs.c.owner_id == str(owner),
                        runs.c.status == "RUNNING",
                    )
                    .values(
                        status="UNKNOWN",
                        error_code="OCI_EXIT_UNCONFIRMED",
                        finished_at=datetime.now(timezone.utc),
                    )
                )
                if result.rowcount != 1:
                    raise FinalizerError("분석 상태를 확인할 수 없습니다.")

    def _complete(self, owner, job, worker, fence, token):
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job),
                    AIWorkerJob.owner_id == str(owner),
                    AIWorkerJob.lease_owner == str(worker),
                    AIWorkerJob.fence == str(fence),
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.oci_phase == "RESULT_SAVED",
                    AIWorkerJob.oci_slot_released.is_(False),
                    AIWorkerJob.oci_exit_verified_at.is_not(None),
                    AIWorkerJob.oci_deleted_at.is_not(None),
                    AIWorkerJob.oci_cleanup_token == str(token),
                    AIWorkerJob.oci_cleanup_until > _now(session),
                )
                .values(
                    status="COMPLETED",
                    oci_phase="COMPLETED",
                    oci_slot_released=True,
                    oci_cleanup_result="COMPLETED",
                    oci_cleanup_token=None,
                    oci_cleanup_until=None,
                )
            )
            if changed.rowcount != 1:
                raise FinalizerError("OCI 작업을 완료할 수 없습니다.")
            row = session.get(AIWorkerJob, str(job))
            reservation = session.scalar(
                select(AIBudgetReservation).where(
                    AIBudgetReservation.id == row.reservation_id,
                    AIBudgetReservation.owner_id == str(owner),
                    AIBudgetReservation.status == "SETTLED",
                )
            )
            if reservation is None:
                raise FinalizerError("확인된 금액 정산이 없습니다.")
            account = session.execute(
                update(AIBudgetAccount)
                .where(
                    AIBudgetAccount.owner_id == str(owner),
                    AIBudgetAccount.active > 0,
                )
                .values(active=AIBudgetAccount.active - 1)
            )
            completed = session.execute(
                update(runs)
                .where(
                    runs.c.id == row.run_id,
                    runs.c.owner_id == str(owner),
                    runs.c.status == "RUNNING",
                    runs.c.report.is_not(None),
                )
                .values(status="COMPLETED", finished_at=datetime.now(timezone.utc))
            )
            if account.rowcount != 1 or completed.rowcount != 1:
                raise FinalizerError("슬롯 또는 분석 상태가 일치하지 않습니다.")

    def finalize(self, owner: UUID, job: UUID, worker: UUID, fence: UUID):
        token = uuid4()
        deadline = time.monotonic() + 20
        while True:
            state = self._claim(owner, job, worker, fence, token)
            if state == "COMPLETED":
                return state
            if state == "CLAIMED":
                break
            if time.monotonic() >= deadline:
                raise FinalizerError("OCI 정리 작업이 진행 중이거나 완료할 수 없습니다.")
            time.sleep(0.1)
        try:
            row = self._snapshot(job, token, owner, worker, fence)
            runtime_id = self.runtime.runtime_identity()
            if not row["oci_runtime_id"] or row["oci_runtime_id"] != runtime_id:
                raise IsolationError("런타임이 일치하지 않습니다.")
            container = row["oci_container_id"]
            if row["oci_deleted_at"] is None:
                state = self.runtime.inspect(container, job)
                if state["image_id"] != row["oci_image_id"]:
                    raise IsolationError("이미지가 일치하지 않습니다.")
                if state["running"]:
                    self._snapshot(job, token, owner, worker, fence)
                    self.runtime.stop(container, job, 2)
                    state = self.runtime.inspect(container, job)
                if state["running"] or state["status"] not in {"exited", "dead"}:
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
                self._snapshot(job, token, owner, worker, fence)
                self.runtime.remove(container, job)
                if self.runtime.exists(container, job):
                    raise IsolationError("OCI 실행 삭제를 확인할 수 없습니다.")
                self._write(job, token, oci_deleted_at=datetime.now(timezone.utc))
            elif row["oci_exit_verified_at"] is None:
                raise IsolationError("OCI 종료 증거가 없습니다.")
            self._complete(owner, job, worker, fence, token)
            return "COMPLETED"
        except RuntimeUnavailable:
            raise FinalizerError("OCI 런타임에 연결할 수 없어 나중에 다시 시도합니다.") from None
        except IsolationError:
            self._unknown(owner, job, token)
            raise FinalizerError("OCI 종료 또는 삭제를 확인할 수 없습니다.") from None
