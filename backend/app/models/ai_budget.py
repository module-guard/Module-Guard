"""Persistent AI budget ledger. Amounts are integer micro-USD."""

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AIBudgetAccount(Base):
    __tablename__ = "ai_budget_accounts"
    __table_args__ = (
        CheckConstraint(
            "budget_limit >= 0 AND reserved >= 0 AND spent >= 0", name="ck_ai_budget_amounts"
        ),
        CheckConstraint(
            "request_limit >= 0 AND request_count >= 0 AND active_limit > 0 AND active >= 0",
            name="ck_ai_budget_counts",
        ),
        CheckConstraint(
            "spent + reserved <= budget_limit AND active <= active_limit AND request_count <= request_limit",
            name="ck_ai_budget_limits",
        ),
    )
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    budget_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    spent: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    request_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AIBudgetReservation(Base):
    __tablename__ = "ai_budget_reservations"
    __table_args__ = (
        UniqueConstraint("owner_id", "request_key", name="uq_ai_budget_request"),
        CheckConstraint(
            "reserved_amount > 0 AND settled_amount >= 0 AND settled_amount <= reserved_amount",
            name="ck_ai_reservation_amount",
        ),
        CheckConstraint("input_limit > 0 AND output_limit > 0", name="ck_ai_reservation_tokens"),
        CheckConstraint(
            "status IN ('RESERVED','SETTLED','UNKNOWN','UNKNOWN_CLOSED','RELEASED')",
            name="ck_ai_reservation_status",
        ),
        CheckConstraint(
            "dispatch_state IN ('NOT_SENT','MAYBE_SENT')", name="ck_ai_reservation_dispatch"
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("ai_budget_accounts.owner_id"), nullable=False, index=True
    )
    run_id: Mapped[str] = mapped_column(
        ForeignKey("ai_analysis_runs.id"), nullable=False, unique=True
    )
    request_key: Mapped[str] = mapped_column(String(128), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    price_version: Mapped[str] = mapped_column(String(64), nullable=False)
    input_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    output_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    reserved_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    settled_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    input_used: Mapped[int | None] = mapped_column(Integer)
    output_used: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    dispatch_state: Mapped[str] = mapped_column(String(16), nullable=False)
