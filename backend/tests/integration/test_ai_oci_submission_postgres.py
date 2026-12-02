"""Explicit disposable PostgreSQL only; publishing uses in-process fixture collectors/scanners."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.context import load_context
from app.ai.storage import runs
from app.models.ai_budget import AIBudgetAccount, AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_budget import AIBudgetService
from app.services.ai_oci_test_launcher import OCILauncher
from tests.conftest import publish, sign_in

pytestmark = pytest.mark.postgres


@pytest.fixture
def settings(settings):
    url = os.environ["TEST_DATABASE_URL"]
    assert "/mg_ai_test_" in url and "127.0.0.1" in url
    return settings.model_copy(update={"database_url": url})


@pytest.fixture
def sessions(settings):
    engine = create_engine(settings.database_url)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def setup(stack, sessions, settings, monkeypatch):
    client = stack()
    identity = uuid4().hex[:12]
    owner = sign_in(client, sessions, login=f"ai{identity}", github_id=int(identity, 16))
    created, _ = publish(client, visibility="PRIVATE")
    client.app.state.settings = settings.model_copy(update={"app_environment": "test"})
    monkeypatch.setenv("AI_TEST_OCI_ENABLED", "1")
    monkeypatch.setenv("AI_TEST_OCI_PROVIDER", "test-fake")
    monkeypatch.setenv("AI_TEST_OCI_DATABASE_URL", settings.database_url)
    AIBudgetService(sessions).create_account(
        owner, budget_limit=100000, request_limit=5, active_limit=1
    )
    return client, owner, f"/api/scans/{created['scan_id']}/ai-analyses"


def post(client, path, key="test-request", **kwargs):
    return client.post(path, headers={"Idempotency-Key": key, **kwargs})


def test_post_creates_one_visible_pending_job_and_idempotency(setup, sessions):
    client, owner, path = setup
    first = post(client, path)
    assert first.status_code == 202, first.text
    data = first.json()
    assert data["status"] == "RUNNING" and data["mode"] == "FAKE_HTTP_TEST_ONLY"
    assert post(client, path).json() == data
    assert client.get(f"{path}/{data['id']}").json()["status"] == "RUNNING"
    with sessions() as session:
        job = session.get(AIWorkerJob, data["job_id"])
        reservation = session.get(AIBudgetReservation, job.reservation_id)
        account = session.get(AIBudgetAccount, str(owner))
        assert (job.run_id, job.status, job.oci_phase) == (data["id"], "QUEUED", "PENDING")
        assert reservation.status == "RESERVED" and reservation.dispatch_state == "NOT_SENT"
        assert account.active == 1 and account.reserved == reservation.reserved_amount
        assert (
            session.scalar(
                select(func.count()).select_from(runs).where(runs.c.owner_id == str(owner))
            )
            == 1
        )
    assert (owner, UUID(data["job_id"])) in OCILauncher(sessions, None).pending()
    assert post(client, path, "second").status_code == 429


def test_rollback_on_job_flush_failure(setup, sessions):
    client, owner, path = setup

    def fail(session, *_):
        if any(isinstance(obj, AIWorkerJob) for obj in session.new):
            raise RuntimeError("injected failure")

    event.listen(Session, "before_flush", fail)
    try:
        with pytest.raises(RuntimeError, match="injected failure"):
            post(client, path)
    finally:
        event.remove(Session, "before_flush", fail)
    with sessions() as session:
        account = session.get(AIBudgetAccount, str(owner))
        assert (account.active, account.reserved, account.request_count) == (0, 0, 0)
        assert (
            session.scalar(
                select(func.count()).select_from(runs).where(runs.c.owner_id == str(owner))
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(AIBudgetReservation)
                .where(AIBudgetReservation.owner_id == str(owner))
            )
            == 0
        )


def test_concurrent_duplicate_and_distinct_requests(setup):
    client, _, path = setup
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: post(client, path, "same"), range(2)))
    assert [r.status_code for r in results] == [202, 202]
    assert results[0].json() == results[1].json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda key: post(client, path, key), ["other1", "other2"]))
    assert [r.status_code for r in results] == [429, 429]


def test_concurrent_different_requests_allow_only_one(setup, sessions):
    client, owner, path = setup
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda key: post(client, path, key), ["race1", "race2"]))
    assert sorted(r.status_code for r in results) == [202, 429]
    with sessions() as session:
        account = session.get(AIBudgetAccount, str(owner))
        assert account.active == account.request_count == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(AIBudgetReservation)
                .where(AIBudgetReservation.owner_id == str(owner))
            )
            == 1
        )


def test_permissions_conflict_and_csrf(setup, sessions):
    client, owner, path = setup
    assert post(client, path, Origin="http://evil.invalid").status_code == 403
    first = post(client, path)
    assert first.status_code == 202
    created, _ = publish(client, name="second", visibility="PRIVATE")
    other_path = f"/api/scans/{created['scan_id']}/ai-analyses"
    assert post(client, other_path).status_code == 409
    identity = uuid4().hex[:12]
    sign_in(client, sessions, login=f"ai{identity}", github_id=int(identity, 16))
    assert post(client, path).status_code == 404
    assert client.get(f"{path}/{first.json()['id']}").status_code == 404


def test_anonymous_post_rejected(setup):
    client, _, path = setup
    client.cookies.clear()
    assert post(client, path).status_code == 401


def test_tampered_snapshot_cannot_reserve(setup, sessions):
    client, owner, path = setup
    scan = UUID(path.split("/")[3])
    with sessions() as session:
        context = load_context(session, scan, owner, client.scans.snapshot_store)
    client.scans.snapshot_store.path(context.digest).write_bytes(b"tampered")
    assert post(client, path).status_code == 409
    with sessions() as session:
        account = session.get(AIBudgetAccount, str(owner))
        assert (account.active, account.reserved, account.request_count) == (0, 0, 0)


def test_fail_closed(setup, monkeypatch):
    client, _, path = setup
    monkeypatch.delenv("AI_TEST_OCI_ENABLED")
    assert post(client, path).status_code == 503
    monkeypatch.setenv("AI_TEST_OCI_ENABLED", "1")
    monkeypatch.setenv("AI_TEST_OCI_PROVIDER", "other")
    assert post(client, path).status_code == 503
    monkeypatch.setenv("AI_TEST_OCI_PROVIDER", "test-fake")
    monkeypatch.setenv("AI_TEST_OCI_DATABASE_URL", "invalid")
    assert post(client, path).status_code == 503
    monkeypatch.setenv("AI_TEST_OCI_DATABASE_URL", client.app.state.settings.database_url)
    client.app.state.settings = client.app.state.settings.model_copy(
        update={"app_environment": "production"}
    )
    assert post(client, path).status_code == 503
