"""AI history endpoints. Mount only after provisioning the AI run table."""

import os
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from app.ai.storage import RunStore
from app.api.dependencies import SessionDep
from app.auth.dependencies import CurrentUser, verify_origin
from app.auth.visibility import scan_visible_to
from app.models import Scan

router = APIRouter(prefix="/scans/{scan_id}/ai-analyses", tags=["ai-analysis"])


class AIStartResponse(BaseModel):
    id: str
    status: str
    mode: str
    job_id: str | None = None


def _visible(session, scan_id, user_id):
    if session.scalar(select(Scan.id).where(Scan.id == scan_id, scan_visible_to(user_id))) is None:
        raise HTTPException(status_code=404, detail="검사를 찾을 수 없습니다.")


def _public(row):
    return {
        key: row[key]
        for key in (
            "id",
            "scan_id",
            "version_id",
            "provider",
            "model",
            "status",
            "created_at",
            "finished_at",
            "duration_ms",
            "total_tokens",
            "report",
            "error_code",
        )
    }


@router.get("")
def history(scan_id: UUID, session: SessionDep, user: CurrentUser):
    _visible(session, scan_id, user.id)
    return [_public(row) for row in RunStore(session).history(user.id, scan_id)]


@router.get("/{run_id}")
def detail(scan_id: UUID, run_id: UUID, session: SessionDep, user: CurrentUser):
    _visible(session, scan_id, user.id)
    row = RunStore(session).get(user.id, scan_id, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="AI 분석을 찾을 수 없습니다.")
    return _public(row)


@router.post(
    "", dependencies=[Depends(verify_origin)], status_code=202,
    response_model=AIStartResponse, response_model_exclude_none=True,
)  # fmt: skip
def start(
    scan_id: UUID,
    session: SessionDep,
    user: CurrentUser,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    _visible(session, scan_id, user.id)
    if os.getenv("AI_TEST_OCI_ENABLED") == "1":
        from app.services.ai_oci_submission import (
            SubmissionConflict,
            SubmissionQuota,
            enabled,
            submit,
        )

        if not enabled(request.app.state.settings, session):
            raise HTTPException(status_code=503, detail="AI 분석 실행을 준비 중입니다.")
        try:
            with request.app.state.session_factory.begin() as transaction:
                run_id, job_id, status = submit(
                    transaction, request.app.state.settings, user.id, scan_id, idempotency_key
                )
        except SubmissionConflict:
            raise HTTPException(
                status_code=409, detail="요청 식별자가 다른 분석에 사용되었습니다."
            ) from None
        except SubmissionQuota:
            raise HTTPException(
                status_code=429, detail="예산 또는 요청 할당량이 부족합니다."
            ) from None
        except ValueError:
            raise HTTPException(
                status_code=422, detail="요청 또는 검사 데이터가 올바르지 않습니다."
            ) from None
        response.headers["Location"] = f"/api/scans/{scan_id}/ai-analyses/{run_id}"
        return {"id": run_id, "job_id": job_id, "status": status, "mode": "FAKE_HTTP_TEST_ONLY"}
    azure_executor = getattr(request.app.state, "ai_azure_executor", None)
    try:
        azure_ready = azure_executor is not None and azure_executor.ready()
    except Exception:
        azure_ready = False
    if azure_ready:
        from app.ai.provider import OpenAIConfig, ProviderError
        from app.services.ai_budget import BudgetError
        from app.services.ai_oci_submission import SubmissionConflict, SubmissionQuota, submit_azure

        try:
            config = OpenAIConfig.from_env()
            if config.flavor != "azure":
                raise ProviderError("Azure 모델이 설정되지 않았습니다.")
            with request.app.state.session_factory.begin() as transaction:
                run_id, job_id, status = submit_azure(
                    transaction,
                    request.app.state.settings,
                    user.id,
                    scan_id,
                    idempotency_key,
                    config.model,
                )
        except SubmissionConflict:
            raise HTTPException(
                status_code=409, detail="요청 식별자가 다른 분석에 사용되었습니다."
            ) from None
        except SubmissionQuota:
            raise HTTPException(
                status_code=429, detail="예산 또는 요청 할당량이 부족합니다."
            ) from None
        except (BudgetError, ProviderError):
            raise HTTPException(
                status_code=503, detail="Azure 분석 설정 또는 예산을 확인할 수 없습니다."
            ) from None
        except ValueError:
            raise HTTPException(
                status_code=422, detail="요청 또는 검사 데이터가 올바르지 않습니다."
            ) from None
        response.headers["Location"] = f"/api/scans/{scan_id}/ai-analyses/{run_id}"
        return {"id": run_id, "job_id": job_id, "status": status, "mode": "AZURE"}
    executor = getattr(request.app.state, "ai_mock_executor", None)
    if executor is None or request.app.state.settings.app_environment not in {
        "development",
        "test",
    }:
        raise HTTPException(status_code=503, detail="AI 분석 실행을 준비 중입니다.")
    try:
        run_id = executor.submit(scan_id, user.id)
    except ValueError:
        raise HTTPException(
            status_code=422, detail="AI 분석에 필요한 검사 데이터가 없습니다."
        ) from None
    response.headers["Location"] = f"/api/scans/{scan_id}/ai-analyses/{run_id}"
    return {"id": str(run_id), "status": "RUNNING", "mode": "MOCK"}
