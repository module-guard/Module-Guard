"""Deterministic graph-reference checks for future AI analysis integration.

Callers must first authorize the scan and load its graph; this module does not
perform authorization, validate source contents, or establish vulnerability.
"""

from dataclasses import dataclass
from enum import StrEnum

from app.schemas.graph import GraphResponse


class EvidenceStatus(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class GraphEvidenceResult:
    status: EvidenceStatus
    reasons: tuple[str, ...]


def validate_graph_path(graph: GraphResponse, path: list[str]) -> GraphEvidenceResult:
    """Check directed graph references only, not the truth of a risk claim."""
    if not path:
        return GraphEvidenceResult(EvidenceStatus.UNVERIFIED, ("empty_path",))
    nodes = {node.id for node in graph.nodes}
    if any(node not in nodes for node in path):
        return GraphEvidenceResult(EvidenceStatus.REJECTED, ("unknown_node",))
    edges = {(edge.source, edge.target) for edge in graph.edges if edge.target is not None}
    if any((source, target) not in edges for source, target in zip(path, path[1:])):
        return GraphEvidenceResult(EvidenceStatus.REJECTED, ("missing_directed_edge",))
    return GraphEvidenceResult(EvidenceStatus.VERIFIED, ())


def validate_references(
    graph, path, scan_id, findings, source_file, line_start, line_end, finding_ids
):
    """Validate references against pre-authorized, scan-scoped records only.

    This checks recorded source spans, not snapshot contents or vulnerability truth.
    """
    result = validate_graph_path(graph, path)
    if result.status != EvidenceStatus.VERIFIED:
        return result
    nodes = {node.id: node for node in graph.nodes}
    if any(nodes[node].type == "UNRESOLVED" for node in path):
        return GraphEvidenceResult(EvidenceStatus.REJECTED, ("unresolved_node",))
    if not source_file or line_start is None or line_end is None or not finding_ids:
        return GraphEvidenceResult(EvidenceStatus.UNVERIFIED, ("missing_evidence",))
    if line_start < 1 or line_end < line_start:
        return GraphEvidenceResult(EvidenceStatus.REJECTED, ("invalid_source_span",))
    if not any(
        node.file_path == source_file
        and node.line_start is not None
        and node.line_end is not None
        and node.line_start <= line_start <= line_end <= node.line_end
        for node in (nodes[node_id] for node_id in path)
    ):
        return GraphEvidenceResult(EvidenceStatus.REJECTED, ("unknown_source_span",))
    indexed = {
        str(f.id): f for f in findings if f.scan_id == scan_id and f.scanner.lower() == "checkov"
    }
    if any(str(finding_id) not in indexed for finding_id in finding_ids):
        return GraphEvidenceResult(EvidenceStatus.REJECTED, ("unknown_finding",))
    # Existence in the same scan alone does not connect a finding to this path.
    addresses = {nodes[node_id].address for node_id in path}
    for finding_id in finding_ids:
        finding = indexed[str(finding_id)]
        if getattr(finding, "resource", None) not in addresses:
            return GraphEvidenceResult(EvidenceStatus.UNVERIFIED, ("finding_not_linked_to_path",))
    # Metadata alone does not verify snapshot contents or caller authorization.
    return GraphEvidenceResult(EvidenceStatus.UNVERIFIED, ("source_and_access_not_checked",))
