"""Lineage and trust evidence of module versions (#26). Read-only; see docs/module-lineage.md."""

from typing import Literal

from fastapi import APIRouter, Query, Request, Response

from app.api.dependencies import Limit, Offset, limit_source_reads
from app.auth.dependencies import OptionalUser
from app.schemas.lineage import LineageDiff, LineageGraph, LineageNode
from app.schemas.lineage_content import LineageContentDiff
from app.services.lineage_content_diff import LineageContentDiffService
from app.services.lineage_service import LineageService

router = APIRouter(tags=["lineage"])

Version = Query(default=None, max_length=100)


def _service(request: Request, response: Response) -> LineageService:
    # Visibility depends on the viewer, so nothing here may be cached by shared caches.
    response.headers["Cache-Control"] = "no-store"
    return LineageService(request.app.state.session_factory)


@router.get("/repositories/{owner}/{name}/lineage", response_model=LineageNode)
def lineage(
    owner: str,
    name: str,
    request: Request,
    response: Response,
    user: OptionalUser,
    version: str | None = Version,
):
    return _service(request, response).node(owner, name, version, user.id if user else None)


@router.get("/repositories/{owner}/{name}/lineage/graph", response_model=LineageGraph)
def lineage_graph(
    owner: str,
    name: str,
    request: Request,
    response: Response,
    user: OptionalUser,
    version: str | None = Version,
    direction: Literal["ancestors", "descendants"] = "ancestors",
    limit: Limit = 20,
    offset: Offset = 0,
):
    return _service(request, response).graph(
        owner, name, version, user.id if user else None, direction, limit, offset
    )


@router.get("/repositories/{owner}/{name}/lineage/diff", response_model=LineageDiff)
def lineage_diff(
    owner: str,
    name: str,
    request: Request,
    response: Response,
    user: OptionalUser,
    version: str | None = Version,
    limit: Limit = 50,
    offset: Offset = 0,
):
    return _service(request, response).diff(
        owner, name, version, user.id if user else None, limit, offset
    )


@router.get("/repositories/{owner}/{name}/lineage/diff/content", response_model=LineageContentDiff)
def lineage_diff_content(
    owner: str,
    name: str,
    request: Request,
    response: Response,
    user: OptionalUser,
    path: str = Query(min_length=1, max_length=4096),
    version: str | None = Version,
):
    """Line diff of one changed file against the parent version, from the stored sources.

    Only files that GET .../lineage/diff lists as changed can be diffed; when a side's source is
    not available the reason is returned and no content is generated.
    """
    response.headers["Cache-Control"] = "no-store"
    limit_source_reads(request, user)
    service = LineageContentDiffService(
        request.app.state.session_factory, request.app.state.scan_service.snapshot_store
    )
    return service.diff(owner, name, version, user.id if user else None, path)
