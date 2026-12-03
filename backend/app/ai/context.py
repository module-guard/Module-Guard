"""Load AI inputs through the same visibility predicate used by scan APIs."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.harness import AnalysisContext
from app.auth.visibility import scan_visible_to
from app.core.exceptions import NotFoundError
from app.models import Finding, ModuleVersion, Scan
from app.services.graph_service import GraphService
from app.storage.snapshots import SnapshotStore


def load_context(session: Session, scan_id: UUID, viewer_id: UUID | None, store: SnapshotStore):
    scan = session.scalar(select(Scan).where(Scan.id == scan_id, scan_visible_to(viewer_id)))
    if scan is None:
        raise NotFoundError("Scan not found.")
    version = session.get(ModuleVersion, scan.module_version_id) if scan.module_version_id else None
    if (
        version is None
        or version.scan_id != scan.id
        or not version.snapshot_sha256
        or not version.manifest
        or not version.manifest_sha256
    ):
        raise ValueError("Scan has no matching verified source snapshot.")
    findings = list(session.scalars(select(Finding).where(Finding.scan_id == scan.id)))
    return AnalysisContext(
        scan.id,
        scan.module_id,
        version.id,
        version.snapshot_sha256,
        version.manifest,
        version.manifest_sha256,
        GraphService(session).graph(scan.id),
        findings,
        store,
    )
