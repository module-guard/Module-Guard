"""Line-by-line content difference of one changed file between a version and its parent (#67 item 10)."""

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.lineage import FileChangeKind, LineageRef

ContentDiffReason = Literal[
    "NO_VISIBLE_PARENT",  # no parent, or one the viewer cannot see (never told apart)
    "MISSING_MANIFEST",
    "FORMAT_MISMATCH",
    "NOT_CHANGED",  # the path is not a changed file of this version
    "SOURCE_UNAVAILABLE",  # a side's stored source is gone or cannot be verified
    "SOURCE_MISMATCH",  # a stored side no longer matches the hash recorded for it
    "FILE_TOO_LARGE",
    "NOT_TEXT",
]


class DiffLine(BaseModel):
    kind: Literal["context", "add", "del"]
    old_number: int | None = None
    new_number: int | None = None
    text: str
    # A secret-looking value on this line was replaced by ••••.
    masked: bool = False


class DiffHunk(BaseModel):
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    lines: list[DiffLine] = Field(default_factory=list)


class LineageContentDiff(BaseModel):
    ref: LineageRef
    parent: LineageRef | None = None
    path: str
    change: FileChangeKind | None = None
    # False: no content is returned and `reason` says why. Nothing is ever generated.
    available: bool = False
    reason: ContentDiffReason | None = None
    additions: int = 0
    deletions: int = 0
    hunks: list[DiffHunk] = Field(default_factory=list)
    # The diff was longer than the line limit; only its beginning is returned.
    truncated: bool = False
