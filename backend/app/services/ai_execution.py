"""Explicitly injected, non-production Mock AI worker.

This service never constructs or selects a real provider. Single-process startup
recovery marks interrupted mock jobs failed instead of repeating them.
"""

import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import BoundedSemaphore
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.ai.context import load_context
from app.ai.harness import run_analysis
from app.ai.provider import OpenAIProvider
from app.ai.storage import RunStore, runs
from app.core.exceptions import ConflictError, ScanQueueFullError


class MockAIExecutor:
    def __init__(self, factory, snapshot_store, provider_factory):
        self.factory = factory
        self.snapshot_store = snapshot_store
        self.provider_factory = provider_factory
        self.slots = BoundedSemaphore(1)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ai-mock")

    def recover_interrupted(self):
        """Call only when this process is the sole worker for this database."""
        with self.factory.begin() as session:
            session.execute(
                update(runs)
                .where(
                    runs.c.provider == "mock",
                    runs.c.status == "RUNNING",
                )
                .values(
                    status="FAILED",
                    finished_at=datetime.now(timezone.utc),
                    error_code="INTERRUPTED",
                )
            )

    def submit(self, scan_id: UUID, owner_id: UUID):
        if not self.slots.acquire(blocking=False):
            raise ScanQueueFullError("AI Mock 작업이 진행 중입니다.")
        run_id = None
        try:
            with self.factory() as session:
                context = load_context(session, scan_id, owner_id, self.snapshot_store)
                digest = context.digest
                key = hashlib.sha256(
                    f"mock:{owner_id}:{scan_id}:{context.version_id}:{digest}".encode()
                ).hexdigest()
                store = RunStore(session)
                try:
                    run_id = store.create(
                        owner_id=owner_id,
                        scan_id=scan_id,
                        module_id=context.module_id,
                        version_id=context.version_id,
                        source_digest=digest,
                        key=key,
                        provider="mock",
                        model="mock-test-only",
                        prompt_version="1",
                        harness_version="1",
                        validation_version="1",
                    )
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    raise ConflictError("이미 진행 중인 AI Mock 작업이 있습니다.") from None
            self.executor.submit(self._run, run_id, scan_id, owner_id, digest)
            return run_id
        except BaseException:
            try:
                if run_id is not None:
                    self._fail(run_id, "QUEUE_FAILED")
            finally:
                self.slots.release()
            raise

    def _fail(self, run_id, code):
        with self.factory.begin() as session:
            session.execute(
                update(runs)
                .where(
                    runs.c.id == str(run_id), runs.c.provider == "mock", runs.c.status == "RUNNING"
                )
                .values(status="FAILED", finished_at=datetime.now(timezone.utc), error_code=code)
            )

    def _run(self, run_id, scan_id, owner_id, digest):
        started = time.monotonic()
        try:
            with self.factory() as session:
                context = load_context(session, scan_id, owner_id, self.snapshot_store)
                if context.digest != digest:
                    raise ValueError("source changed")
                session.expunge_all()
            provider = self.provider_factory(context)
            if isinstance(provider, OpenAIProvider):
                raise ValueError("Real providers are not permitted in the mock worker")
            report = run_analysis(context, provider, timeout=60)
            report["analysis_mode"] = "MOCK"
            with self.factory.begin() as session:
                RunStore(session).complete(
                    owner_id, run_id, report, int((time.monotonic() - started) * 1000)
                )
        except Exception:
            self._fail(run_id, "MOCK_ANALYSIS_FAILED")
        finally:
            self.slots.release()

    def close(self):
        self.executor.shutdown(wait=True)
