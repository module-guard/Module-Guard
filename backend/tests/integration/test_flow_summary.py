"""GET /api/scans/{id}/flow-summary against real analysed scans (#67 item 5)."""

from fastapi.testclient import TestClient
from test_graph_api import service_for

from app.main import create_app


def scanned(sessions, settings, report, fixture):
    service = service_for(sessions, settings, report, fixture)
    accepted = service.create("https://github.com/org/repo")
    service.run(accepted.scan_id)
    return service, accepted.scan_id


def all_flows(client, base, **params):
    edges, offset = [], 0
    while True:
        page = client.get(base + "/flows", params={**params, "limit": 50, "offset": offset}).json()
        edges += page["edges"]
        if len(page["edges"]) < 50:
            return edges
        offset += 50


def test_summary_covers_every_flow_and_forms_real_chains(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report, "data_flow/module_input")
    with TestClient(create_app(settings, sessions, service)) as client:
        base = f"/api/scans/{scan_id}"
        body = client.get(base + "/flow-summary").json()
        flows = all_flows(client, base)
        assert body["total_flows"] == body["analyzed_flows"] == len(flows) == 3
        assert body["truncated"] is False
        assert body["summary"] == client.get(base + "/flows").json()["summary"]
        links = body["links"]
        assert links and all(link["value"] >= 1 for link in links)
        # Every flow contributes at least one first band and one second band.
        assert sum(link["value"] for link in links if link["col"] == 0) >= len(flows)
        assert sum(link["value"] for link in links if link["col"] == 1) >= len(flows)
        first = {(link["source"], link["target"]) for link in links if link["col"] == 0}
        second = {(link["source"], link["target"]) for link in links if link["col"] == 1}
        # The chain var.bootstrap -> local.encoded -> module input is a join on a real entity.
        assert ("var.*", "local.*") in first
        assert any(via == "local.*" for via, _ in second)
        # A second band always starts where a first band ended.
        assert {via for via, _ in second} <= {via for _, via in first}


def test_filters_match_the_flow_list_and_unknown_scans_are_404(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report, "data_flow/module_input")
    with TestClient(create_app(settings, sessions, service)) as client:
        base = f"/api/scans/{scan_id}"
        for params in (
            {"source": "var.bootstrap"},
            {"edge_type": "PASSES_TO_MODULE_INPUT"},
            {"target": "module.compute.aws_instance.web.user_data"},
            {"source": "nope"},
        ):
            body = client.get(base + "/flow-summary", params=params).json()
            assert body["total_flows"] == len(all_flows(client, base, **params)), params
            if not body["total_flows"]:
                assert body["links"] == []
        missing = "00000000-0000-4000-8000-000000000000"
        assert client.get(f"/api/scans/{missing}/flow-summary").status_code == 404


def test_opaque_flows_stay_in_the_summary(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report, "data_flow/nested_outputs")
    with TestClient(create_app(settings, sessions, service)) as client:
        body = client.get(f"/api/scans/{scan_id}/flow-summary").json()
        listed = client.get(f"/api/scans/{scan_id}/flows").json()
        assert body["total_flows"] == listed["summary"]["total_flows"]
        if listed["summary"]["opaque_external_flows"]:
            assert any(link["kind"] == "opaque" for link in body["links"])


def test_groups_list_the_addresses_behind_each_band(sessions, settings, report):
    service, scan_id = scanned(sessions, settings, report, "data_flow/module_input")
    with TestClient(create_app(settings, sessions, service)) as client:
        base = f"/api/scans/{scan_id}"
        body = client.get(base + "/flow-summary").json()
        listed = client.get(base + "/flows").json()
        addresses = {n["address"] for n in listed["nodes"]}
        groups = {g["label"]: g for g in body["groups"]}
        labels = {link["source"] for link in body["links"]} | {
            link["target"] for link in body["links"]
        }
        assert set(groups) == labels
        for group in groups.values():
            assert group["address_count"] >= len(group["addresses"]) >= 0
            assert set(group["addresses"]) <= addresses
        # A group with exactly one address gives that exact address (usable as an exact filter).
        assert (
            groups["var.*"]["addresses"] == ["var.bootstrap"]
            and groups["var.*"]["address_count"] == 1
        )
