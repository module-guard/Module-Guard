"""Fail-closed budget adapter for an explicitly supplied analysis context.

Not a worker or API. A process supervisor must treat a crash as UNKNOWN and
must not automatically resume a reservation already marked MAYBE_SENT.
"""

from threading import Lock
from uuid import UUID

from sqlalchemy import select

from app.ai.harness import run_analysis
from app.ai.provider import ProviderError
from app.ai.storage import runs
from app.services.ai_budget import AIBudgetService, BudgetError, estimate, price_for


class BudgetedProvider:
    def __init__(
        self, provider, budget: AIBudgetService, owner_id: UUID, reservation_id: UUID, fence=None
    ):
        self.provider = provider
        self.budget = budget
        self.owner_id = owner_id
        self.reservation_id = reservation_id
        self.claimed = False
        self._lock = Lock()
        self.fence = fence

    def respond(self, payload: dict, timeout: float) -> dict:
        with self._lock:
            return self._respond(payload, timeout)

    def _respond(self, payload: dict, timeout: float) -> dict:
        if self.fence is not None:
            with self.budget.factory() as session:
                if not session.scalar(select(self.fence(session))):
                    raise BudgetError("유효한 Worker lease가 없습니다.")
        reservation = self.budget.reservation(self.owner_id, self.reservation_id)
        if reservation["status"] != "RESERVED":
            raise BudgetError("사용 가능한 예산 예약이 없습니다.")
        if self.provider.config.model != reservation["model"]:
            raise BudgetError("예약 모델과 Provider 모델이 다릅니다.")
        if getattr(self.provider.config, "retries", None) != 0:
            raise BudgetError("예산 보호 분석에서는 자동 재시도를 끄십시오.")
        model = reservation["model"]
        if (
            estimate(model, reservation["input_limit"], reservation["output_limit"])
            != reservation["reserved_amount"]
            or price_for(model).version != reservation["price_version"]
        ):
            raise BudgetError("예약 가격이 현재 정책과 일치하지 않습니다.")
        if not self.claimed:
            # Atomic compare-and-set: another process cannot reuse this reservation.
            self.budget.mark_dispatched(
                owner_id=self.owner_id, reservation_id=self.reservation_id, fence=self.fence
            )
            self.claimed = True
        remaining_input = reservation["input_limit"] - (reservation["input_used"] or 0)
        remaining_output = reservation["output_limit"] - (reservation["output_used"] or 0)
        if remaining_input < 1 or remaining_output < 1:
            raise BudgetError("남은 토큰 예산이 없습니다.")
        requested = payload.get("max_output_tokens")
        if type(requested) is not int or requested < 1:
            raise BudgetError("출력 토큰 제한이 올바르지 않습니다.")
        request = {**payload, "max_output_tokens": min(requested, remaining_output)}
        counted = None

        def guard(input_count, max_output):
            nonlocal counted
            if (
                type(input_count) is not int
                or input_count < 0
                or input_count > remaining_input
                or max_output > remaining_output
            ):
                raise BudgetError("남은 입력 또는 출력 토큰 예산이 부족합니다.")
            if self.fence is not None:
                with self.budget.factory() as session:
                    if not session.scalar(select(self.fence(session))):
                        raise BudgetError("유효한 Worker lease가 없습니다.")
            counted = input_count

        response = self.provider.respond_with_guard(request, timeout, guard)
        usage = response.get("usage", {}) if isinstance(response, dict) else {}
        input_used, output_used = usage.get("input_tokens"), usage.get("output_tokens")
        if (
            counted is None
            or type(input_used) is not int
            or type(output_used) is not int
            or input_used < 0
            or input_used > counted
            or output_used < 0
            or output_used > request["max_output_tokens"]
            or usage.get("total_tokens") != input_used + output_used
        ):
            raise ProviderError("LLM 사용량을 확인할 수 없습니다.")
        self.budget.record_usage(
            owner_id=self.owner_id,
            reservation_id=self.reservation_id,
            input_used=input_used,
            output_used=output_used,
            fence=self.fence,
        )
        return response


def run_budgeted_analysis(
    context,
    provider,
    budget: AIBudgetService,
    owner_id: UUID,
    reservation_id: UUID,
    *,
    run_id: UUID,
    fence=None,
    finalize=None,
    **limits,
):
    reservation = budget.reservation(owner_id, reservation_id)
    if reservation["run_id"] != str(run_id):
        raise BudgetError("예약과 분석 작업이 일치하지 않습니다.")
    with budget.factory() as session:
        found = session.execute(
            select(runs.c.id).where(
                runs.c.id == reservation["run_id"],
                runs.c.owner_id == str(owner_id),
                runs.c.scan_id == str(context.scan_id),
                runs.c.module_id == str(context.module_id),
                runs.c.version_id == str(context.version_id),
                runs.c.source_digest == context.digest,
                runs.c.status == "RUNNING",
            )
        ).first()
    if found is None:
        raise BudgetError("검사 데이터와 예약이 일치하지 않습니다.")
    wrapped = BudgetedProvider(provider, budget, owner_id, reservation_id, fence=fence)
    try:
        report = run_analysis(context, wrapped, **limits)
        usage = budget.reservation(owner_id, reservation_id)
        if finalize is not None:
            finalize(report)
        else:
            budget.settle(
                owner_id=owner_id,
                reservation_id=reservation_id,
                outcome="KNOWN",
                input_used=usage["input_used"],
                output_used=usage["output_used"],
            )
        return report
    except Exception:
        if wrapped.claimed and fence is None:
            budget.settle(owner_id=owner_id, reservation_id=reservation_id, outcome="UNKNOWN")
        raise
