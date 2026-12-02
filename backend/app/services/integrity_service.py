from sqlalchemy import select, update

from app.models import DownloadArtifact, ModuleVersion, Scan
from app.models.common import utcnow
from app.models.enums import ScanStatus
from app.schemas.integrity import IntegrityInfo
from app.storage.artifacts import wrapper
from app.storage.integrity import IntegrityError


def verify_version(session, version, store):
    """Never replace a baseline. MISMATCH is monotonic, including concurrent requests."""
    try:
        if version.integrity_status == "MISMATCH":
            raise IntegrityError(paths=version.mismatched_files)
        if not version.snapshot_sha256 or not version.manifest or not version.manifest_sha256:
            raise IntegrityError("UNVERIFIED")
        data = store.verified_bytes(
            version.snapshot_sha256, version.manifest, version.manifest_sha256
        )
    except IntegrityError as error:
        query = update(ModuleVersion).where(ModuleVersion.id == version.id)
        if error.status != "MISMATCH":
            query = query.where(ModuleVersion.integrity_status != "MISMATCH")
        session.execute(
            query.values(
                integrity_status=error.status, mismatched_files=[d["path"] for d in error.details]
            )
        )
        session.commit()
        raise
    result = session.execute(
        update(ModuleVersion)
        .where(ModuleVersion.id == version.id, ModuleVersion.integrity_status != "MISMATCH")
        .values(integrity_status="VERIFIED", verified_at=utcnow())
    )
    session.commit()
    session.refresh(version)
    if not result.rowcount:
        raise IntegrityError(paths=version.mismatched_files)
    return data


def describe(session, row) -> IntegrityInfo:
    """The one description of a version's integrity, used by /integrity and the module detail.

    download_allowed is stricter than the stored status: the scan must be COMPLETED and the
    default ZIP, once it exists, must be VERIFIED too. Nothing here is "verified" unless the
    stored record says so.
    """
    info = IntegrityInfo.of(row)
    scan = session.get(Scan, row.scan_id) if row.scan_id else None
    info.download_allowed = (
        info.download_allowed and scan is not None and scan.status == ScanStatus.COMPLETED
    )
    if row.repository:
        _, key = wrapper(row.repository.name, row.variables)
        artifact = session.scalar(
            select(DownloadArtifact).where(
                DownloadArtifact.version_id == row.id, DownloadArtifact.request_sha256 == key
            )
        )
        if artifact:
            info.zip_sha256 = artifact.zip_sha256
            info.artifact_integrity_status = artifact.integrity_status
            info.download_allowed = (
                info.download_allowed and artifact.integrity_status == "VERIFIED"
            )
    return info
