from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.dependencies import Limit, Offset, SessionDep, limit_source_reads
from app.auth.dependencies import OptionalUser
from app.auth.visibility import require_visible_scan
from app.models.enums import Severity
from app.repositories.finding_repository import FindingRepository
from app.repositories.scan_repository import ScanRepository
from app.schemas.finding import FindingAggregate, FindingResponse
from app.schemas.source_excerpt import SourceExcerpt
from app.services.source_excerpt import SourceExcerptService

router = APIRouter(prefix="/scans", tags=["findings"], dependencies=[Depends(require_visible_scan)])


@router.get("/{scan_id}/findings", response_model=list[FindingResponse])
def list_findings(
    scan_id: UUID,
    session: SessionDep,
    limit: Limit = 20,
    offset: Offset = 0,
    severity: Severity | None = None,
    rule_id: str | None = Query(default=None, max_length=255),
    resource_type: str | None = Query(default=None, max_length=255),
    scanner: str | None = Query(default=None, max_length=64),
    scope: Literal["MODULE", "EXAMPLE"] | None = None,
):
    ScanRepository(session).get(scan_id)
    return FindingRepository(session).list(
        scan_id, limit, offset, severity, rule_id, resource_type, scanner, scope
    )


@router.get("/{scan_id}/findings/summary", response_model=FindingAggregate)
def findings_summary(
    scan_id: UUID,
    session: SessionDep,
    severity: Severity | None = None,
    rule_id: str | None = Query(default=None, max_length=255),
    resource_type: str | None = Query(default=None, max_length=255),
    scanner: str | None = Query(default=None, max_length=64),
    scope: Literal["MODULE", "EXAMPLE"] | None = None,
    max_rules: int = Query(default=8, ge=1, le=100),
    max_files: int = Query(default=6, ge=1, le=50),
):
    """Counts over every finding matching the same filters as the list: totals, per severity,
    the most frequent rules and files, and a rule x file count for the shown ones."""
    ScanRepository(session).get(scan_id)
    return FindingRepository(session).aggregate(
        scan_id, severity, rule_id, resource_type, scanner, scope, max_rules, max_files
    )


@router.get("/{scan_id}/source-excerpt", response_model=SourceExcerpt)
def source_excerpt(
    scan_id: UUID,
    request: Request,
    response: Response,
    session: SessionDep,
    user: OptionalUser,
    file: str | None = Query(default=None, max_length=4096),
    line: int | None = Query(default=None, ge=1, le=10_000_000),
    end_line: int | None = Query(default=None, ge=1, le=10_000_000),
    address: str | None = Query(default=None, max_length=8192),
    context: int = Query(default=3, ge=0, le=10),
):
    """Lines of the scan's own stored source, by file and line or by entity address.

    Never returns generated or example code: if the source is not available the reason says why.
    """
    response.headers["Cache-Control"] = "no-store"
    limit_source_reads(request, user)
    ScanRepository(session).get(scan_id)
    return SourceExcerptService(session, request.app.state.scan_service.snapshot_store).excerpt(
        scan_id, file, line, end_line, address, context
    )
