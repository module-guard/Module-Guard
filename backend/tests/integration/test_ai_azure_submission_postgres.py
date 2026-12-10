"""Azure reservation integration against an explicitly isolated local PostgreSQL server."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from tests.integration.test_ai_azure_submission import (
    test_azure_submission_reserves_once_and_preserves_key as azure_submission_case,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
def sessions():
    url = os.getenv("TEST_DATABASE_URL") or os.getenv("AZURE_LOCAL_TEST_DATABASE_URL")
    if not url:
        pytest.skip("isolated PostgreSQL not configured")
    parsed = make_url(url)
    if (
        parsed.get_backend_name() != "postgresql"
        or parsed.host != "127.0.0.1"
        or not (
            parsed.database == "mg_ai_test_unified"
            or (parsed.database == "mg_azure_ai_local" and parsed.port == 55477)
        )
    ):
        raise RuntimeError("only an explicitly isolated loopback test database is allowed")
    schema = "azure_test_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(parsed.update_query_dict({"options": f"-csearch_path={schema}"}))
    try:
        Base.metadata.create_all(engine)
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_azure_postgres_atomic_submission(stack, sessions, settings, monkeypatch):
    azure_submission_case(stack, sessions, settings, monkeypatch)


def test_azure_postgres_concurrent_same_key(stack, sessions, settings, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from uuid import UUID

    from sqlalchemy import func, select

    from app.ai.storage import runs
    from app.services.ai_budget import AIBudgetService
    from app.services.ai_oci_submission import submit_azure
    from tests.conftest import publish, sign_in

    client = stack()
    owner = sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    AIBudgetService(sessions).create_account(
        owner, budget_limit=100000, request_limit=2, active_limit=1
    )
    monkeypatch.setenv("AZURE_AI_BILLING_PROFILE", "koreacentral-global-standard-2026-03-01")
    barrier = Barrier(2)

    def submit(_):
        barrier.wait()
        with sessions.begin() as session:
            return submit_azure(
                session, settings, owner, UUID(created["scan_id"]), "same", "gpt-oss-120b"
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(submit, range(2))
    assert first == second
    with sessions() as session:
        assert (
            session.scalar(select(func.count()).select_from(runs).where(runs.c.provider == "azure"))
            == 1
        )
