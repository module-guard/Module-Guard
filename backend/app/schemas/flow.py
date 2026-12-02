from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class FlowNode(BaseModel):
    id: str
    address: str
    entity_id: str | None = None
    entity_address: str | None = None
    entity_type: str = "UNRESOLVED"
    attribute_path: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    # Lifted from metadata (the endpoint) for graph rendering; metadata is unchanged.
    source_category: str | None = None
    sink_category: str | None = None
    opaque: bool = False
    external: bool = False
    resolved: bool = True
    sensitive_input: bool = False


class FlowEdgeResponse(BaseModel):
    id: UUID
    source: str
    target: str
    type: str
    expression: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class FlowResponse(BaseModel):
    nodes: list[FlowNode]
    edges: list[FlowEdgeResponse]
    # Counts cover all matching edges, before pagination.
    summary: dict[str, int]
    limit: int
    offset: int


class EntityFlowResponse(BaseModel):
    entity: str
    upstream: list[FlowEdgeResponse]
    downstream: list[FlowEdgeResponse]
    truncated: bool = False
    # Both endpoints of every upstream/downstream edge, deduplicated by address.
    nodes: list[FlowNode] = Field(default_factory=list)


class FlowTraceResponse(BaseModel):
    found: bool
    paths: list[list[FlowNode]]
    path_edge_ids: list[list[UUID]]
    # Same order and lengths as path_edge_ids.
    path_edges: list[list[FlowEdgeResponse]] = Field(default_factory=list)
    truncated: bool = False
    explored_steps: int = 0
    max_depth: int


class FlowLink(BaseModel):
    """One band of the data-flow Sankey: `value` real flow paths from `source` to `target`.

    col 0: source group -> the group of the entity the flow reaches ("via");
    col 1: that entity group -> the group the flow continues to, or "여기서 끝" when nothing
    continues, or the opaque group when the flow leaves the analysed code.
    """

    col: int
    source: str
    target: str
    value: int
    kind: Literal["normal", "source", "opaque"] = "normal"


class FlowGroup(BaseModel):
    """The node addresses behind one Sankey group, so a click can be turned into an exact filter."""

    label: str
    # Distinct flow-endpoint addresses in this group among the matching flows.
    address_count: int
    # The first few (sorted). With address_count == 1 this is the one exact address.
    addresses: list[str] = Field(default_factory=list)


class FlowChainSummary(BaseModel):
    """Two-step chains joined on entity address, computed on the server for every matching flow."""

    # Flows matching the filters (all of them).
    total_flows: int
    # Flows the links were built from; fewer than total_flows only when `truncated`.
    analyzed_flows: int
    truncated: bool = False
    links: list[FlowLink] = Field(default_factory=list)
    groups: list[FlowGroup] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)
