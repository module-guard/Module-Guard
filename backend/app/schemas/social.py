from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import OriginType, ScanStatus, Visibility


class RepositoryRef(BaseModel):
    owner: str
    name: str


class BadgeInfo(BaseModel):
    """What a card needs to draw the security badge for the newest stored version (or unpublished attempt)."""

    version: str | None
    critical_rules: int
    high_rules: int
    unknown: int
    total: int
    scanned_at: datetime | None
    scan_status: ScanStatus | None = None
    partial_result: bool = False
    scan_id: UUID | None = None
    # Distinct MEDIUM / LOW rules among the module-body findings of `scan_id`, counted the same
    # way as critical_rules / high_rules. None means "not known" (no visible scan): never read
    # it as zero, and never read a count from an unfinished scan as a clean result.
    medium_rules: int | None = None
    low_rules: int | None = None


class RepositoryCard(BaseModel):
    owner: str
    mirror: bool = False
    owner_avatar_url: str | None
    name: str
    description: str | None
    provider: str | None
    visibility: Visibility
    origin_type: OriginType
    # The origin of a fork, when the viewer may see it.
    forked_from: RepositoryRef | None
    star_count: int
    fork_count: int
    updated_at: datetime
    # PENDING and FAILED repositories are only ever returned to their owner.
    state: Literal["PUBLISHED", "PENDING", "FAILED"]
    failure: str | None
    badge: BadgeInfo | None


class RepositoryCount(BaseModel):
    """How many repositories match the same filters as GET /api/repositories (before paging)."""

    total: int


class UserProfile(BaseModel):
    login: str
    # A system account that holds mirrors; nobody signs in to it.
    mirror: bool = False
    name: str | None
    avatar_url: str | None
    is_self: bool
    repository_count: int
    fork_count: int
    star_count: int


class StarState(BaseModel):
    starred: bool
    star_count: int


class ForkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Omitted: the origin's name, or name-1, name-2… when taken.
    name: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    visibility: Visibility = Visibility.PRIVATE


class ForkCreated(BaseModel):
    owner: str
    name: str
    visibility: Visibility
    forked_from: RepositoryRef
