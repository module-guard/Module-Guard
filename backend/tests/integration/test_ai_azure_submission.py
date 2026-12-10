from uuid import UUID

import pytest
from sqlalchemy import select

from app.ai.storage import runs
from app.models.ai_budget import AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_budget import AIBudgetService, BudgetError
from app.services.ai_oci_submission import SubmissionQuota, submit_azure
from tests.conftest import publish, sign_in


def test_azure_submission_reserves_once_and_preserves_key(stack, sessions, settings, monkeypatch):
    client = stack()
    owner = sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    scan_id = UUID(created["scan_id"])
    AIBudgetService(sessions).create_account(
        owner, budget_limit=100000, request_limit=3, active_limit=1
    )
    monkeypatch.setenv("AZURE_AI_BILLING_PROFILE", "koreacentral-global-standard-2026-03-01")
    with sessions.begin() as session:
        first = submit_azure(session, settings, owner, scan_id, "test-key", "gpt-oss-120b")
    with sessions.begin() as session:
        second = submit_azure(session, settings, owner, scan_id, "test-key", "gpt-oss-120b")
    assert first == second
    with sessions.begin() as session:
        with pytest.raises(SubmissionQuota):
            submit_azure(session, settings, owner, scan_id, "other", "gpt-oss-120b")
    with sessions() as session:
        job = session.get(AIWorkerJob, first[1])
        reservation = session.get(AIBudgetReservation, job.reservation_id)
        row = session.execute(select(runs).where(runs.c.id == first[0])).mappings().one()
        assert row["provider"] == "azure" and row["model"] == "gpt-oss-120b"
        assert job.status == "QUEUED" and reservation.status == "RESERVED"
    monkeypatch.delenv("AZURE_AI_BILLING_PROFILE")
    with sessions.begin() as session:
        with pytest.raises(BudgetError):
            submit_azure(session, settings, owner, scan_id, "new", "gpt-oss-120b")


def test_api_submits_azure_only_when_executor_is_ready(stack, sessions, monkeypatch):
    from types import SimpleNamespace

    client = stack()
    owner = sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    AIBudgetService(sessions).create_account(
        owner, budget_limit=100000, request_limit=2, active_limit=1
    )
    monkeypatch.setenv("LLM_PROVIDER", "azure")
    monkeypatch.setenv("AZURE_AI_FOUNDRY_ENDPOINT", "https://example.openai.azure.com")
    monkeypatch.setenv("AZURE_AI_FOUNDRY_API_KEY", "test-only-key")
    monkeypatch.setenv("AZURE_AI_FOUNDRY_MODEL", "gpt-oss-120b")
    monkeypatch.setenv("AZURE_AI_BILLING_PROFILE", "koreacentral-global-standard-2026-03-01")
    path = f"/api/scans/{created['scan_id']}/ai-analyses"
    assert client.post(path, headers={"Idempotency-Key": "req"}).status_code == 503
    client.app.state.ai_azure_executor = SimpleNamespace(ready=lambda: True)
    first = client.post(path, headers={"Idempotency-Key": "req"})
    assert first.status_code == 202, first.text
    assert first.json()["mode"] == "AZURE"
    assert client.post(path, headers={"Idempotency-Key": "req"}).json() == first.json()
    assert client.get(f"{path}/{first.json()['id']}").json()["provider"] == "azure"


def test_launcher_separates_real_and_fake_jobs(stack, sessions, settings, monkeypatch):
    from app.services.ai_oci_test_launcher import OCILauncher

    client = stack()
    owner = sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    AIBudgetService(sessions).create_account(
        owner, budget_limit=100000, request_limit=2, active_limit=1
    )
    monkeypatch.setenv("AZURE_AI_BILLING_PROFILE", "koreacentral-global-standard-2026-03-01")
    with sessions.begin() as session:
        _, job_id, _ = submit_azure(
            session, settings, owner, UUID(created["scan_id"]), "key", "gpt-oss-120b"
        )
    assert (owner, UUID(job_id)) in OCILauncher(sessions, None, provider="azure").pending()
    assert (owner, UUID(job_id)) not in OCILauncher(sessions, None).pending()
