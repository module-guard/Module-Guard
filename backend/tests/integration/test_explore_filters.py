"""Explore: mirror filter, total count and Medium/Low rule kinds (#67 items 1, 2, 3)."""

from conftest import publish, sign_in
from sqlalchemy import select

from app.models import Repository, User


def cards(client, **params):
    response = client.get("/api/repositories", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def count(client, **params):
    response = client.get("/api/repositories/count", params=params)
    assert response.status_code == 200, response.text
    return response.json()["total"]


def names(listed):
    return sorted(f"{c['owner']}/{c['name']}" for c in listed)


def seed(stack, sessions):
    """alice: two public + one private repository; tf-mirror (a system account): two public."""
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "vpc", description="Virtual network")
    publish(client, "eks", description="Kubernetes")
    publish(client, "hidden", visibility="PRIVATE")
    sign_in(client, sessions, "tf-mirror", 2)
    publish(client, "terraform-aws-vpc", description="Mirrored VPC")
    publish(client, "terraform-aws-eks")
    with sessions() as session:
        session.scalar(select(User).where(User.login == "tf-mirror")).is_system = True
        for repository in session.scalars(select(Repository)):
            repository.provider = "aws" if "aws" in repository.name else "google"
        session.commit()
    client.cookies.clear()
    return client


def test_mirror_filter_includes_excludes_or_isolates_mirrors(stack, sessions):
    client = seed(stack, sessions)
    everyone = [
        "alice/eks",
        "alice/vpc",
        "tf-mirror/terraform-aws-eks",
        "tf-mirror/terraform-aws-vpc",
    ]
    assert names(cards(client)) == everyone  # default: include, as before
    assert names(cards(client, mirror="include")) == everyone
    assert names(cards(client, mirror="exclude")) == ["alice/eks", "alice/vpc"]
    only = cards(client, mirror="only")
    assert names(only) == ["tf-mirror/terraform-aws-eks", "tf-mirror/terraform-aws-vpc"]
    assert all(card["mirror"] is True for card in only)
    assert not any(card["mirror"] for card in cards(client, mirror="exclude"))
    assert client.get("/api/repositories", params={"mirror": "nope"}).status_code == 422


def test_mirror_filter_combines_with_search_provider_sort_and_paging(stack, sessions):
    client = seed(stack, sessions)
    assert names(cards(client, mirror="exclude", search="vpc")) == ["alice/vpc"]
    assert names(cards(client, mirror="only", search="vpc")) == ["tf-mirror/terraform-aws-vpc"]
    assert names(cards(client, mirror="exclude", provider="google")) == ["alice/eks", "alice/vpc"]
    assert cards(client, mirror="only", provider="google") == []
    # Paging runs after the filter: the second page of "exclude" is not the first page minus a mirror.
    first = cards(client, mirror="exclude", sort="name", limit=1)
    second = cards(client, mirror="exclude", sort="name", limit=1, offset=1)
    assert [c["name"] for c in first + second] == ["eks", "vpc"]
    assert cards(client, mirror="exclude", sort="name", limit=1, offset=2) == []


def test_count_matches_the_list_for_the_same_filters_and_ignores_paging(stack, sessions):
    client = seed(stack, sessions)
    cases = [
        {},
        {"mirror": "exclude"},
        {"mirror": "only"},
        {"search": "vpc"},
        {"search": "vpc", "mirror": "exclude"},
        {"provider": "AWS"},
        {"provider": "google", "mirror": "include"},
        {"search": "no-such-module"},
        {"search": "%"},
    ]
    for case in cases:
        listed = cards(client, limit=50, **case)
        assert count(client, **case) == len(listed), case
    assert count(client) == 4  # the private repository is not counted
    # Paging and sorting are not part of the count.
    assert count(client, mirror="exclude") == 2
    assert client.get("/api/repositories/count", params={"limit": 1, "offset": 3}).json() == {
        "total": 4
    }
    assert client.get("/api/repositories/count", params={"mirror": "x"}).status_code == 422
    # Signed-in viewers see the same public total: private work never appears in explore.
    sign_in(client, sessions, "alice", 1)
    assert count(client) == 4


def add_findings(report, extra):
    report["results"]["failed_checks"].extend(extra)


def check(rule, severity, resource, path="/main.tf"):
    return {
        "check_id": rule,
        "check_name": rule,
        "severity": severity,
        "resource": resource,
        "file_path": path,
    }


def test_badge_counts_distinct_medium_and_low_rules_of_the_module_body(stack, sessions, report):
    add_findings(
        report,
        [
            check("CKV_M1", "MEDIUM", "aws_s3_bucket.a"),
            check("CKV_M1", "MEDIUM", "aws_s3_bucket.b"),  # same rule twice: one rule kind
            check("CKV_M2", "MEDIUM", "aws_s3_bucket.a"),
            check("CKV_L1", "LOW", "aws_s3_bucket.a"),
            # Findings from examples/ are reported apart and never counted on the card.
            check("CKV_M9", "MEDIUM", "aws_s3_bucket.x", "/examples/demo/main.tf"),
            check("CKV_L9", "LOW", "aws_s3_bucket.x", "/examples/demo/main.tf"),
        ],
    )
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "vpc")
    client.cookies.clear()
    (card,) = cards(client)
    badge = card["badge"]
    assert (badge["critical_rules"], badge["high_rules"]) == (1, 1)
    assert (badge["medium_rules"], badge["low_rules"]) == (2, 1)
    assert badge["scan_status"] == "COMPLETED"


def test_badge_without_a_findings_free_scan_reports_zero_not_unknown(stack, sessions, report):
    report["results"]["failed_checks"] = []
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "clean")
    client.cookies.clear()
    (card,) = cards(client)
    # A finished scan with nothing to report: zero is a measured value here.
    assert card["badge"]["scan_status"] == "COMPLETED"
    assert (card["badge"]["medium_rules"], card["badge"]["low_rules"]) == (0, 0)


def test_other_cards_carry_the_same_fields_profile_and_home(stack, sessions, report):
    add_findings(report, [check("CKV_M1", "MEDIUM", "aws_s3_bucket.a")])
    client = stack()
    sign_in(client, sessions, "alice", 1)
    publish(client, "vpc")
    profile = client.get("/api/users/alice/repositories").json()
    assert profile[0]["badge"]["medium_rules"] == 1 and profile[0]["badge"]["low_rules"] == 0
    mine = client.get("/api/me/home").json()["repositories"]
    assert mine[0]["badge"]["medium_rules"] == 1


def test_unfinished_or_failed_scans_have_no_medium_low_counts(stack, sessions, report):
    from uuid import UUID

    from app.models import Scan
    from app.models.enums import ScanStatus

    add_findings(report, [check("CKV_M1", "MEDIUM", "aws_s3_bucket.a")])
    client = stack()
    sign_in(client, sessions, "alice", 1)
    created, _ = publish(client, "vpc")
    client.cookies.clear()
    assert cards(client)[0]["badge"]["medium_rules"] == 1
    for status in (ScanStatus.SCANNING, ScanStatus.FAILED):
        with sessions() as session:
            session.get(Scan, UUID(created["scan_id"])).status = status
            session.commit()
        badge = cards(client)[0]["badge"]
        assert badge["scan_status"] == status
        # Not zero: nothing is known until the scan completes.
        assert badge["medium_rules"] is None and badge["low_rules"] is None


def test_the_number_of_sql_statements_does_not_grow_with_the_page(stack, sessions):
    """No query per card: owners, versions, scans and rule counts are loaded per page."""
    from sqlalchemy import event

    client = stack()
    for n in range(8):  # eight different owners, the worst case for a per-owner query
        sign_in(client, sessions, f"owner{n}", 100 + n)
        publish(client, f"mod{n}")
    client.cookies.clear()
    engine = sessions.kw["bind"]
    seen = {"n": 0}

    @event.listens_for(engine, "before_cursor_execute")
    def count(*args, **kwargs):
        seen["n"] += 1

    used = {}
    for limit in (1, 4, 8):
        seen["n"] = 0
        assert len(cards(client, limit=limit)) == limit
        used[limit] = seen["n"]
    assert len(set(used.values())) == 1, used
