import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.storage import RunStore, runs


@pytest.mark.postgres
def test_postgres_concurrent_mock_run_reservation():
    """Run only against a disposable migrated PostgreSQL database."""
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    owner, scan, barrier = uuid4(), uuid4(), Barrier(2)

    def reserve():
        with Session(engine) as session:
            barrier.wait(timeout=5)
            try:
                RunStore(session).create(
                    owner_id=owner,
                    scan_id=scan,
                    module_id=uuid4(),
                    version_id=uuid4(),
                    source_digest="a" * 64,
                    key="b" * 64,
                    provider="mock",
                    model="mock-test-only",
                    prompt_version="1",
                    harness_version="1",
                    validation_version="1",
                )
                session.commit()
                return "created"
            except IntegrityError:
                session.rollback()
                return "conflict"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: reserve(), range(2)))
        assert sorted(outcomes) == ["conflict", "created"]
    finally:
        with engine.begin() as connection:
            connection.execute(delete(runs).where(runs.c.owner_id == str(owner)))
        engine.dispose()
