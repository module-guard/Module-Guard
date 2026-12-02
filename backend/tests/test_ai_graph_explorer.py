from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.schemas.graph import GraphEdgeResponse, GraphNodeResponse, GraphResponse
from app.services.ai_evidence import EvidenceStatus, validate_references
from app.services.ai_graph_explorer import GraphExplorer


def sample_graph():
    return GraphResponse(
        nodes=[
            GraphNodeResponse(
                id=i,
                address=i,
                type="RESOURCE",
                metadata={"secret": "hidden"},
                file_path="main.tf",
                line_start=1,
                line_end=10,
            )
            for i in ("a", "b")
        ],
        edges=[
            GraphEdgeResponse(
                id=uuid4(),
                source="a",
                target="b",
                target_address="b",
                type="REFERENCES",
                expression="secret",
                attribute_name=None,
                metadata={},
            )
        ],
    )


def test_graph_tools_are_bounded_and_exclude_metadata():
    tool = GraphExplorer(sample_graph(), max_calls=2, max_depth=1)
    assert "secret" not in str(tool.get_resource("a"))
    result = tool.get_neighbors("a")
    assert len(result["nodes"]) == 2
    assert "secret" not in str(result)
    with pytest.raises(ValueError, match="limit"):
        tool.get_resource("b")
    with pytest.raises(ValueError, match="invalid"):
        GraphExplorer(sample_graph(), max_depth=1).get_neighbors("a", depth=2)


def test_evidence_requires_scan_scoped_checkov_and_recorded_source_span():
    scan_id, other_scan, finding_id = uuid4(), uuid4(), uuid4()
    finding = SimpleNamespace(id=finding_id, scan_id=scan_id, scanner="checkov", resource="a")

    def check(scan, path, file, start, end, ids):
        return validate_references(
            sample_graph(), path, scan, [finding], file, start, end, ids
        ).status

    assert check(scan_id, ["a", "b"], "main.tf", 2, 4, [finding_id]) == EvidenceStatus.UNVERIFIED
    assert check(other_scan, ["a"], "main.tf", 2, 4, [finding_id]) == EvidenceStatus.REJECTED
    assert check(scan_id, ["a"], "main.tf", 2, 11, [finding_id]) == EvidenceStatus.REJECTED
    assert check(scan_id, ["a"], "main.tf", 2, 4, []) == EvidenceStatus.UNVERIFIED
    assert check(scan_id, ["b", "a"], "main.tf", 2, 4, [finding_id]) == EvidenceStatus.REJECTED


def test_unrelated_finding_is_not_treated_as_valid_path_evidence():
    scan_id, finding_id = uuid4(), uuid4()
    finding = SimpleNamespace(id=finding_id, scan_id=scan_id, scanner="checkov", resource="other")
    result = validate_references(
        sample_graph(), ["a", "b"], scan_id, [finding], "main.tf", 2, 4, [finding_id]
    )
    assert result.status == EvidenceStatus.UNVERIFIED
    assert result.reasons == ("finding_not_linked_to_path",)
