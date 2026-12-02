"""GET /api/scans/{id}/findings/summary: counts over every finding, in the database (#67 item 4)."""

from collections import Counter

from conftest import publish, sign_in


def check(rule, severity, resource, path="/main.tf", title=None):
    return {
        "check_id": rule,
        "check_name": title or f"title of {rule}",
        "severity": severity,
        "resource": resource,
        "file_path": path,
    }


def scan_with(stack, sessions, report, checks, visibility="PUBLIC"):
    report["results"]["failed_checks"] = checks
    client = stack()
    sign_in(client, sessions, "alice", 1)
    created, _ = publish(client, "vpc", visibility=visibility)
    return client, created["scan_id"]


def everything(client, scan, **params):
    """All findings, by paging the list endpoint the way the old client did."""
    rows, offset = [], 0
    while True:
        page = client.get(
            f"/api/scans/{scan}/findings", params={**params, "limit": 50, "offset": offset}
        ).json()
        rows += page
        if len(page) < 50:
            return rows
        offset += 50


def summary(client, scan, **params):
    response = client.get(f"/api/scans/{scan}/findings/summary", params=params)
    assert response.status_code == 200, response.text
    return response.json()


MIXED = [
    check("CKV_A", "HIGH", "aws_s3_bucket.a"),
    check("CKV_A", "HIGH", "aws_s3_bucket.b"),
    check("CKV_A", "CRITICAL", "aws_s3_bucket.c", "/modules/net/main.tf"),
    check("CKV_B", "MEDIUM", "aws_s3_bucket.a"),
    check("CKV_B", "MEDIUM", "aws_s3_bucket.a", "/modules/net/main.tf"),
    check("CKV_C", "LOW", "aws_s3_bucket.a", "/modules/net/main.tf"),
    check("CKV_D", "LOW", "aws_s3_bucket.d", None),
    check("CKV_E", "MEDIUM", "aws_s3_bucket.e", "/examples/demo/main.tf"),
]


def expected(rows):
    """What the summary must say, computed from the full list."""
    rules = Counter(f["rule_id"] for f in rows)
    files = Counter(f["file_path"] for f in rows)
    cells = Counter((f["rule_id"], f["file_path"]) for f in rows)
    return rules, files, cells


def test_summary_equals_the_brute_force_count_over_every_filter(stack, sessions, report):
    client, scan = scan_with(stack, sessions, report, MIXED)
    filters = [
        {},
        {"scope": "MODULE"},
        {"scope": "EXAMPLE"},
        {"severity": "MEDIUM"},
        {"rule_id": "CKV_A"},
        {"scanner": "checkov", "scope": "MODULE"},
        {"severity": "HIGH", "scope": "EXAMPLE"},
    ]
    for params in filters:
        rows = everything(client, scan, **params)
        body = summary(client, scan, max_rules=50, max_files=50, **params)
        rules, files, cells = expected(rows)
        assert body["total"] == len(rows), params
        assert body["rule_count"] == len(rules) and body["file_count"] == len(files), params
        assert {r["rule_id"]: r["count"] for r in body["rules"]} == dict(rules), params
        assert {f["file_path"]: f["count"] for f in body["files"]} == dict(files), params
        assert {(c["rule_id"], c["file_path"]): c["count"] for c in body["cells"]} == dict(cells), (
            params
        )
        assert body["by_severity"] == dict(Counter(f["severity"] for f in rows)), params
        assert body["omitted_rules"] == 0 and body["omitted_files"] == 0, params


def test_rule_details_are_correct_and_ordering_is_stable(stack, sessions, report):
    client, scan = scan_with(stack, sessions, report, MIXED)
    body = summary(client, scan, scope="MODULE", max_rules=50)
    by_rule = {r["rule_id"]: r for r in body["rules"]}
    a = by_rule["CKV_A"]
    # The rule's most severe finding wins; resources and files are distinct counts.
    assert (a["count"], a["severity"], a["resource_count"], a["file_count"]) == (
        3,
        "CRITICAL",
        3,
        2,
    )
    assert a["title"] == "title of CKV_A"
    assert by_rule["CKV_B"]["resource_count"] == 1 and by_rule["CKV_B"]["file_count"] == 2
    # Largest first, ties by name.
    order = [(-r["count"], r["rule_id"]) for r in body["rules"]]
    assert order == sorted(order)
    assert [r["rule_id"] for r in body["rules"]][:2] == ["CKV_A", "CKV_B"]
    # Findings without a file path are counted, under None.
    assert {"file_path": None, "count": 1} in body["files"]


def test_limits_cut_the_lists_and_report_what_was_left_out(stack, sessions, report):
    client, scan = scan_with(stack, sessions, report, MIXED)
    body = summary(client, scan, max_rules=2, max_files=1)
    assert len(body["rules"]) == 2 and len(body["files"]) == 1
    assert body["rule_count"] == 5 and body["omitted_rules"] == 3
    assert body["file_count"] == 4 and body["omitted_files"] == 3
    top_file = body["files"][0]["file_path"]
    # Cells exist only for the shown rules x shown files.
    assert all(
        c["file_path"] == top_file and c["rule_id"] in {"CKV_A", "CKV_B"} for c in body["cells"]
    )
    for bad in (
        {"max_rules": 0},
        {"max_rules": 101},
        {"max_files": 0},
        {"max_files": 51},
        {"severity": "NOPE"},
        {"scope": "OTHER"},
    ):
        assert client.get(f"/api/scans/{scan}/findings/summary", params=bad).status_code == 422


def test_more_than_five_hundred_findings_are_all_counted(stack, sessions, report):
    many = [
        check(f"CKV_R{n % 3}", "LOW", f"aws_s3_bucket.r{n}", f"/f{n % 4}.tf") for n in range(620)
    ]
    client, scan = scan_with(stack, sessions, report, many)
    body = summary(client, scan, max_rules=10, max_files=10)
    assert body["total"] == 620  # the old client stopped at 500
    assert sum(r["count"] for r in body["rules"]) == 620
    assert sum(c["count"] for c in body["cells"]) == 620
    assert len(body["rules"]) == 3 and len(body["files"]) == 4


def test_an_empty_scan_reports_zeros_not_errors(stack, sessions, report):
    client, scan = scan_with(stack, sessions, report, [])
    body = summary(client, scan)
    assert body == {
        "total": 0,
        "by_severity": {},
        "rule_count": 0,
        "file_count": 0,
        "rules": [],
        "files": [],
        "cells": [],
        "omitted_rules": 0,
        "omitted_files": 0,
    }


def test_summary_follows_scan_visibility(stack, sessions, report):
    client, scan = scan_with(stack, sessions, report, MIXED, visibility="PRIVATE")
    assert summary(client, scan)["total"] == len(MIXED)
    client.cookies.clear()
    assert client.get(f"/api/scans/{scan}/findings/summary").status_code == 404
    sign_in(client, sessions, "mallory", 2)
    assert client.get(f"/api/scans/{scan}/findings/summary").status_code == 404
    unknown = "00000000-0000-4000-8000-000000000000"
    assert client.get(f"/api/scans/{unknown}/findings/summary").status_code == 404
