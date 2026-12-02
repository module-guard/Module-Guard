from uuid import uuid4

from app.schemas.graph import GraphEdgeResponse, GraphNodeResponse, GraphResponse
from app.services.ai_evidence import EvidenceStatus, validate_graph_path


def test_graph_path_validation():
    graph = GraphResponse(
        nodes=[
            GraphNodeResponse(id=address, address=address, type="RESOURCE", metadata={})
            for address in ("a", "b", "c")
        ],
        edges=[
            GraphEdgeResponse(
                id=uuid4(),
                source="a",
                target="b",
                target_address="b",
                type="REFERENCES",
                expression=None,
                attribute_name=None,
                metadata={},
            )
        ],
    )
    assert validate_graph_path(graph, ["a", "b"]).status == EvidenceStatus.VERIFIED
    assert validate_graph_path(graph, []).status == EvidenceStatus.UNVERIFIED
    assert validate_graph_path(graph, ["a", "missing"]).status == EvidenceStatus.REJECTED
    assert validate_graph_path(graph, ["b", "a"]).status == EvidenceStatus.REJECTED
    assert validate_graph_path(graph, ["a", "b", "c"]).status == EvidenceStatus.REJECTED
