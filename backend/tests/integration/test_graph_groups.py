"""GET /api/scans/{id}/graph/groups: database-side group counts (#67 item 6)."""

import shutil
from collections import Counter

from conftest import FIXTURES, FixtureCollector, FixtureScanner
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import GraphEdge, ParsedEntity
from app.models.enums import ScanStatus
from app.services.scan_service import ScanService


class GraphCollector(FixtureCollector):
    def __init__(self, fixture="dependency_graph/basic"):
        self.fixture = fixture

    def collect(self, source, destination):
        result = super().collect(source, destination)
        (destination / "main.tf").unlink()
        shutil.copytree(FIXTURES / self.fixture, destination, dirs_exist_ok=True)
        return result


def scanned(sessions, settings, report, fixture="dependency_graph/basic"):
    service = ScanService(sessions, settings, GraphCollector(fixture), FixtureScanner(report))
    accepted = service.create("https://github.com/org/repo")
    service.run(accepted.scan_id)
    return service, accepted.scan_id


def test_groups_match_the_stored_graph_exactly(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report)
    with TestClient(create_app(settings, sessions, service)) as client:
        response = client.get(f"/api/scans/{scan_id}/graph/groups")
        assert response.status_code == 200, response.text
        body = response.json()
        with sessions() as session:
            entities = list(
                session.scalars(select(ParsedEntity).where(ParsedEntity.scan_id == scan_id))
            )
        kinds = Counter(
            (
                str(e.entity_type),
                e.resource_type if str(e.entity_type) in ("RESOURCE", "DATA") else None,
            )
            for e in entities
        )
        # Every entity is in exactly one group and the totals add up: nothing is dropped.
        assert body["total_nodes"] == len(entities) == sum(g["node_count"] for g in body["groups"])
        assert body["group_count"] == len(body["groups"]) == len(kinds)
        assert body["omitted_groups"] == 0 and body["omitted_nodes"] == 0
        counts = {
            (
                g["entity_type"],
                g["resource_type"] if g["entity_type"] in ("RESOURCE", "DATA") else None,
            ): g["node_count"]
            for g in body["groups"]
        }
        assert counts == dict(kinds)
        # Largest first, ties by label.
        order = [(-g["node_count"], g["label"]) for g in body["groups"]]
        assert order == sorted(order)
        labels = {g["label"] for g in body["groups"]}
        assert "var.*" in labels and "output.*" in labels
        assert all(g["label"].endswith(".*") or g["label"] == "root" for g in body["groups"])


def test_edge_counts_follow_the_dependency_edges_not_the_flow_edges(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report)
    with TestClient(create_app(settings, sessions, service)) as client:
        body = client.get(f"/api/scans/{scan_id}/graph/groups").json()
        graph = client.get(f"/api/scans/{scan_id}/graph").json()
        # The full graph endpoint also excludes flow edges, so both views agree.
        assert body["total_edges"] == len(graph["edges"])
        unresolved = [
            e
            for e in graph["edges"]
            if e["target"] is None or str(e["target"]).startswith("unresolved:")
        ]
        assert body["unresolved_edges"] == len(unresolved)
        assert sum(g["outgoing_edges"] for g in body["groups"]) == body["total_edges"]
        assert (
            sum(g["incoming_edges"] for g in body["groups"])
            == body["total_edges"] - body["unresolved_edges"]
        )
        with sessions() as session:
            stored = session.scalars(select(GraphEdge).where(GraphEdge.scan_id == scan_id)).all()
        assert (
            len(stored) >= body["total_edges"]
        )  # flow edges exist in storage but are not counted here


def test_limit_folds_the_rest_into_omitted_counts(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report)
    with TestClient(create_app(settings, sessions, service)) as client:
        everything = client.get(f"/api/scans/{scan_id}/graph/groups").json()
        assert everything["group_count"] >= 2
        one = client.get(f"/api/scans/{scan_id}/graph/groups", params={"limit": 1}).json()
        assert len(one["groups"]) == 1
        assert one["groups"][0] == everything["groups"][0]
        assert one["omitted_groups"] == everything["group_count"] - 1
        assert one["groups"][0]["node_count"] + one["omitted_nodes"] == everything["total_nodes"]
        assert (
            client.get(f"/api/scans/{scan_id}/graph/groups", params={"limit": 0}).status_code == 422
        )
        assert (
            client.get(f"/api/scans/{scan_id}/graph/groups", params={"limit": 101}).status_code
            == 422
        )


def test_groups_respect_scan_visibility_and_unknown_scans(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report)
    with TestClient(create_app(settings, sessions, service)) as client:
        assert client.get(f"/api/scans/{scan_id}").json()["status"] == ScanStatus.COMPLETED
        missing = "00000000-0000-4000-8000-000000000000"
        assert client.get(f"/api/scans/{missing}/graph/groups").status_code == 404
