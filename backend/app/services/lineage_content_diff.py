"""Content diff of a changed file against the parent version (#67 item 10).

Which files changed comes from the recorded manifests (lineage_service.compare), exactly as in
GET .../lineage/diff. Only files that appear there as ADDED, REMOVED or MODIFIED can be diffed,
and both sides are read from the verified stored snapshots and checked against the recorded
hashes. If a side's source is gone or does not match, the reason is returned and no diff is
invented. This module only reads; the lineage service is not changed.
"""

import difflib
import io
import re
import tarfile
from hashlib import sha256
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.models import ModuleVersion
from app.models.lineage import LineageRecord
from app.schemas.lineage import FileSide
from app.schemas.lineage_content import (
    ContentDiffReason,
    DiffHunk,
    DiffLine,
    LineageContentDiff,
)
from app.services.lineage_service import LineageService, compare
from app.services.source_excerpt import MAX_FILE_BYTES, mask
from app.storage.integrity import IntegrityError

MAX_DIFF_LINES = 400
MAX_LINE_CHARS = 400
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class _Unavailable(Exception):
    def __init__(self, reason: ContentDiffReason):
        self.reason = reason


def _side_text(
    session: Session, store, record: LineageRecord, path: str, side: FileSide
) -> list[str]:
    version = session.get(ModuleVersion, record.version_id)
    if version is None or not version.snapshot_sha256 or not version.manifest:
        raise _Unavailable("SOURCE_UNAVAILABLE")
    if side.size > MAX_FILE_BYTES:
        raise _Unavailable("FILE_TOO_LARGE")
    try:
        archive_bytes = store.verified_bytes(
            version.snapshot_sha256, version.manifest, version.manifest_sha256
        )
    except IntegrityError as error:
        raise _Unavailable(
            "SOURCE_MISMATCH" if error.status == "MISMATCH" else "SOURCE_UNAVAILABLE"
        ) from None
    except (OSError, ValueError):
        raise _Unavailable("SOURCE_UNAVAILABLE") from None
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            member = archive.extractfile(path)  # exact member name, never a filesystem path
            content = member.read(MAX_FILE_BYTES + 1) if member else None
    except (KeyError, tarfile.TarError, OSError):
        content = None
    if content is None:
        raise _Unavailable("SOURCE_UNAVAILABLE")
    if len(content) > MAX_FILE_BYTES:
        raise _Unavailable("FILE_TOO_LARGE")
    if sha256(content).hexdigest() != side.sha256:
        raise _Unavailable("SOURCE_MISMATCH")
    if b"\x00" in content[:8192]:
        raise _Unavailable("NOT_TEXT")
    return content.decode("utf-8", errors="replace").splitlines()


def _hunks(old: list[str], new: list[str]) -> tuple[list[DiffHunk], int, int, bool]:
    hunks: list[DiffHunk] = []
    additions = deletions = emitted = 0
    truncated = False
    current: DiffHunk | None = None
    old_number = new_number = 0
    for raw in difflib.unified_diff(old, new, lineterm="", n=3):
        if raw.startswith(("---", "+++")):
            continue
        header = _HUNK.match(raw)
        if header:
            old_number = int(header[1])
            new_number = int(header[3])
            current = DiffHunk(
                old_start=old_number,
                old_lines=int(header[2] or 1),
                new_start=new_number,
                new_lines=int(header[4] or 1),
            )
            hunks.append(current)
            continue
        if current is None:
            continue
        if emitted >= MAX_DIFF_LINES:
            truncated = True
            break
        marker, body = raw[:1], raw[1:]
        text, masked = mask(body)
        text = text[:MAX_LINE_CHARS]
        if marker == "+":
            line = DiffLine(kind="add", new_number=new_number, text=text, masked=masked)
            new_number += 1
            additions += 1
        elif marker == "-":
            line = DiffLine(kind="del", old_number=old_number, text=text, masked=masked)
            old_number += 1
            deletions += 1
        else:
            line = DiffLine(
                kind="context",
                old_number=old_number,
                new_number=new_number,
                text=text,
                masked=masked,
            )
            old_number += 1
            new_number += 1
        current.lines.append(line)
        emitted += 1
    return hunks, additions, deletions, truncated


class LineageContentDiffService:
    def __init__(self, session_factory: sessionmaker[Session], snapshot_store):
        self.session_factory = session_factory
        self.store = snapshot_store

    def diff(self, owner, name, version, viewer_id: UUID | None, path: str) -> LineageContentDiff:
        lineage = LineageService(self.session_factory)
        with self.session_factory() as session:
            root = lineage._root(session, owner, name, version, viewer_id)
            ref = lineage._visible(session, {root.id}, viewer_id)[root.id]
            parent_ref = parent = None
            if root.parent_id is not None:
                parent_ref = lineage._visible(session, {root.parent_id}, viewer_id).get(
                    root.parent_id
                )
                parent = session.get(LineageRecord, root.parent_id) if parent_ref else None
            result = LineageContentDiff(ref=ref, parent=parent_ref, path=path)
            summary, changes = compare(root, parent)
            if summary.status == "NOT_COMPARABLE":
                result.reason = summary.reason
                return result
            change = next((c for c in changes if c.path == path), None)
            if change is None:
                result.reason = "NOT_CHANGED"
                return result
            result.change = change.change
            try:
                old = (
                    _side_text(session, self.store, parent, path, change.before)
                    if change.before is not None
                    else []
                )
                new = (
                    _side_text(session, self.store, root, path, change.after)
                    if change.after is not None
                    else []
                )
            except _Unavailable as unavailable:
                result.reason = unavailable.reason
                return result
            hunks, additions, deletions, truncated = _hunks(old, new)
            result.available = True
            result.hunks = hunks
            result.additions, result.deletions, result.truncated = additions, deletions, truncated
            return result
