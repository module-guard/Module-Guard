"""Two-step data-flow chains for the Sankey, built only from real flow edges (#67 item 5).

A flow edge ends at an entity; when another flow edge starts at that same entity the entity is
the "via" step of a real chain. Nothing is invented: a flow with no continuation stays a flow
that "ends here", and flows that leave the analysed code are kept in their own opaque group.
This is the server version of what the frontend used to compute after downloading every page.
"""

import re

from app.schemas.flow import FlowEdgeResponse, FlowGroup, FlowLink, FlowNode

ENDS_HERE = "여기서 끝"
OPAQUE = "외부 불투명·해석 불가"
_PREFIXED = re.compile(r"^(var|data|local|output|module)\.")


def group_of(address: str) -> str:
    """The group an address belongs to: var.*, output.*, module.*, or its first segment."""
    match = _PREFIXED.match(address)
    if match:
        return "module.*" if match[1] == "module" else f"{match[1]}.*"
    first = address.split(".")[0]
    return f"{first}.*" if first else address


def flow_links(edges: list[FlowEdgeResponse], nodes: dict[str, FlowNode]) -> list[FlowLink]:
    def entity(address: str) -> str:
        node = nodes.get(address)
        if node is not None and node.entity_address is not None:
            return node.entity_address
        return ".".join(address.split(".")[:2])

    outgoing: dict[str, list[FlowEdgeResponse]] = {}
    for edge in edges:
        outgoing.setdefault(entity(edge.source), []).append(edge)

    def opaque(edge: FlowEdgeResponse) -> bool:
        metadata = edge.metadata or {}
        target = nodes.get(edge.target)
        return (
            metadata.get("opaque") is True
            or metadata.get("external") is True
            or metadata.get("resolved") is False
            or bool(target and (target.opaque or target.external or target.resolved is False))
        )

    links: dict[tuple, FlowLink] = {}

    def add(col: int, source: str, target: str, kind: str) -> None:
        key = (col, source, target, kind)
        if key in links:
            links[key].value += 1
        else:
            links[key] = FlowLink(col=col, source=source, target=target, value=1, kind=kind)

    for edge in edges:
        via = group_of(entity(edge.target))
        following = [x for x in outgoing.get(entity(edge.target), []) if x.id != edge.id]
        origin = nodes.get(edge.source)
        kind = (
            "opaque"
            if opaque(edge)
            else "source"
            if origin is not None and origin.source_category == "DATA_SOURCE"
            else "normal"
        )
        ends = (
            [OPAQUE if opaque(x) else group_of(x.target) for x in following]
            if following
            else [OPAQUE if opaque(edge) else ENDS_HERE]
        )
        for end in ends:
            band = "opaque" if "불투명" in end else kind
            add(0, group_of(edge.source), via, band)
            add(1, via, end, band)
    return list(links.values())


def flow_groups(
    links: list[FlowLink], nodes: dict[str, FlowNode], keep: int = 5
) -> list[FlowGroup]:
    """Addresses behind every group that appears in `links` (the synthetic end groups have none)."""
    shown = {link.source for link in links} | {link.target for link in links}
    members: dict[str, set[str]] = {label: set() for label in shown}
    for address in nodes:
        label = group_of(address)
        if label in members:
            members[label].add(address)
    return [
        FlowGroup(label=label, address_count=len(found), addresses=sorted(found)[:keep])
        for label, found in sorted(members.items())
    ]
