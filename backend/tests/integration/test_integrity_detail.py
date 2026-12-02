"""The module detail and /integrity describe a version's integrity the same way (#67 item 7)."""

from conftest import publish, register, sign_in

SOURCE = {
    "variables.tf": 'variable "name" {\n type = string\n default = ""\n}\n',
    "main.tf": 'resource "null_resource" "example" {}\n',
    "README.md": "hello",
}
BASE = "/api/repositories/alice/module"


def both(client):
    detail = client.get(BASE).json()["version"]["integrity"]
    direct = client.get(BASE + "/integrity").json()
    return detail, direct


def test_detail_and_integrity_agree_field_by_field_for_an_upload(stack, sessions):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "module", SOURCE)
    detail, direct = both(client)
    assert detail == direct
    # The default ZIP hash is in the detail too (it used to be missing there).
    assert detail["zip_sha256"] and detail["artifact_integrity_status"] == "VERIFIED"
    assert detail["integrity_status"] == "VERIFIED" and detail["download_allowed"] is True


def test_an_upload_has_no_commit_and_says_why(stack, sessions):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "module", SOURCE)
    detail, direct = both(client)
    for info in (detail, direct):
        assert info["source_commit_sha"] is None
        assert info["source_commit_status"] == "NOT_APPLICABLE"
    # The versions list stays light: it carries the stored status, not a per-version ZIP lookup.
    listed = client.get(BASE).json()["versions"][0]["integrity"]
    assert listed["source_commit_status"] == "NOT_APPLICABLE"


def test_a_github_import_records_its_commit(stack, sessions):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    report = client.post("/api/uploads/github", json={"url": "https://github.com/org/demo"}).json()
    created = register(client, report["upload_id"], "module")
    assert created.status_code == 201, created.text
    from conftest import wait_terminal

    wait_terminal(client, created.json()["scan_id"])
    detail, direct = both(client)
    assert detail == direct
    assert detail["source_commit_sha"] == "c" * 40 and detail["source_commit_status"] == "PRESENT"


def test_a_tampered_snapshot_is_not_verified_in_either_view(stack, sessions):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "module", SOURCE)
    before = client.get(BASE + "/integrity").json()
    path = client.scans.snapshot_store.path(before["snapshot_sha256"])
    original = path.read_bytes()
    path.write_bytes(original + b"tampered")
    assert client.post(BASE + "/integrity/verify").status_code == 409
    path.write_bytes(original)
    detail, direct = both(client)
    assert detail == direct
    assert detail["integrity_status"] == "MISMATCH" and detail["download_allowed"] is False


def test_an_unfinished_version_is_never_called_verified(stack, sessions):
    from unittest.mock import Mock

    client = stack(dispatcher=Mock())  # the scan is never run
    sign_in(client, sessions, "alice", 1)
    from conftest import prepare

    created = register(client, prepare(client, SOURCE)["upload_id"], "module")
    assert created.status_code == 201
    page = client.get(BASE).json()
    assert page["version"] is None or page["version"]["integrity"]["download_allowed"] is False
