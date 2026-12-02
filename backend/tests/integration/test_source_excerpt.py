"""GET /api/scans/{id}/source-excerpt: real stored source only, safely (#67 item 9)."""

import tarfile
from uuid import UUID

from conftest import MODULE, publish, sign_in

from app.models import ModuleVersion, Scan
from app.services.source_excerpt import mask
from app.uploads.secrets import MASK

MAIN = "\n".join(
    [
        'resource "aws_security_group" "bad_example" {',
        '  name = "x"',
        "}",
        "",
        'resource "aws_s3_bucket" "logs" {',
        '  bucket = "logs"',
        "}",
    ]
)
SECRETS = "\n".join(
    [
        'variable "x" {}',
        "locals {",
        '  db_password = "example-db-password"',
        '  url         = "https://example.com"',
        "}",
    ]
)
LONG = "\n".join(f"# line {n}" for n in range(1, 201))
ENTRIES = {**MODULE, "main.tf": MAIN, "secrets.tf": SECRETS, "long.tf": LONG}


def excerpt(client, scan_id, **params):
    response = client.get(f"/api/scans/{scan_id}/source-excerpt", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def published(stack, sessions, **extra):
    client = stack()
    sign_in(client, sessions, "alice", 1)
    created, _ = publish(client, "vpc", entries=ENTRIES, **extra)
    return client, created["scan_id"]


def test_returns_the_exact_stored_lines_and_marks_the_cited_ones(stack, sessions):
    client, scan = published(stack, sessions)
    body = excerpt(client, scan, file="/main.tf", line=2, context=1)
    assert body["available"] is True and body["reason"] is None
    assert body["file"] == "main.tf" and body["version"] == "v1" and body["total_lines"] == 7
    assert [(row["number"], row["text"], row["highlighted"]) for row in body["lines"]] == [
        (1, 'resource "aws_security_group" "bad_example" {', False),
        (2, '  name = "x"', True),
        (3, "}", False),
    ]
    assert (
        body["highlight_start"],
        body["highlight_end"],
        body["start_line"],
        body["end_line"],
    ) == (2, 2, 1, 3)
    # A relative name, a range and zero context work the same way.
    ranged = excerpt(client, scan, file="main.tf", line=1, end_line=3, context=0)
    assert [row["number"] for row in ranged["lines"]] == [1, 2, 3]
    assert all(row["highlighted"] for row in ranged["lines"])


def test_an_entity_address_resolves_to_its_own_file_and_line(stack, sessions):
    client, scan = published(stack, sessions)
    body = excerpt(client, scan, address="aws_s3_bucket.logs", context=0)
    assert body["available"] and body["address"] == "aws_s3_bucket.logs"
    assert body["file"] == "main.tf" and body["highlight_start"] == 5 and body["highlight_end"] == 7
    assert [row["text"] for row in body["lines"]][0] == 'resource "aws_s3_bucket" "logs" {'
    missing = excerpt(client, scan, address="aws_s3_bucket.nope")
    assert (missing["available"], missing["reason"], missing["lines"]) == (
        False,
        "entity_not_found",
        [],
    )


def test_secret_looking_values_are_masked_but_ordinary_lines_are_not(stack, sessions):
    client, scan = published(stack, sessions)
    body = excerpt(client, scan, file="secrets.tf", line=3, context=1)
    by_number = {row["number"]: row for row in body["lines"]}
    assert by_number[3]["masked"] is True
    assert "example-db-password" not in by_number[3]["text"] and MASK in by_number[3]["text"]
    assert by_number[3]["text"].startswith("  db_password")
    assert by_number[4]["masked"] is False and "https://example.com" in by_number[4]["text"]
    assert "example-db-password" not in str(body)


def test_mask_helper_hides_known_credential_formats_and_flagged_lines():
    text, changed = mask('key = "' + "AKIA" + "ABCDEFGHIJKLMNOP" + '"')
    assert changed and "AKIA" not in text
    text, changed = mask("token: ghp_" + "a" * 36)
    assert changed and "ghp_" not in text
    assert mask('name = "plain"') == ('name = "plain"', False)
    flagged, changed = mask('value = "9f86d081884c7d659a2feaa0c55ad015"', always_quoted=True)
    assert changed and "9f86d081" not in flagged


def test_names_that_are_not_files_of_this_version_are_refused_without_a_trace(stack, sessions):
    client, scan = published(stack, sessions)
    for file in (
        "../../etc/passwd",
        "/etc/passwd",
        "secrets.tf/../main.tf",
        "C:\\Windows\\win.ini",
        ".git/config",
        "nope.tf",
        "main.tf\x00.png",
    ):
        body = excerpt(client, scan, file=file, line=1)
        assert body["available"] is False and body["lines"] == [], file
        assert body["reason"] == "file_not_in_snapshot", file
    assert (
        client.get(
            f"/api/scans/{scan}/source-excerpt", params={"file": "main.tf", "line": 0}
        ).status_code
        == 422
    )
    assert (
        client.get(
            f"/api/scans/{scan}/source-excerpt",
            params={"file": "main.tf", "line": 1, "context": 11},
        ).status_code
        == 422
    )


def test_missing_location_and_out_of_range_lines_say_so(stack, sessions):
    client, scan = published(stack, sessions)
    assert excerpt(client, scan)["reason"] == "no_location"
    assert excerpt(client, scan, file="main.tf")["reason"] == "no_location"
    body = excerpt(client, scan, file="main.tf", line=99)
    assert (body["available"], body["reason"], body["total_lines"]) == (
        False,
        "line_out_of_range",
        7,
    )


def test_a_long_cited_range_is_cut_and_marked(stack, sessions):
    client, scan = published(stack, sessions)
    body = excerpt(client, scan, file="long.tf", line=10, end_line=150, context=10)
    assert body["truncated"] is True
    assert (body["highlight_start"], body["highlight_end"]) == (10, 49)  # 40 cited lines
    assert len(body["lines"]) == 59 and body["lines"][0]["number"] == 1  # 40 cited + 10 + 9 before
    short = excerpt(client, scan, file="long.tf", line=10, end_line=20, context=0)
    assert short["truncated"] is False and len(short["lines"]) == 11


def test_a_changed_snapshot_is_never_read(stack, sessions, settings):
    client, scan = published(stack, sessions)
    assert excerpt(client, scan, file="main.tf", line=1)["available"] is True
    (path,) = list(settings.snapshot_root.glob("*.tar.gz"))
    original = path.read_bytes()
    path.write_bytes(original[:-8] + b"tampered")
    body = excerpt(client, scan, file="main.tf", line=1)
    assert body["available"] is False and body["lines"] == []
    assert body["reason"] in {"integrity_mismatch", "snapshot_unreadable"}
    path.write_bytes(original)
    with sessions() as session:
        version = session.get(ModuleVersion, session.get(Scan, UUID(scan)).module_version_id)
        version.integrity_status = "MISMATCH"
        session.commit()
    again = excerpt(client, scan, file="main.tf", line=1)
    assert (again["available"], again["reason"], again["lines"]) == (
        False,
        "integrity_mismatch",
        [],
    )


def test_private_scans_stay_private(stack, sessions):
    client, scan = published(stack, sessions, visibility="PRIVATE")
    assert excerpt(client, scan, file="main.tf", line=1)["available"] is True  # the owner
    client.cookies.clear()
    assert (
        client.get(
            f"/api/scans/{scan}/source-excerpt", params={"file": "main.tf", "line": 1}
        ).status_code
        == 404
    )
    sign_in(client, sessions, "mallory", 2)
    assert (
        client.get(
            f"/api/scans/{scan}/source-excerpt", params={"file": "main.tf", "line": 1}
        ).status_code
        == 404
    )
    unknown = "00000000-0000-4000-8000-000000000000"
    assert (
        client.get(
            f"/api/scans/{unknown}/source-excerpt", params={"file": "main.tf", "line": 1}
        ).status_code
        == 404
    )


def test_the_excerpt_matches_the_downloadable_file_exactly(stack, sessions, settings):
    client, scan = published(stack, sessions)
    (path,) = list(settings.snapshot_root.glob("*.tar.gz"))
    with tarfile.open(path) as archive:
        stored = archive.extractfile("main.tf").read().decode().splitlines()
    body = excerpt(client, scan, file="main.tf", line=1, end_line=7, context=0)
    assert [row["text"] for row in body["lines"]] == stored


def test_the_excerpt_endpoint_is_rate_limited_per_caller(stack, sessions):
    client = stack(usage_previews_per_hour=3)
    sign_in(client, sessions, "alice", 1)
    created, _ = publish(client, "vpc", entries=ENTRIES)
    scan = created["scan_id"]
    codes = [
        client.get(
            f"/api/scans/{scan}/source-excerpt", params={"file": "main.tf", "line": 1}
        ).status_code
        for _ in range(5)
    ]
    assert codes == [200, 200, 200, 429, 429]
