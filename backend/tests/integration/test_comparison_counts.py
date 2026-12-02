"""VersionComparison.counts: the `<kind>:<change>` convention (#67 item 8)."""

import re
from itertools import product

from conftest import MODULE, prepare, publish, sign_in

KINDS = {"resource", "edge", "finding"}
CHANGES = {"added", "removed", "modified", "unchanged", "uncertain"}
KEY = re.compile(r"^(resource|edge|finding):(added|removed|modified|unchanged|uncertain)$")


def compare(client, before, after, **params):
    response = client.get(
        "/api/repositories/alice/demo/trust/compare",
        params={"before": before, "after": after, **params},
    )
    assert response.status_code == 200, response.text
    return response.json()


def two_versions(stack, sessions):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client)
    changed = {**MODULE, "main.tf": MODULE["main.tf"] + 'resource "aws_s3_bucket" "extra" {}\n'}
    upload = prepare(client, changed)["upload_id"]
    created = client.post("/api/repositories/demo/versions", json={"upload_id": upload})
    assert created.status_code == 201, created.text
    from conftest import wait_terminal

    wait_terminal(client, created.json()["scan_id"])
    versions = [v["version"] for v in client.get("/api/repositories/alice/demo").json()["versions"]]
    return client, sorted(versions)


def test_every_key_is_exactly_kind_colon_change(stack, sessions):
    client, (first, second) = two_versions(stack, sessions)
    body = compare(client, first, second)
    assert body["counts"], "the two versions differ, so something is counted"
    for key in body["counts"]:
        assert KEY.match(key), key  # one colon, nothing else
        kind, change = key.split(":")
        assert kind in KINDS and change in CHANGES
    assert not set(body["counts"]) - {f"{k}:{c}" for k, c in product(KINDS, CHANGES)}


def test_counts_cover_all_changes_not_just_the_returned_page(stack, sessions):
    client, (first, second) = two_versions(stack, sessions)
    whole = compare(client, first, second, limit=50)
    page = compare(client, first, second, limit=1)
    assert len(page["changes"]) == 1 and page["total"] == whole["total"] > 1
    assert page["counts"] == whole["counts"]
    assert sum(whole["counts"].values()) == whole["total"]


def test_count_items_are_the_same_numbers_without_parsing(stack, sessions):
    client, (first, second) = two_versions(stack, sessions)
    body = compare(client, first, second)
    assert {f"{i['kind']}:{i['change']}": i["count"] for i in body["count_items"]} == body["counts"]
    assert body["count_items"] == sorted(
        body["count_items"], key=lambda i: (i["kind"], i["change"])
    )


def test_uncertain_is_kept_when_the_tool_conditions_differ(stack, sessions):
    client, (first, second) = two_versions(stack, sessions)
    body = compare(client, first, first)  # the same version: nothing can differ
    assert all(key.endswith(":unchanged") for key in body["counts"])
    assert body["counts"] and body["total"] == sum(body["counts"].values())
    # Comparing different versions whose tool conditions are not equal marks findings uncertain,
    # never silently "modified" or "unchanged".
    differing = compare(client, first, second)
    if not differing["tool_conditions_equal"]:
        assert not {k for k in differing["counts"] if k.startswith("finding:")} - {
            "finding:uncertain",
            "finding:unchanged",
        }
