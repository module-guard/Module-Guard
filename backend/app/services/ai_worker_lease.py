"""Database-clock leases for AI jobs; expiry never grants permission to rerun."""

import hashlib
import re
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, case, cast, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.ai.storage import RunStore, runs
from app.models.ai_budget import AIBudgetAccount, AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob


class LeaseError(Exception):
    pass


def _now(session):
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        return cast(func.strftime("%s", "now"), BigInteger)
    if dialect == "postgresql":
        return cast(func.floor(func.extract("epoch", func.clock_timestamp())), BigInteger)
    raise LeaseError("지원하지 않는 데이터베이스입니다.")


def lease_condition(
    session, job_id: UUID, worker_id: UUID, token: UUID, owner_id: UUID, reservation_id: UUID
):
    """Predicate usable inside a mutation transaction for fencing."""
    return exists(
        select(AIWorkerJob.id).where(
            AIWorkerJob.id == str(job_id),
            AIWorkerJob.status == "RUNNING",
            AIWorkerJob.owner_id == str(owner_id),
            AIWorkerJob.reservation_id == str(reservation_id),
            AIWorkerJob.lease_owner == str(worker_id),
            AIWorkerJob.fence == str(token),
            AIWorkerJob.lease_until > _now(session),
            AIWorkerJob.cancel_requested.is_(False),
        )
    )


class AILeaseStore:
    def __init__(self, session_factory):
        self.factory = session_factory

    def enqueue(self, owner_id: UUID, run_id: UUID, reservation_id: UUID) -> UUID:
        job_id = uuid4()
        try:
            with self.factory.begin() as session:
                found = session.execute(
                    select(runs.c.id)
                    .join(AIBudgetReservation, AIBudgetReservation.run_id == runs.c.id)
                    .where(
                        runs.c.id == str(run_id),
                        runs.c.owner_id == str(owner_id),
                        runs.c.status == "RUNNING",
                        AIBudgetReservation.id == str(reservation_id),
                        AIBudgetReservation.owner_id == str(owner_id),
                        AIBudgetReservation.status == "RESERVED",
                        AIBudgetReservation.dispatch_state == "NOT_SENT",
                    )
                ).first()
                if found is None:
                    raise LeaseError("작업에 연결할 예약을 확인할 수 없습니다.")
                session.add(
                    AIWorkerJob(
                        id=str(job_id),
                        run_id=str(run_id),
                        reservation_id=str(reservation_id),
                        owner_id=str(owner_id),
                        status="QUEUED",
                        cancel_requested=False,
                    )
                )
                session.flush()
        except IntegrityError:
            raise LeaseError("이미 등록된 작업입니다.") from None
        return job_id

    def designate_test_oci(self, owner_id, job_id):
        """Explicitly mark a job as OCI-launched; a plain Worker can then never claim it."""
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.owner_id == str(owner_id),
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.oci_phase.is_(None),
                    AIWorkerJob.oci_container_id.is_(None),
                    exists(
                        select(runs.c.id).where(
                            runs.c.id == AIWorkerJob.run_id,
                            runs.c.owner_id == str(owner_id),
                            runs.c.provider == "test-fake",
                        )
                    ),
                )
                .values(oci_phase="PENDING")
            )
            if changed.rowcount != 1:
                raise LeaseError("OCI 실행 대상으로 지정할 수 없습니다.")

    def begin_test_oci_intent(
        self,
        owner_id,
        job_id,
        supervisor_id,
        image_id,
        runtime_id,
        *,
        intent_seconds=60,
        image_digest=None,
        provider="test-fake",
    ) -> UUID:
        """Record the launch intent BEFORE `docker create`; the nonce becomes a container label.

        The intent expires after `intent_seconds`; only then may a Supervisor treat a container
        carrying this nonce as an orphan, so a live launcher always has time to register.
        """
        if provider not in {"test-fake", "azure"}:
            raise LeaseError("OCI 공급자가 올바르지 않습니다.")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) or not re.fullmatch(
            r"[0-9a-f]{64}", runtime_id
        ):
            raise LeaseError("OCI 식별 정보가 올바르지 않습니다.")
        if type(intent_seconds) is not int or not 1 <= intent_seconds <= 3600:
            raise LeaseError("OCI 실행 의도 시간이 올바르지 않습니다.")
        nonce = uuid4()
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.owner_id == str(owner_id),
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    or_(AIWorkerJob.oci_phase.is_(None), AIWorkerJob.oci_phase == "PENDING"),
                    AIWorkerJob.oci_container_id.is_(None),
                    exists(
                        select(runs.c.id).where(
                            runs.c.id == AIWorkerJob.run_id,
                            runs.c.owner_id == str(owner_id),
                            runs.c.provider == provider,
                        )
                    ),
                    exists(
                        select(AIBudgetReservation.id).where(
                            AIBudgetReservation.id == AIWorkerJob.reservation_id,
                            AIBudgetReservation.status == "RESERVED",
                            AIBudgetReservation.dispatch_state == "NOT_SENT",
                        )
                    ),
                )
                .values(
                    oci_phase="INTENT",
                    oci_nonce=str(nonce),
                    oci_test_owner=str(supervisor_id),
                    oci_image_id=image_id,
                    oci_image_digest=image_digest,
                    oci_runtime_id=runtime_id,
                    oci_deadline=_now(session) + intent_seconds,
                )
            )
            if changed.rowcount != 1:
                raise LeaseError("OCI 실행 의도를 기록할 수 없습니다.")
        return nonce

    def register_test_oci(
        self,
        owner_id,
        job_id,
        container_id,
        supervisor_id,
        image_id,
        *,
        runtime_id=None,
        nonce=None,
        start_hash=None,
        provider="test-fake",
    ):
        """Record a test container before approval; caller verifies runtime labels.

        With `nonce` the job must hold the matching, still-unadopted intent (so a Supervisor
        that adopted the container as an orphan makes this registration fail). Without it the
        job must have no intent at all.
        """
        if provider not in {"test-fake", "azure"}:
            raise LeaseError("OCI 공급자가 올바르지 않습니다.")
        if not re.fullmatch(r"[0-9a-f]{64}", container_id) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", image_id
        ):
            raise LeaseError("OCI 식별 정보가 올바르지 않습니다.")
        if runtime_id is not None and not re.fullmatch(r"[0-9a-f]{64}", runtime_id):
            raise LeaseError("OCI 런타임 식별 정보가 올바르지 않습니다.")
        if nonce is not None and not re.fullmatch(r"[0-9a-f]{64}", start_hash or ""):
            raise LeaseError("Worker 시작 비밀의 해시가 필요합니다.")
        with self.factory.begin() as session:
            gate = (
                [
                    AIWorkerJob.oci_phase == "INTENT",
                    AIWorkerJob.oci_nonce == str(nonce),
                    AIWorkerJob.oci_test_owner == str(supervisor_id),
                    AIWorkerJob.oci_image_id == image_id,
                ]
                if nonce is not None
                else [AIWorkerJob.oci_phase.is_(None)]
            )
            values = dict(
                oci_container_id=container_id,
                oci_test_owner=str(supervisor_id),
                oci_image_id=image_id,
                oci_phase="REGISTERED",
            )
            if nonce is None:
                values["oci_runtime_id"] = runtime_id
            else:
                values["oci_start_hash"] = start_hash
                if runtime_id is not None:
                    gate.append(AIWorkerJob.oci_runtime_id == runtime_id)
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.owner_id == str(owner_id),
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.oci_container_id.is_(None),
                    *gate,
                    exists(
                        select(runs.c.id).where(
                            runs.c.id == AIWorkerJob.run_id,
                            runs.c.owner_id == str(owner_id),
                            runs.c.provider == provider,
                        )
                    ),
                )
                .values(**values)
            )
            if changed.rowcount != 1:
                raise LeaseError("OCI 테스트 작업을 등록할 수 없습니다.")

    def approve_test_oci(
        self, owner_id, job_id, container_id, supervisor_id, *, timeout_seconds=900
    ):
        """Approval stamps the DB-clock deadline the Supervisor enforces."""
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86400:
            raise LeaseError("OCI 실행 제한 시간이 올바르지 않습니다.")
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.owner_id == str(owner_id),
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.oci_container_id == container_id,
                    AIWorkerJob.oci_test_owner == str(supervisor_id),
                    AIWorkerJob.oci_phase == "REGISTERED",
                    AIWorkerJob.oci_nonce.is_(None),  # intent jobs are approved by the broker only
                )
                .values(oci_phase="APPROVED", oci_deadline=_now(session) + timeout_seconds)
            )
            if changed.rowcount != 1:
                raise LeaseError("OCI 테스트 작업을 승인할 수 없습니다.")

    def approve_attested(
        self, owner_id, job_id, *, container_id, supervisor_id, nonce, image_id, start_hash,
        timeout_seconds,
    ):  # fmt: skip
        """Approve only what the broker itself just verified against the runtime.

        Every identity field must equal the registered row, including the start-secret hash that
        the broker re-derived from the container's own environment.
        """
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86400:
            raise LeaseError("OCI 실행 제한 시간이 올바르지 않습니다.")
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.owner_id == str(owner_id),
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.oci_phase == "REGISTERED",
                    AIWorkerJob.oci_container_id == container_id,
                    AIWorkerJob.oci_test_owner == str(supervisor_id),
                    AIWorkerJob.oci_nonce == str(nonce),
                    AIWorkerJob.oci_image_id == image_id,
                    AIWorkerJob.oci_start_hash == start_hash,
                )
                .values(oci_phase="APPROVED", oci_deadline=_now(session) + timeout_seconds)
            )
            if changed.rowcount != 1:
                raise LeaseError("OCI 테스트 작업을 승인할 수 없습니다.")

    def claim(
        self, job_id: UUID, worker_id: UUID, ttl: int = 30, *, test_oci: bool = False
    ) -> UUID:
        if type(ttl) is not int or not 1 <= ttl <= 300:
            raise LeaseError("lease 시간이 올바르지 않습니다.")
        token = uuid4()
        with self.factory.begin() as session:
            claimed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.oci_phase == "APPROVED"
                    if test_oci
                    else AIWorkerJob.oci_phase.is_(None),
                    # A job launched through an intent can only be claimed with its start secret.
                    AIWorkerJob.oci_nonce.is_(None),
                    exists(
                        select(AIBudgetReservation.id).where(
                            AIBudgetReservation.id == AIWorkerJob.reservation_id,
                            AIBudgetReservation.owner_id == AIWorkerJob.owner_id,
                            AIBudgetReservation.status == "RESERVED",
                            AIBudgetReservation.dispatch_state == "NOT_SENT",
                        )
                    ),
                )
                .values(
                    status="RUNNING",
                    lease_owner=str(worker_id),
                    fence=str(token),
                    lease_until=_now(session) + ttl,
                )
            )
            if claimed.rowcount != 1:
                raise LeaseError("선점할 수 없는 작업입니다.")
        return token

    def claim_attested(
        self, job_id: UUID, worker_id: UUID, *, secret: str, nonce: UUID, container_prefix: str,
        ttl: int = 30,
    ) -> UUID:  # fmt: skip
        """Claim bound to this container: one-time secret + nonce + the runtime-assigned hostname.

        The container ID is never taken from the Worker's environment: the Worker presents the
        hostname the runtime gave its UTS namespace (the first 12 hex digits of its container ID),
        and the registered full ID must start with it. The secret's stored hash is cleared in the
        same statement, so it works exactly once and for exactly this job.
        """
        if type(ttl) is not int or not 1 <= ttl <= 300:
            raise LeaseError("lease 시간이 올바르지 않습니다.")
        if not re.fullmatch(r"[0-9a-f]{64}", secret or "") or not re.fullmatch(
            r"[0-9a-f]{12}", container_prefix or ""
        ):
            raise LeaseError("Worker 신원 정보가 올바르지 않습니다.")
        digest = hashlib.sha256(secret.encode()).hexdigest()
        token = uuid4()
        with self.factory.begin() as session:
            claimed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.oci_phase == "APPROVED",
                    AIWorkerJob.oci_nonce == str(nonce),
                    AIWorkerJob.oci_start_hash == digest,
                    AIWorkerJob.oci_container_id.like(container_prefix + "%"),
                    exists(
                        select(AIBudgetReservation.id).where(
                            AIBudgetReservation.id == AIWorkerJob.reservation_id,
                            AIBudgetReservation.owner_id == AIWorkerJob.owner_id,
                            AIBudgetReservation.status == "RESERVED",
                            AIBudgetReservation.dispatch_state == "NOT_SENT",
                        )
                    ),
                )
                .values(
                    status="RUNNING",
                    lease_owner=str(worker_id),
                    fence=str(token),
                    lease_until=_now(session) + ttl,
                    oci_start_hash=None,
                )
            )
            if claimed.rowcount != 1:
                raise LeaseError("Worker 신원을 확인할 수 없습니다.")
        return token

    def register_process(self, job_id, worker_id, token, supervisor_id, identity):
        """Register before any model dispatch, conditional on the active fence."""
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.lease_owner == str(worker_id),
                    AIWorkerJob.fence == str(token),
                    AIWorkerJob.lease_until > _now(session),
                    AIWorkerJob.cancel_requested.is_(False),
                    AIWorkerJob.process_pid.is_(None),
                )
                .values(
                    supervisor_id=str(supervisor_id),
                    process_host=identity.host,
                    process_boot=identity.boot,
                    process_pid=identity.pid,
                    process_start=identity.start,
                    process_heartbeat=_now(session),
                )
            )
            if changed.rowcount != 1:
                raise LeaseError("프로세스 식별 정보를 등록할 수 없습니다.")

    def heartbeat(self, job_id: UUID, worker_id: UUID, token: UUID, ttl: int = 30):
        if type(ttl) is not int or not 1 <= ttl <= 300:
            raise LeaseError("lease 시간이 올바르지 않습니다.")
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.lease_owner == str(worker_id),
                    AIWorkerJob.fence == str(token),
                    AIWorkerJob.lease_until > _now(session),
                    AIWorkerJob.cancel_requested.is_(False),
                )
                .values(lease_until=_now(session) + ttl, process_heartbeat=_now(session))
            )
            if changed.rowcount != 1:
                raise LeaseError("유효한 lease가 아닙니다.")

    def finish(self, job_id: UUID, worker_id: UUID, token: UUID):
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.lease_owner == str(worker_id),
                    AIWorkerJob.fence == str(token),
                    AIWorkerJob.lease_until > _now(session),
                    AIWorkerJob.cancel_requested.is_(False),
                    exists(
                        select(AIBudgetReservation.id).where(
                            AIBudgetReservation.id == AIWorkerJob.reservation_id,
                            AIBudgetReservation.status == "SETTLED",
                        )
                    ),
                    exists(
                        select(runs.c.id).where(
                            runs.c.id == AIWorkerJob.run_id,
                            runs.c.owner_id == AIWorkerJob.owner_id,
                            runs.c.status == "COMPLETED",
                        )
                    ),
                )
                .values(status="COMPLETED")
            )
            if changed.rowcount != 1:
                raise LeaseError("만료되거나 취소된 작업입니다.")

    def finish_result(
        self, job_id: UUID, worker_id: UUID, token: UUID, report: dict, duration_ms: int
    ):
        """Fence, settle confirmed usage, and save result in one transaction."""
        from app.services.ai_budget import booked_price

        if type(duration_ms) is not int or duration_ms < 0:
            raise LeaseError("실행 시간이 올바르지 않습니다.")
        with self.factory.begin() as session:
            # Claim the job row first. This is also the fencing check and prevents
            # cancellation or another finalizer from racing this transaction.
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.status == "RUNNING",
                    AIWorkerJob.lease_owner == str(worker_id),
                    AIWorkerJob.fence == str(token),
                    AIWorkerJob.lease_until > _now(session),
                    AIWorkerJob.cancel_requested.is_(False),
                    or_(
                        AIWorkerJob.oci_container_id.is_(None), AIWorkerJob.oci_phase == "APPROVED"
                    ),
                )
                .values(
                    status=case(
                        (AIWorkerJob.oci_container_id.is_not(None), "RUNNING"), else_="COMPLETED"
                    )
                )
            )
            if changed.rowcount != 1:
                raise LeaseError("만료되거나 취소된 작업입니다.")
            job = session.get(AIWorkerJob, str(job_id))
            reservation = session.scalar(
                select(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == job.reservation_id,
                    AIBudgetReservation.owner_id == job.owner_id,
                    AIBudgetReservation.run_id == job.run_id,
                    AIBudgetReservation.status == "RESERVED",
                    AIBudgetReservation.dispatch_state == "MAYBE_SENT",
                )
                .with_for_update()
            )
            if (
                reservation is None
                or reservation.input_used is None
                or reservation.output_used is None
            ):
                raise LeaseError("확인된 사용량이 없습니다.")
            price = booked_price(reservation.model, reservation.price_version)
            if price is None:
                raise LeaseError("예약 가격을 확인할 수 없습니다.")
            if report.get("total_tokens") != reservation.input_used + reservation.output_used:
                raise LeaseError("보고서 사용량이 일치하지 않습니다.")
            charge = (
                reservation.input_used * price.input_rate
                + reservation.output_used * price.output_rate
                + 99
            ) // 100
            if charge > reservation.reserved_amount:
                raise LeaseError("예약 금액을 초과했습니다.")
            account = session.execute(
                update(AIBudgetAccount)
                .where(
                    AIBudgetAccount.owner_id == job.owner_id,
                    AIBudgetAccount.active > 0,
                    AIBudgetAccount.reserved >= reservation.reserved_amount,
                )
                .values(
                    active=AIBudgetAccount.active - (0 if job.oci_container_id else 1),
                    reserved=AIBudgetAccount.reserved - reservation.reserved_amount,
                    spent=AIBudgetAccount.spent + charge,
                )
            )
            if account.rowcount != 1:
                raise LeaseError("예산 원장이 일치하지 않습니다.")
            reservation.status = "SETTLED"
            reservation.settled_amount = charge
            if job.oci_container_id:
                job.oci_phase = "RESULT_SAVED"
            if job.oci_container_id:
                saved = session.execute(
                    update(runs)
                    .where(
                        runs.c.id == job.run_id,
                        runs.c.owner_id == job.owner_id,
                        runs.c.status == "RUNNING",
                    )
                    .values(
                        report=report, total_tokens=report["total_tokens"], duration_ms=duration_ms
                    )
                )
                if saved.rowcount != 1:
                    raise LeaseError("분석 보고서를 저장할 수 없습니다.")
            elif not RunStore(session).complete(
                UUID(job.owner_id), UUID(job.run_id), report, duration_ms
            ):
                raise LeaseError("분석 작업을 완료할 수 없습니다.")

    def request_cancel(self, owner_id: UUID, job_id: UUID):
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIWorkerJob)
                .where(
                    AIWorkerJob.id == str(job_id),
                    AIWorkerJob.owner_id == str(owner_id),
                    AIWorkerJob.status.in_(["QUEUED", "RUNNING"]),
                )
                .values(cancel_requested=True)
            )
            if changed.rowcount != 1:
                raise LeaseError("취소할 수 없는 작업입니다.")

    def reconcile_terminated(self, job_id: UUID, worker_id: UUID, *, token: UUID | None = None):
        """Compatibility alias: leader reaping alone cannot prove tree termination."""
        self.quarantine_unconfirmed(job_id, worker_id, token=token)

    def quarantine_unconfirmed(self, job_id: UUID, worker_id: UUID, *, token: UUID | None = None):
        """Fence a stopped leader without assuming its process tree has terminated."""
        self._quarantine(job_id, worker_id=worker_id, token=token)

    def mark_expired_unknown(self, job_id: UUID):
        """Fence an expired lease without assuming process termination."""
        self._quarantine(job_id)

    def _quarantine(self, job_id: UUID, worker_id: UUID | None = None, token: UUID | None = None):
        with self.factory.begin() as session:
            predicates = [AIWorkerJob.id == str(job_id), AIWorkerJob.status == "RUNNING"]
            if worker_id is None:
                predicates.append(AIWorkerJob.lease_until <= _now(session))
            else:
                predicates.append(AIWorkerJob.lease_owner == str(worker_id))
                if token is not None:
                    predicates.append(AIWorkerJob.fence == str(token))
            changed = session.execute(
                update(AIWorkerJob).where(*predicates).values(status="UNKNOWN")
            )
            if changed.rowcount != 1:
                raise LeaseError("격리할 수 없는 작업입니다.")
            job = session.get(AIWorkerJob, str(job_id))
            reservation = session.scalar(
                select(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == job.reservation_id,
                    AIBudgetReservation.owner_id == job.owner_id,
                    AIBudgetReservation.status.in_(["RESERVED", "SETTLED"]),
                )
                .with_for_update()
            )
            if reservation is None:
                raise LeaseError("예약을 확인할 수 없습니다.")
            if reservation.status == "SETTLED" and not (
                job.oci_container_id and job.oci_phase == "RESULT_SAVED"
            ):
                raise LeaseError("OCI 분석 결과를 확인할 수 없습니다.")
            if reservation.status == "RESERVED" and reservation.dispatch_state == "MAYBE_SENT":
                result = session.execute(
                    update(AIBudgetAccount)
                    .where(
                        AIBudgetAccount.owner_id == job.owner_id,
                        AIBudgetAccount.reserved >= reservation.reserved_amount,
                        AIBudgetAccount.active > 0,
                    )
                    .values(
                        reserved=AIBudgetAccount.reserved - reservation.reserved_amount,
                        spent=AIBudgetAccount.spent + reservation.reserved_amount,
                    )
                )
                if result.rowcount != 1:
                    raise LeaseError("예산 원장이 일치하지 않습니다.")
                reservation.status = "UNKNOWN"
                reservation.settled_amount = reservation.reserved_amount
            run = session.execute(
                update(runs)
                .where(
                    runs.c.id == job.run_id,
                    runs.c.owner_id == job.owner_id,
                    runs.c.status == "RUNNING",
                )
                .values(
                    status="UNKNOWN",
                    error_code="LEASE_EXPIRED" if worker_id is None else "PROCESS_TREE_UNCONFIRMED",
                    finished_at=datetime.now(timezone.utc),
                )
            )
            if run.rowcount != 1:
                raise LeaseError("분석 작업 상태가 일치하지 않습니다.")

    def get(self, owner_id: UUID, job_id: UUID):
        with self.factory() as session:
            job = session.scalar(
                select(AIWorkerJob).where(
                    AIWorkerJob.id == str(job_id), AIWorkerJob.owner_id == str(owner_id)
                )
            )
            if job is None:
                raise LeaseError("작업을 찾을 수 없습니다.")
            return {
                "id": job.id,
                "status": job.status,
                "cancel_requested": job.cancel_requested,
                "lease_until": job.lease_until,
            }
