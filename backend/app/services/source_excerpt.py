"""Source excerpts for evidence panels (#67 item 9).

What is returned is a few lines of the stored snapshot of the scan's own version, read by
exact manifest member name from the verified archive. Nothing is generated: when the file,
the line or the source itself is not available, the reason is returned and no lines are.

Safety: the file is never joined to a filesystem path (a name must equal a manifest entry),
the whole snapshot is verified against its manifest before a byte is read, sizes and line
counts are capped, text is returned as plain strings, and values that look like secrets are
replaced by ••••.
"""

import io
import re
import tarfile
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Finding, ParsedEntity, Scan
from app.schemas.source_excerpt import ExcerptLine, ExcerptReason, SourceExcerpt
from app.storage.integrity import IntegrityError
from app.uploads.secrets import KNOWN_FORMATS, MASK, QUOTED

MAX_FILE_BYTES = 512 * 1024
MAX_CITED_LINES = 40
MAX_LINE_CHARS = 400
# Names that usually carry a secret in an assignment, e.g. db_password = "...".
SECRETISH = re.compile(
    r"""(?ix)
    \b(?P<name>[\w.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)[\w.-]*)
    (?P<sep>\s*[:=]\s*)
    (?P<quote>["']?)(?P<value>[^\s"']{4,})(?P=quote)
    """
)


def mask(text: str, always_quoted: bool = False) -> tuple[str, bool]:
    """Replace secret-looking values; the second item says whether anything was replaced."""
    changed = text
    for _, _, pattern in KNOWN_FORMATS:
        changed = pattern.sub(MASK, changed)
    changed = SECRETISH.sub(
        lambda m: f"{m['name']}{m['sep']}{m['quote']}{MASK}{m['quote']}", changed
    )
    if always_quoted:
        # A line a secret scanner flagged: every quoted literal on it is hidden.
        changed = QUOTED.sub(lambda m: m.group(0).replace(m.group(1), MASK), changed)
    return changed, changed != text


def _flagged_lines(session: Session, scan_id: UUID, file: str) -> set[int]:
    lines: set[int] = set()
    rows = session.execute(
        select(Finding.line_start, Finding.line_end).where(
            Finding.scan_id == scan_id,
            Finding.rule_id.like("CKV_SECRET%"),
            Finding.file_path.in_([file, "/" + file]),
        )
    )
    for start, end in rows:
        if start:
            lines.update(range(start, min(end or start, start + MAX_CITED_LINES) + 1))
    return lines


class SourceExcerptService:
    def __init__(self, session: Session, snapshot_store):
        self.session = session
        self.store = snapshot_store

    def excerpt(
        self,
        scan_id: UUID,
        file: str | None = None,
        line: int | None = None,
        end_line: int | None = None,
        address: str | None = None,
        context: int = 3,
    ) -> SourceExcerpt:
        scan = self.session.get(Scan, scan_id)
        version = scan.module_version if scan else None
        result = SourceExcerpt(scan_id=scan_id, version=version.version if version else None)

        def refuse(reason: ExcerptReason) -> SourceExcerpt:
            result.reason = reason
            return result

        if address:
            entity = self.session.scalar(
                select(ParsedEntity)
                .where(ParsedEntity.scan_id == scan_id, ParsedEntity.address == address)
                .order_by(ParsedEntity.id)
                .limit(1)
            )
            if entity is None:
                return refuse("entity_not_found")
            result.address = address
            file, line, end_line = entity.file_path, entity.line_start, entity.line_end
        if not file or not line:
            return refuse("no_location")
        name = file.lstrip("/")
        result.file = name
        if version is None or not version.snapshot_sha256 or not version.manifest:
            return refuse("no_snapshot")
        if version.integrity_status == "MISMATCH":
            return refuse("integrity_mismatch")
        entry = next((f for f in version.manifest.get("files", []) if f.get("path") == name), None)
        if entry is None:
            return refuse("file_not_in_snapshot")
        if int(entry.get("size", 0)) > MAX_FILE_BYTES:
            return refuse("file_too_large")
        try:
            archive_bytes = self.store.verified_bytes(
                version.snapshot_sha256, version.manifest, version.manifest_sha256
            )
        except IntegrityError as error:
            return refuse(
                "integrity_mismatch"
                if error.status == "MISMATCH"
                else "integrity_unverified"
                if error.status == "UNVERIFIED"
                else "snapshot_unreadable"
            )
        except (OSError, ValueError):
            return refuse("snapshot_unreadable")
        try:
            with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
                member = archive.extractfile(name)
                content = member.read(MAX_FILE_BYTES + 1) if member else None
        except (KeyError, tarfile.TarError, OSError):
            content = None
        if content is None:
            return refuse("file_not_in_snapshot")
        if len(content) > MAX_FILE_BYTES:
            return refuse("file_too_large")
        if b"\x00" in content[:8192]:
            return refuse("not_text")
        rows = content.decode("utf-8", errors="replace").splitlines()
        result.total_lines = len(rows)
        if line > len(rows):
            return refuse("line_out_of_range")
        cited_end = min(max(end_line or line, line), len(rows))
        last = min(cited_end, line + MAX_CITED_LINES - 1)
        result.truncated = cited_end > last  # the cited range was longer than the limit
        first = max(1, line - context)
        stop = min(len(rows), last + context)
        flagged = _flagged_lines(self.session, scan_id, name)
        for number in range(first, stop + 1):
            text, masked = mask(rows[number - 1], always_quoted=number in flagged)
            clipped = len(text) > MAX_LINE_CHARS
            result.lines.append(
                ExcerptLine(
                    number=number,
                    text=text[:MAX_LINE_CHARS],
                    highlighted=line <= number <= last,
                    masked=masked,
                    clipped=clipped,
                )
            )
        result.available = True
        result.start_line, result.end_line = first, stop
        result.highlight_start, result.highlight_end = line, last
        return result
