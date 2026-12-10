"""Transactional reservation ledger; no provider or network calls are made here.

Budgets are estimates in micro-USD, not an absolute guarantee of provider billing.
The caller must enforce aggregate token limits and truthfully report whether a
request was definitely not sent; an ambiguous request must be settled UNKNOWN.
"""

import os
from dataclasses import dataclass
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import exists, func, select, update
from sqlalchemy.exc import IntegrityError

from app.ai.storage import runs
from app.models.ai_budget import AIBudgetAccount, AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob


class BudgetError(Exception):
    pass


@dataclass(frozen=True)
class Price:
    # In hundredths of a micro-USD per token; excludes caching discounts.
    input_rate: int
    output_rate: int
    max_input: int
    max_output: int
    version: str
    expires: date


# https://developers.openai.com/api/docs/models/gpt-5-mini
# Snapshot sunset date: https://developers.openai.com/api/docs/deprecations
PRICES = {
    "gpt-5-mini-2025-08-07": Price(
        25, 200, 400000, 128000, "openai-standard-2026-11-19", date(2026, 12, 10)
    )
}


# Azure Retail Prices API: Korea Central, gpt-oss-120B Global Standard, effective 2026-03-01.
# This fixed review deadline is conservative; it does not claim the price expires on that date.
AZURE_PROFILE = "koreacentral-global-standard-2026-03-01"
AZURE_PRICE = Price(15, 60, 131072, 131072, AZURE_PROFILE, date(2026, 12, 31))


def price_for(model: str) -> Price | None:
    if model == "gpt-oss-120b":
        return AZURE_PRICE if os.getenv("AZURE_AI_BILLING_PROFILE") == AZURE_PROFILE else None
    return PRICES.get(model)


def booked_price(model: str, version: str) -> Price | None:
    # Previously booked work must remain settleable even after configuration or expiry changes.
    price = AZURE_PRICE if model == "gpt-oss-120b" else PRICES.get(model)
    return price if price is not None and price.version == version else None


def estimate(
    model: str, input_tokens: int, output_tokens: int, *, today: date | None = None
) -> int:
    price = price_for(model)
    if price is None or (today or date.today()) > price.expires:
        raise BudgetError("지원되거나 유효한 모델 가격이 없습니다.")
    if (
        type(input_tokens) is not int
        or type(output_tokens) is not int
        or not 1 <= input_tokens <= price.max_input
        or not 1 <= output_tokens <= price.max_output
        or input_tokens + output_tokens > price.max_input
    ):
        raise BudgetError("토큰 한도가 올바르지 않습니다.")
    return (input_tokens * price.input_rate + output_tokens * price.output_rate + 99) // 100


class AIBudgetService:
    def __init__(self, session_factory):
        self.factory = session_factory

    def create_account(
        self, owner_id: UUID, *, budget_limit: int, request_limit: int, active_limit: int
    ):
        if (
            any(type(x) is not int for x in (budget_limit, request_limit, active_limit))
            or budget_limit < 0
            or request_limit < 0
            or active_limit < 1
        ):
            raise BudgetError("할당량 설정이 올바르지 않습니다.")
        try:
            with self.factory.begin() as session:
                session.add(
                    AIBudgetAccount(
                        owner_id=str(owner_id),
                        budget_limit=budget_limit,
                        reserved=0,
                        spent=0,
                        request_limit=request_limit,
                        request_count=0,
                        active_limit=active_limit,
                        active=0,
                    )
                )
        except IntegrityError:
            raise BudgetError("예산 계정이 이미 존재합니다.") from None

    def reserve(
        self,
        *,
        owner_id: UUID,
        run_id: UUID,
        request_key: str,
        model: str,
        input_limit: int,
        output_limit: int,
    ) -> UUID:
        amount = estimate(model, input_limit, output_limit)
        if not isinstance(request_key, str) or not 1 <= len(request_key) <= 128:
            raise BudgetError("요청 식별자가 올바르지 않습니다.")
        reservation_id = uuid4()
        try:
            with self.factory.begin() as session:
                # The run must belong to this owner and must be fixed to the same model.
                run = session.execute(
                    select(runs.c.id).where(
                        runs.c.id == str(run_id),
                        runs.c.owner_id == str(owner_id),
                        runs.c.model == model,
                        runs.c.status == "RUNNING",
                    )
                ).first()
                if run is None:
                    raise BudgetError("예약 가능한 분석 작업이 없습니다.")
                result = session.execute(
                    update(AIBudgetAccount)
                    .where(
                        AIBudgetAccount.owner_id == str(owner_id),
                        AIBudgetAccount.request_count < AIBudgetAccount.request_limit,
                        AIBudgetAccount.active < AIBudgetAccount.active_limit,
                        AIBudgetAccount.spent + AIBudgetAccount.reserved + amount
                        <= AIBudgetAccount.budget_limit,
                    )
                    .values(
                        reserved=AIBudgetAccount.reserved + amount,
                        active=AIBudgetAccount.active + 1,
                        request_count=AIBudgetAccount.request_count + 1,
                    )
                )
                if result.rowcount != 1:
                    raise BudgetError("예산 또는 요청 할당량이 부족합니다.")
                session.add(
                    AIBudgetReservation(
                        id=str(reservation_id),
                        owner_id=str(owner_id),
                        run_id=str(run_id),
                        request_key=request_key,
                        model=model,
                        price_version=price_for(model).version,
                        input_limit=input_limit,
                        output_limit=output_limit,
                        reserved_amount=amount,
                        settled_amount=0,
                        status="RESERVED",
                        dispatch_state="NOT_SENT",
                    )
                )
                session.flush()
        except IntegrityError:
            raise BudgetError("이미 예약된 요청입니다.") from None
        return reservation_id

    def mark_dispatched(self, *, owner_id: UUID, reservation_id: UUID, fence=None):
        """Commit before any remote request. Never resend on uncertain outcome."""
        with self.factory.begin() as session:
            statement = (
                update(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == str(reservation_id),
                    AIBudgetReservation.owner_id == str(owner_id),
                    AIBudgetReservation.status == "RESERVED",
                    AIBudgetReservation.dispatch_state == "NOT_SENT",
                )
                .values(dispatch_state="MAYBE_SENT")
            )
            if fence is not None:
                statement = statement.where(fence(session))
            changed = session.execute(statement)
            if changed.rowcount != 1:
                raise BudgetError("전송 가능한 예약이 없습니다.")

    def record_usage(
        self, *, owner_id: UUID, reservation_id: UUID, input_used: int, output_used: int, fence=None
    ):
        """Atomically persist each confirmed response's usage before the next call."""
        if (
            type(input_used) is not int
            or type(output_used) is not int
            or input_used < 0
            or output_used < 0
        ):
            raise BudgetError("사용량이 올바르지 않습니다.")
        current_input = func.coalesce(AIBudgetReservation.input_used, 0)
        current_output = func.coalesce(AIBudgetReservation.output_used, 0)
        with self.factory.begin() as session:
            statement = (
                update(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == str(reservation_id),
                    AIBudgetReservation.owner_id == str(owner_id),
                    AIBudgetReservation.status == "RESERVED",
                    AIBudgetReservation.dispatch_state == "MAYBE_SENT",
                    current_input + input_used <= AIBudgetReservation.input_limit,
                    current_output + output_used <= AIBudgetReservation.output_limit,
                )
                .values(
                    input_used=current_input + input_used, output_used=current_output + output_used
                )
            )
            if fence is not None:
                statement = statement.where(fence(session))
            changed = session.execute(statement)
            if changed.rowcount != 1:
                raise BudgetError("예약 한도를 초과했거나 사용량을 기록할 수 없습니다.")

    def settle(
        self,
        *,
        owner_id: UUID,
        reservation_id: UUID,
        outcome: str,
        input_used: int | None = None,
        output_used: int | None = None,
    ):
        if outcome not in {"KNOWN", "UNKNOWN", "NOT_SENT"}:
            raise BudgetError("정산 상태가 올바르지 않습니다.")
        with self.factory.begin() as session:
            # Match the job-then-reservation lock order used by quarantine.
            job = session.scalar(
                select(AIWorkerJob)
                .where(
                    AIWorkerJob.reservation_id == str(reservation_id),
                    AIWorkerJob.owner_id == str(owner_id),
                )
                .with_for_update()
            )
            if job is not None and job.status in {"QUEUED", "RUNNING", "UNKNOWN"}:
                raise BudgetError("프로세스 종료 확인 전에는 예약을 정산할 수 없습니다.")
            # Row locks serialize settle attempts on PostgreSQL; SQLite's conditional
            # update below remains the authoritative compare-and-set.
            record = session.scalar(
                select(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == str(reservation_id),
                    AIBudgetReservation.owner_id == str(owner_id),
                )
                .with_for_update()
            )
            if record is None or record.status != "RESERVED":
                raise BudgetError("정산 가능한 예약이 없습니다.")
            if outcome == "KNOWN":
                if record.dispatch_state != "MAYBE_SENT":
                    raise BudgetError("전송 전에는 사용량을 정산할 수 없습니다.")
                if (
                    type(input_used) is not int
                    or type(output_used) is not int
                    or not 0 <= input_used <= record.input_limit
                    or not 0 <= output_used <= record.output_limit
                ):
                    raise BudgetError("사용량을 확인할 수 없습니다. 예약을 유지하세요.")
                # Preserve the booked rate even if the allowlist later expires.
                price = booked_price(record.model, record.price_version)
                if price is None:
                    raise BudgetError("예약 당시 가격을 확인할 수 없습니다.")
                charge = (
                    input_used * price.input_rate + output_used * price.output_rate + 99
                ) // 100
                status = "SETTLED"
            elif outcome == "UNKNOWN":
                if input_used is not None or output_used is not None:
                    raise BudgetError("불명확한 사용량은 입력할 수 없습니다.")
                charge, status = record.reserved_amount, "UNKNOWN"
            else:
                if record.dispatch_state != "NOT_SENT":
                    raise BudgetError("전송 가능성이 있는 요청은 환불할 수 없습니다.")
                if input_used is not None or output_used is not None:
                    raise BudgetError("미전송 요청에 사용량을 입력할 수 없습니다.")
                charge, status = 0, "RELEASED"
            values = {"status": status, "settled_amount": charge}
            if outcome == "KNOWN":
                values.update(input_used=input_used, output_used=output_used)
            changed = session.execute(
                update(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == str(reservation_id),
                    AIBudgetReservation.owner_id == str(owner_id),
                    AIBudgetReservation.status == "RESERVED",
                    AIBudgetReservation.dispatch_state == record.dispatch_state,
                    ~exists(
                        select(AIWorkerJob.id).where(
                            AIWorkerJob.reservation_id == AIBudgetReservation.id,
                            AIWorkerJob.status.in_(["QUEUED", "RUNNING", "UNKNOWN"]),
                        )
                    ),
                )
                .values(**values)
            )
            if changed.rowcount != 1:
                raise BudgetError("예약이 이미 정산되었습니다.")
            updated = session.execute(
                update(AIBudgetAccount)
                .where(
                    AIBudgetAccount.owner_id == str(owner_id),
                    AIBudgetAccount.active > 0,
                    AIBudgetAccount.reserved >= record.reserved_amount,
                )
                .values(
                    # Unknown remote execution may still be running. Keep its
                    # concurrency slot until a trusted reconciliation confirms termination.
                    active=AIBudgetAccount.active - (0 if outcome == "UNKNOWN" else 1),
                    reserved=AIBudgetAccount.reserved - record.reserved_amount,
                    spent=AIBudgetAccount.spent + charge,
                )
            )
            if updated.rowcount != 1:
                raise BudgetError("예산 원장의 상태가 올바르지 않습니다.")

    def confirm_unknown_finished(self, *, owner_id: UUID, reservation_id: UUID):
        """Release only the slot after trusted external confirmation; never refund."""
        with self.factory.begin() as session:
            changed = session.execute(
                update(AIBudgetReservation)
                .where(
                    AIBudgetReservation.id == str(reservation_id),
                    AIBudgetReservation.owner_id == str(owner_id),
                    AIBudgetReservation.status == "UNKNOWN",
                )
                .values(status="UNKNOWN_CLOSED")
            )
            if changed.rowcount != 1:
                raise BudgetError("종료 확인이 필요한 예약이 없습니다.")
            updated = session.execute(
                update(AIBudgetAccount)
                .where(
                    AIBudgetAccount.owner_id == str(owner_id),
                    AIBudgetAccount.active > 0,
                )
                .values(active=AIBudgetAccount.active - 1)
            )
            if updated.rowcount != 1:
                raise BudgetError("예산 원장의 상태가 올바르지 않습니다.")

    def usage(self, owner_id: UUID) -> dict:
        with self.factory() as session:
            account = session.get(AIBudgetAccount, str(owner_id))
            if account is None:
                raise BudgetError("예산 계정이 없습니다.")
            return {
                "budget_limit": account.budget_limit,
                "reserved": account.reserved,
                "spent": account.spent,
                "remaining": account.budget_limit - account.spent - account.reserved,
                "request_limit": account.request_limit,
                "request_count": account.request_count,
                "active_limit": account.active_limit,
                "active": account.active,
            }

    def reservation(self, owner_id: UUID, reservation_id: UUID) -> dict:
        """Read a reservation scoped to its owner, including its dispatch state."""
        with self.factory() as session:
            record = session.scalar(
                select(AIBudgetReservation).where(
                    AIBudgetReservation.id == str(reservation_id),
                    AIBudgetReservation.owner_id == str(owner_id),
                )
            )
            if record is None:
                raise BudgetError("예약을 찾을 수 없습니다.")
            return {
                "id": record.id,
                "run_id": record.run_id,
                "model": record.model,
                "status": record.status,
                "dispatch_state": record.dispatch_state,
                "reserved_amount": record.reserved_amount,
                "settled_amount": record.settled_amount,
                "input_limit": record.input_limit,
                "output_limit": record.output_limit,
                "input_used": record.input_used,
                "output_used": record.output_used,
                "price_version": record.price_version,
            }

    def reservation_for_run(self, owner_id: UUID, run_id: UUID) -> dict:
        """Recover a reservation ID from the persistent run association."""
        with self.factory() as session:
            reservation_id = session.scalar(
                select(AIBudgetReservation.id).where(
                    AIBudgetReservation.owner_id == str(owner_id),
                    AIBudgetReservation.run_id == str(run_id),
                )
            )
        if reservation_id is None:
            raise BudgetError("예약을 찾을 수 없습니다.")
        return self.reservation(owner_id, UUID(reservation_id))
