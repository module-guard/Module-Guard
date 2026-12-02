"""GET .../lineage/diff/content: real stored sources, both sides verified (#67 item 10)."""

from conftest import MODULE, prepare, publish, sign_in, wait_terminal
from sqlalchemy import select

from app.models import ModuleVersion

V1 = {
    **MODULE,
    "main.tf": "\n".join(
        ["# network", 'resource "aws_vpc" "main" {', '  cidr_block = "10.0.0.0/16"', "}"]
    )
    + "\n",
    "README.md": "# demo\nold readme\n",
}
V2 = {k: v for k, v in V1.items() if k != "README.md"}
V2["main.tf"] = (
    "\n".join(
        [
            "# network",
            'resource "aws_vpc" "main" {',
            '  cidr_block = "10.1.0.0/16"',
            '  db_password = "example-db-password"',
            "}",
        ]
    )
    + "\n"
)
V2["extra.tf"] = 'output "id" {\n  value = aws_vpc.main.id\n}\n'
BASE = "/api/repositories/alice/demo/lineage"


def new_version(client, entries):
    upload = prepare(client, entries)["upload_id"]
    created = client.post("/api/repositories/demo/versions", json={"upload_id": upload})
    assert created.status_code == 201, created.text
    wait_terminal(client, created.json()["scan_id"])


def two_versions(stack, sessions, visibility="PUBLIC"):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "demo", V1, visibility=visibility)
    new_version(client, V2)
    return client


def content(client, path, **params):
    response = client.get(BASE + "/diff/content", params={"path": path, **params})
    assert response.status_code == 200, response.text
    return response.json()


def flat(body):
    return [
        (line["kind"], line["old_number"], line["new_number"], line["text"])
        for hunk in body["hunks"]
        for line in hunk["lines"]
    ]


def test_a_modified_file_has_the_exact_line_diff(stack, sessions):
    client = two_versions(stack, sessions)
    listed = {f["path"]: f["change"] for f in client.get(BASE + "/diff").json()["files"]}
    assert listed == {"main.tf": "MODIFIED", "README.md": "REMOVED", "extra.tf": "ADDED"}
    body = content(client, "main.tf")
    assert body["available"] is True and body["reason"] is None and body["change"] == "MODIFIED"
    assert (body["additions"], body["deletions"]) == (2, 1)
    assert body["ref"]["version"] == "v2" and body["parent"]["version"] == "v1"
    lines = flat(body)
    assert ("del", 3, None, '  cidr_block = "10.0.0.0/16"') in lines
    assert ("add", None, 3, '  cidr_block = "10.1.0.0/16"') in lines
    assert ("context", 1, 1, "# network") in lines


def test_added_and_removed_files_are_all_additions_or_all_deletions(stack, sessions):
    client = two_versions(stack, sessions)
    added = content(client, "extra.tf")
    assert added["change"] == "ADDED" and added["deletions"] == 0 and added["additions"] == 3
    assert all(kind == "add" and old is None for kind, old, _, _ in flat(added))
    removed = content(client, "README.md")
    assert (
        removed["change"] == "REMOVED" and removed["additions"] == 0 and removed["deletions"] == 2
    )
    assert [text for _, _, _, text in flat(removed)] == ["# demo", "old readme"]


def test_secret_looking_values_are_masked_in_the_diff(stack, sessions):
    client = two_versions(stack, sessions)
    body = content(client, "main.tf")
    assert "example-db-password" not in str(body)
    masked = [line for hunk in body["hunks"] for line in hunk["lines"] if line["masked"]]
    assert masked and masked[0]["text"].startswith("  db_password")


def test_only_changed_files_can_be_diffed_and_nothing_leaks_for_other_paths(stack, sessions):
    client = two_versions(stack, sessions)
    for path in (
        "variables.tf",
        "nope.tf",
        "../../etc/passwd",
        "/main.tf",
        ".git/config",
        "main.tf\x00",
    ):
        body = content(client, path)
        assert (body["available"], body["reason"], body["hunks"]) == (False, "NOT_CHANGED", []), (
            path
        )
    assert client.get(BASE + "/diff/content").status_code == 422  # path is required
    assert client.get(BASE + "/diff/content", params={"path": ""}).status_code == 422


def test_the_first_version_has_no_parent_to_compare_with(stack, sessions):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "demo", V1)
    body = content(client, "main.tf")
    assert (body["available"], body["reason"], body["parent"]) == (False, "NO_VISIBLE_PARENT", None)


def test_an_older_version_can_be_chosen(stack, sessions):
    client = two_versions(stack, sessions)
    body = content(client, "main.tf", version="v1")
    assert body["available"] is False and body["reason"] == "NO_VISIBLE_PARENT"
    assert content(client, "main.tf", version="v2")["available"] is True


def test_a_tampered_or_missing_parent_source_is_never_diffed(stack, sessions, settings):
    client = two_versions(stack, sessions)
    with sessions() as session:
        parent = session.scalar(select(ModuleVersion).where(ModuleVersion.version == "v1"))
        path = settings.snapshot_root / f"{parent.snapshot_sha256}.tar.gz"
    original = path.read_bytes()
    path.write_bytes(original[:-6] + b"broken")
    body = content(client, "main.tf")
    assert body["available"] is False and body["hunks"] == []
    assert body["reason"] in {"SOURCE_MISMATCH", "SOURCE_UNAVAILABLE"}
    # The file list from the recorded manifests still works: the comparison itself survives.
    assert client.get(BASE + "/diff").json()["comparison"]["status"] == "CHANGED"
    path.unlink()
    assert content(client, "main.tf")["reason"] == "SOURCE_UNAVAILABLE"
    path.write_bytes(original)
    assert content(client, "main.tf")["available"] is True


def test_a_long_diff_is_cut_and_marked(stack, sessions):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "demo", {**V1, "big.tf": "\n".join(f"# a{n}" for n in range(600)) + "\n"})
    new_version(client, {**V1, "big.tf": "\n".join(f"# b{n}" for n in range(600)) + "\n"})
    body = content(client, "big.tf")
    assert body["available"] and body["truncated"] is True
    assert len(flat(body)) == 400


def test_private_repositories_stay_private(stack, sessions):
    client = two_versions(stack, sessions, visibility="PRIVATE")
    assert content(client, "main.tf")["available"] is True  # the owner
    client.cookies.clear()
    assert client.get(BASE + "/diff/content", params={"path": "main.tf"}).status_code == 404
    sign_in(client, sessions, "mallory", 2)
    assert client.get(BASE + "/diff/content", params={"path": "main.tf"}).status_code == 404


def test_the_content_diff_is_rate_limited_per_caller(stack, sessions):
    client = stack(usage_previews_per_hour=2)
    sign_in(client, sessions, "alice", 1)
    publish(client, "demo", V1)
    new_version(client, V2)
    codes = [
        client.get(BASE + "/diff/content", params={"path": "main.tf"}).status_code for _ in range(4)
    ]
    assert codes == [200, 200, 429, 429]
