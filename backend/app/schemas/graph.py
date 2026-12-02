from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.parsers.domain import EntityType
from app.schemas.analysis import AnalysisSummary


class EntityResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    scan_id: UUID
    entity_type: EntityType
    address: str
    name: str
    resource_type: str | None
    file_path: str
    line_start: int | None
    line_end: int | None
    attributes: dict[str, Any]
    metadata: dict[str, Any] = Field(validation_alias=AliasChoices("entity_metadata", "metadata"))
    created_at: datetime


class GraphNodeResponse(BaseModel):
    id: str
    address: str
    type: str
    metadata: dict[str, Any]
    module_path: list[str] = Field(default_factory=list)
    name: str | None = None
    resource_type: str | None = None
    file_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None


class GraphEdgeResponse(BaseModel):
    id: UUID
    source: str
    target: str | None
    target_address: str | None
    type: str
    expression: str | None
    attribute_name: str | None
    metadata: dict[str, Any]


class GraphResponse(BaseModel):
    schema_version: int = 1
    analysis: AnalysisSummary | None = None
    nodes: list[GraphNodeResponse]
    edges: list[GraphEdgeResponse]


class GraphNeighborhoodResponse(BaseModel):
    schema_version: int = 1
    center: str
    depth: int
    direction: Literal["both", "out", "in"]
    truncated: bool
    nodes: list[GraphNodeResponse]
    edges: list[GraphEdgeResponse]


class ModuleDependency(BaseModel):
    address: str
    source: str | None
    source_type: str
    version: str | None
    version_type: str
    ref: str | None
    ref_type: str
    immutable: bool
    module_path: list[str]
    expansion: str


class ProviderDependency(BaseModel):
    address: str
    name: str
    source: str | None
    version: str | None
    version_type: str
    module_path: list[str]
    aliases: list[str]
    official: bool = False
    version_pinned: bool = False


class DependencyResponse(BaseModel):
    modules: list[ModuleDependency]
    providers: list[ProviderDependency]
    analysis: AnalysisSummary | None = None


class GraphGroup(BaseModel):
    """Entities of one kind: all resources of one type, all variables, all outputs, and so on."""

    key: str
    # "aws_subnet.*", "var.*", "output.*", "module.*", "data.aws_azs.*", "provider.*", ...
    label: str
    entity_type: str
    resource_type: str | None = None
    node_count: int
    # Dependency edges leaving / entering a member of this group (flow edges excluded).
    outgoing_edges: int
    incoming_edges: int


class GraphGroupsResponse(BaseModel):
    """Counts only: the groups of a scan's dependency graph, largest first."""

    total_nodes: int
    total_edges: int
    # Edges whose target is not a declared entity (kept out of every group's incoming count).
    unresolved_edges: int
    group_count: int
    groups: list[GraphGroup]
    # Groups beyond `limit`, so the sum of shown + omitted always equals the totals.
    omitted_groups: int = 0
    omitted_nodes: int = 0
