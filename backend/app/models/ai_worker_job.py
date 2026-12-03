"""Durable AI worker lease record; no automatic reclamation on expiry."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AIWorkerJob(Base):
    __tablename__ = "ai_worker_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED','RUNNING','COMPLETED','UNKNOWN','CANCELLED')",
            name="ck_ai_worker_job_status",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("ai_analysis_runs.id"), unique=True, nullable=False
    )
    reservation_id: Mapped[str] = mapped_column(
        ForeignKey("ai_budget_reservations.id"), unique=True, nullable=False
    )
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(36))
    fence: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int | None] = mapped_column(BigInteger)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    supervisor_id: Mapped[str | None] = mapped_column(String(36))
    process_host: Mapped[str | None] = mapped_column(String(64))
    process_boot: Mapped[str | None] = mapped_column(String(36))
    process_pid: Mapped[int | None] = mapped_column(BigInteger)
    process_start: Mapped[int | None] = mapped_column(BigInteger)
    process_heartbeat: Mapped[int | None] = mapped_column(BigInteger)

    oci_container_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    oci_test_owner: Mapped[str | None] = mapped_column(String(36))
    oci_image_id: Mapped[str | None] = mapped_column(String(71))
    oci_phase: Mapped[str | None] = mapped_column(String(16))

    oci_runtime_id: Mapped[str | None] = mapped_column(String(64))
    oci_exit_code: Mapped[int | None] = mapped_column(Integer)
    oci_exit_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    oci_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    oci_slot_released: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    oci_cleanup_token: Mapped[str | None] = mapped_column(String(36))
    oci_cleanup_until: Mapped[int | None] = mapped_column(BigInteger)
    oci_cleanup_result: Mapped[str | None] = mapped_column(String(24))
    oci_deadline: Mapped[int | None] = mapped_column(BigInteger)
    oci_nonce: Mapped[str | None] = mapped_column(String(36), unique=True, index=True)
    oci_start_hash: Mapped[str | None] = mapped_column(String(64))
    # Registry MANIFEST digest the image was approved by (oci_image_id is the LOCAL content ID).
    oci_image_digest: Mapped[str | None] = mapped_column(String(71))
