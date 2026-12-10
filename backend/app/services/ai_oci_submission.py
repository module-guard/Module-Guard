"""Atomic, explicitly opted-in PostgreSQL submission for the test OCI launcher."""

import hashlib
import os
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.ai.context import load_context
from app.ai.storage import RunStore, runs
from app.models.ai_budget import AIBudgetAccount, AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_budget import estimate, price_for
from app.storage.snapshots import SnapshotStore

MODEL = "gpt-5-mini-2025-08-07"
INPUT_LIMIT = 10000
OUTPUT_LIMIT = 2048


class SubmissionConflict(Exception):
    pass


class SubmissionQuota(Exception):
    pass


def enabled(settings, session):
    """Require a dedicated, explicitly named loopback database and fake provider.

    The database must be provisioned separately; the name and opt-in are safeguards,
    not proof that the operator isolated the PostgreSQL instance.
    """
    if os.getenv("AI_TEST_OCI_ENABLED") != "1":
        return False
    url = make_url(settings.database_url)
    bound = session.get_bind().url
    return (
        settings.app_environment == "test"
        and os.getenv("AI_TEST_OCI_PROVIDER") == "test-fake"
        and url.get_backend_name() == "postgresql"
        and url.host in {"127.0.0.1", "::1", "localhost"}
        and bool(url.database and url.database.startswith("mg_ai_test_"))
        and bound == url
        and os.getenv("AI_TEST_OCI_DATABASE_URL") == settings.database_url
    )


def submit(session, settings, owner_id, scan_id, request_key):
    """Submit the original fake-only OCI job."""
    return _submit(session, settings, owner_id, scan_id, request_key, MODEL, "test-fake")


def submit_azure(session, settings, owner_id, scan_id, request_key, model):
    """Atomically reserve and enqueue an Azure job; caller must authorize the execution setup."""
    if model != "gpt-oss-120b":
        raise ValueError("Unsupported Azure deployment.")
    return _submit(session, settings, owner_id, scan_id, request_key, model, "azure", 24000, 6000)


def _submit(
    session,
    settings,
    owner_id,
    scan_id,
    request_key,
    model,
    provider,
    input_limit=INPUT_LIMIT,
    output_limit=OUTPUT_LIMIT,
):
    """Caller owns the transaction. Lock account before examining idempotency."""
    if not request_key or len(request_key) > 128 or not request_key.isascii():
        raise ValueError("Idempotency-Key must be 1–128 ASCII characters")
    store = SnapshotStore(settings.snapshot_root, settings.max_snapshot_size_mb * 1024**2)
    context = load_context(session, scan_id, owner_id, store)
    store.verified_bytes(context.digest, context.manifest, context.manifest_digest)
    key_namespace = "oci-test-v1" if provider == "test-fake" else "oci-azure-v1"
    key = hashlib.sha256(
        f"{key_namespace}:{owner_id}:{scan_id}:{context.module_id}:{context.version_id}:"
        f"{context.digest}:{model}:{input_limit}:{output_limit}".encode()
    ).hexdigest()
    account = session.scalar(
        select(AIBudgetAccount).where(AIBudgetAccount.owner_id == str(owner_id)).with_for_update()
    )
    if account is None:
        raise SubmissionQuota()
    existing = session.execute(
        select(runs.c.id, runs.c.input_key, AIWorkerJob.id.label("job_id"), runs.c.status)
        .join(AIBudgetReservation, AIBudgetReservation.run_id == runs.c.id)
        .join(AIWorkerJob, AIWorkerJob.reservation_id == AIBudgetReservation.id)
        .where(
            AIBudgetReservation.owner_id == str(owner_id),
            AIBudgetReservation.request_key == request_key,
        )
    ).first()
    if existing:
        if existing.input_key != key:
            raise SubmissionConflict()
        return str(existing.id), str(existing.job_id), existing.status

    amount = estimate(model, input_limit, output_limit)
    if (
        account.request_count >= account.request_limit
        or account.active >= account.active_limit
        or account.spent + account.reserved + amount > account.budget_limit
    ):
        raise SubmissionQuota()
    run_id = RunStore(session).create(
        owner_id=owner_id, scan_id=scan_id, module_id=context.module_id,
        version_id=context.version_id, source_digest=context.digest, key=key,
        provider=provider, model=model, prompt_version="1", harness_version="1",
        validation_version="1",
    )  # fmt: skip
    account.reserved += amount
    account.active += 1
    account.request_count += 1
    reservation_id, job_id = uuid4(), uuid4()
    session.add(AIBudgetReservation(
        id=str(reservation_id), owner_id=str(owner_id), run_id=str(run_id),
        request_key=request_key, model=model, price_version=price_for(model).version,
        input_limit=input_limit, output_limit=output_limit, reserved_amount=amount,
        settled_amount=0, status="RESERVED", dispatch_state="NOT_SENT",
    ))  # fmt: skip
    session.flush()
    session.add(AIWorkerJob(
        id=str(job_id), owner_id=str(owner_id), run_id=str(run_id),
        reservation_id=str(reservation_id), status="QUEUED", oci_phase="PENDING",
        cancel_requested=False,
    ))  # fmt: skip
    session.flush()
    return str(run_id), str(job_id), "RUNNING"
