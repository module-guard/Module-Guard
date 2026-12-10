"""Supervisor-side launch sequence through the runtime broker. Test layer; never talks to Docker.

    designate (PENDING) -> intent (nonce, image, runtime, expiry) -> broker create -> DB register
    -> broker approve (the broker re-inspects the live container and writes APPROVED) -> broker start

A crash or refusal at any step leaves a state the existing recovery already handles: an expired
intent with a container is an orphan, a registered-but-never-approved container hits its deadline,
and nothing here ever retries a step that could create a second container for the same job.
"""

from uuid import UUID

from sqlalchemy import select

from app.ai.storage import runs
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_broker_client import BrokerRuntime
from app.services.ai_oci_test_isolation import IsolationError, RuntimeUnavailable
from app.services.ai_worker_lease import AILeaseStore, LeaseError


class OCILauncher:
    def __init__(self, factory, runtime: BrokerRuntime, *, intent_seconds=60, provider="test-fake"):
        if provider not in {"test-fake", "azure"}:
            raise ValueError("Unsupported OCI provider.")
        self.provider = provider
        self.factory, self.runtime, self.intent_seconds = factory, runtime, intent_seconds
        self.leases = AILeaseStore(factory)

    def pending(self):
        with self.factory() as session:
            return [
                (UUID(job.owner_id), UUID(job.id))
                for job in session.scalars(
                    select(AIWorkerJob)
                    .join(runs, runs.c.id == AIWorkerJob.run_id)
                    .where(
                        AIWorkerJob.status == "QUEUED",
                        AIWorkerJob.oci_phase == "PENDING",
                        AIWorkerJob.cancel_requested.is_(False),
                        runs.c.provider == self.provider,
                    )
                )
            ]

    def launch(self, owner: UUID, job: UUID) -> None:
        supervisor = UUID(self.runtime.owner)
        image, runtime_id = self.runtime.approved_image_id(), self.runtime.runtime_identity()
        # 1. Durable intent BEFORE any container exists; the atomic transition is also the
        #    race guard between two Supervisors (the loser gets a LeaseError and moves on).
        nonce = self.leases.begin_test_oci_intent(
            owner,
            job,
            supervisor,
            image,
            runtime_id,
            intent_seconds=self.intent_seconds,
            image_digest=self.runtime.approved_image_digest(),
            **({"provider": "azure"} if self.provider == "azure" else {}),
        )
        # 2. The broker re-checks that intent in the DB and builds the container from its own
        #    fixed policy; the response is compared again here, never trusted blindly.
        made = self.runtime.create_worker(job, nonce)
        if made["image_id"] != image or made["runtime_id"] != runtime_id:
            raise IsolationError("브로커 응답이 실행 의도와 일치하지 않습니다.")
        # 3. Register the verified identity (including the start-secret HASH, never the secret).
        self.leases.register_test_oci(
            owner, job, made["container_id"], supervisor, image, runtime_id=runtime_id,
            nonce=nonce, start_hash=made["start_hash"],
            **({"provider": "azure"} if self.provider == "azure" else {}),
        )  # fmt: skip
        # 4. Approval is written by the broker after it inspects the live container itself.
        self.runtime.approve(job, made["container_id"])
        # 5. Only an approved container is started.
        self.runtime.start(made["container_id"], job)

    def launch_pending(self) -> int:
        launched = 0
        for owner, job in self.pending():
            try:
                self.launch(owner, job)
                launched += 1
            except (RuntimeUnavailable, IsolationError, LeaseError):
                continue  # state is whatever the DB says; recovery owns every partial step
        return launched
