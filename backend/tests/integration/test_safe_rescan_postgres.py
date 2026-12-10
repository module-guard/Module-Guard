"""Concurrency tests run only against an explicitly configured disposable database."""

import copy
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from test_safe_rescan import ready

from app.core.database import Base
from app.core.exceptions import ConflictError
from app.models import ModuleVersion, Scan, User
from app.models.enums import ScanStatus
from app.services.scan_service import RESCAN_LEASE_SECONDS

pytestmark = pytest.mark.postgres


@pytest.fixture
def sessions():
    url = os.environ.get("TEST_RESCAN_DATABASE_URL")
    if not url:
        pytest.skip("TEST_RESCAN_DATABASE_URL is not configured")
    parsed = make_url(url)
    if (
        parsed.get_backend_name() != "postgresql"
        or parsed.host not in {"127.0.0.1", "localhost", "::1"}
        or parsed.database != "mg_rescan_test"
    ):
        raise RuntimeError("An isolated local mg_rescan_test database is required")
    schema = "rescan_" + uuid4().hex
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


@pytest.mark.parametrize("keys", [("same", "same"), ("first", "second")])
def test_postgres_concurrent_requests(stack, sessions, keys):
    client, old_id = ready(stack, sessions)
    with sessions() as session:
        user = session.scalar(select(User).where(User.login == "alice"))
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        before = (
            version.scan_id,
            version.commit_hash,
            version.high_rules,
            version.manifest,
            old.analysis,
        )
    barrier = Barrier(2)

    def submit(key):
        barrier.wait()
        try:
            return client.scans.rescan(user, old_id, key)[0].scan_id
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, keys))
    if keys[0] == keys[1]:
        assert results[0] == results[1] and results[0] is not None
    else:
        assert sum(x is not None for x in results) == 1
    new_id = next(x for x in results if x is not None)
    with sessions() as session:
        rows = session.scalars(select(Scan).where(Scan.module_version_id == version.id)).all()
        assert sum(bool((s.analysis or {}).get("rescan_of")) for s in rows) == 1
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, version.id)
        assert (
            version.scan_id,
            version.commit_hash,
            version.high_rules,
            version.manifest,
            old.analysis,
        ) == before
    client.scans.mark_failed(new_id, "failed", code="Interrupted")
    new, created = client.scans.rescan(user, old_id, "retry")
    assert created and new.scan_id != new_id
    with sessions() as session:
        assert session.get(Scan, new_id).status == ScanStatus.FAILED


def test_postgres_transaction_rollback(stack, sessions, monkeypatch):
    client, old_id = ready(stack, sessions)
    with sessions() as session:
        user = session.scalar(select(User).where(User.login == "alice"))
        count = len(session.scalars(select(Scan)).all())
        old = session.get(Scan, old_id)
        version_id = old.module_version_id
        before = (old.analysis, session.get(ModuleVersion, version_id).scan_id)

    def fail(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(client.scans.snapshot_store, "verified_bytes", fail)
    with pytest.raises(RuntimeError):
        client.scans.rescan(user, old_id, "rollback")
    with sessions() as session:
        assert len(session.scalars(select(Scan)).all()) == count
        assert (
            session.get(Scan, old_id).analysis,
            session.get(ModuleVersion, version_id).scan_id,
        ) == before


def _lost_rescan(client, sessions, old_id):
    with sessions() as session:
        user = session.scalar(select(User).where(User.login == "alice"))
    return client.scans.rescan(user, old_id, "lost")[0].scan_id


def _state(sessions, old_id):
    with sessions() as session:
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        return (
            version.scan_id,
            version.commit_hash,
            version.high_rules,
            version.manifest,
            old.analysis,
            len(session.scalars(select(Scan)).all()),
        )


def _sweepers(client):
    """Two sweepers with distinct worker ids and their own connections, like two processes."""
    other = copy.copy(client.scans)
    other.worker_id = "other-process"
    return client.scans, other


def test_postgres_concurrent_sweepers_requeue_once(stack, sessions):
    client, old_id = ready(stack, sessions)
    new_id = _lost_rescan(client, sessions, old_id)
    before = _state(sessions, old_id)
    later = time.time() + RESCAN_LEASE_SECONDS + 1
    submitted = []
    barrier = Barrier(2)

    def sweep(service):
        barrier.wait()
        service.recover_lost_rescans(submitted.append, set(), now=later)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(sweep, _sweepers(client)))
    assert submitted == [new_id]
    with sessions() as session:
        assert session.get(Scan, new_id).analysis["dispatch"]["requeues"] == 1
    assert _state(sessions, old_id) == before
    client.scans.run(new_id)
    client.scans.run(new_id)
    with sessions() as session:
        assert session.get(Scan, new_id).status == ScanStatus.COMPLETED
    with sessions() as session:
        user = session.scalar(select(User).where(User.login == "alice"))
    accepted, created = client.scans.rescan(user, old_id, "lost")
    assert accepted.scan_id == new_id and not created


def test_postgres_holder_renewal_races_reaper(stack, sessions):
    client, old_id = ready(stack, sessions)
    new_id = _lost_rescan(client, sessions, old_id)
    holder, reaper = _sweepers(client)
    later = time.time() + RESCAN_LEASE_SECONDS + 1
    submitted = []
    barrier = Barrier(2)

    def sweep(args):
        service, held = args
        barrier.wait()
        service.recover_lost_rescans(submitted.append, held, now=later)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(sweep, [(holder, {new_id}), (reaper, set())]))
    assert len(submitted) <= 1
    # Once renewed by its holder, a lapsed-looking sweep by another process leaves it alone.
    holder.recover_lost_rescans(submitted.append, {new_id}, now=later + 1)
    count = len(submitted)
    reaper.recover_lost_rescans(submitted.append, set(), now=later + 2)
    assert len(submitted) == count
    # The holder dies (stops renewing): after the lease lapses, the other process reaps it.
    reaper.recover_lost_rescans(submitted.append, set(), now=later + 2 + RESCAN_LEASE_SECONDS)
    assert submitted[-1] == new_id and len(submitted) == count + 1
