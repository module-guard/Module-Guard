"""A few lines of stored source around a finding or an entity, as plain text (never HTML)."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

# Why no lines were returned. The caller shows this instead of inventing code.
ExcerptReason = Literal[
    "no_location",  # neither a file and line nor an entity address was given
    "entity_not_found",  # the address is not an entity of this scan
    "no_snapshot",  # this version has no stored source
    "integrity_mismatch",  # the stored source no longer matches its manifest: nothing is shown
    "integrity_unverified",  # the stored source cannot be verified
    "snapshot_unreadable",
    "file_not_in_snapshot",  # not a file of this version (excluded files, other paths)
    "file_too_large",
    "not_text",
    "line_out_of_range",
]


class ExcerptLine(BaseModel):
    number: int
    text: str
    # Part of the cited range (the rest is surrounding context).
    highlighted: bool = False
    # A secret-looking value on this line was replaced by ••••.
    masked: bool = False
    # The line was longer than the limit and cut.
    clipped: bool = False


class SourceExcerpt(BaseModel):
    scan_id: UUID
    version: str | None = None
    file: str | None = None
    address: str | None = None
    available: bool = False
    reason: ExcerptReason | None = None
    start_line: int | None = None
    end_line: int | None = None
    highlight_start: int | None = None
    highlight_end: int | None = None
    total_lines: int | None = None
    lines: list[ExcerptLine] = Field(default_factory=list)
    # The cited range was longer than the limit; only its first lines are returned.
    truncated: bool = False
