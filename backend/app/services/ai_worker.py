"""One-shot AI worker. Only the explicitly selected test fake is enabled.

No external model calls are made by this entrypoint. A supervisor must enforce
process timeout and reconcile abandoned leases; production use is disabled.
"""

import argparse
import json
import os
import signal
import socket
import sys
import time
from threading import Event, Thread
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import select

from app.ai.context import load_context
from app.ai.storage import runs
from app.core.config import Settings
from app.core.database import create_session_factory
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_budget import AIBudgetService
from app.services.ai_budgeted_harness import run_budgeted_analysis
from app.services.ai_worker_lease import AILeaseStore, lease_condition
from app.storage.snapshots import SnapshotStore


class TestFakeProvider:
    """Explicitly synthetic outputs for integration testing only."""

    def __init__(self, context, model):
        self.config = SimpleNamespace(model=model, retries=0)
        self.context = context
        self.calls = 0

    def respond_with_guard(self, payload, timeout, guard):
        delay = int(os.getenv("AI_TEST_FAKE_DELAY_SECONDS", "0"))
        if not 0 <= delay <= 20:
            raise ValueError("테스트 지연 설정이 올바르지 않습니다.")
        if self.calls == 0 and delay:
            time.sleep(delay)
        guard(10, payload["max_output_tokens"])
        self.calls += 1
        finding = next(
            f for f in self.context.findings if f.scanner.lower() == "checkov" and f.resource
        )
        node = next(n for n in self.context.graph.nodes if n.address == finding.resource)
        if self.calls == 1:
            output = [
                {
                    "type": "function_call",
                    "name": "get_resource",
                    "call_id": "fake-call",
                    "arguments": json.dumps({"node_id": node.id}),
                }
            ]
        else:
            risk = {
                "risk_id": "test-fake",
                "title": "테스트 전용 위험 후보",
                "path": [node.id],
                "source_file": node.file_path,
                "line_start": node.line_start,
                "line_end": node.line_start,
                "finding_ids": [str(finding.id)],
                "condition": "테스트 조건",
                "reasoning": "테스트 추론",
                "recommendation": "검토",
            }
            output = [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(
                                {"summary": "테스트 전용 Mock 결과", "risks": [risk]}
                            ),
                        }
                    ],
                }
            ]
        return {
            "status": "completed",
            "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            "output": output,
        }


def run_test_job(
    settings, job_id: UUID | None = None, worker_id: UUID | None = None, *, fake_http=False
):
    if settings.app_environment != "test":
        raise ValueError("테스트 전용 Worker입니다.")
    if fake_http:
        from app.services.ai_process_guard import install_test_guard

        install_test_guard()
    factory = create_session_factory(settings.database_url)
    store = AILeaseStore(factory)
    stop = Event()
    heartbeat_thread = None
    try:
        with factory() as session:
            query = (
                select(AIWorkerJob.id)
                .join(runs, runs.c.id == AIWorkerJob.run_id)
                .where(
                    AIWorkerJob.status == "QUEUED",
                    AIWorkerJob.cancel_requested.is_(False),
                    runs.c.provider == "test-fake",
                )
            )
            if job_id is not None:
                query = query.where(AIWorkerJob.id == str(job_id))
            selected = session.scalar(query.order_by(AIWorkerJob.id).limit(1))
        if selected is None:
            return False
        selected_id, worker_id = UUID(selected), worker_id or uuid4()
        test_oci = os.getenv("AI_TEST_OCI_MODE") == "1"
        if test_oci and not fake_http:
            raise ValueError("OCI 테스트에는 Fake HTTP가 필요합니다.")
        supervisor = os.getenv("AI_TEST_SUPERVISOR_ID")
        identity = None
        if supervisor:
            from app.services.ai_process_identity import current_identity

            identity = current_identity()
        secret = os.environ.pop("AI_TEST_OCI_START_SECRET", None)  # single-use; never kept in env
        nonce = os.environ.pop("AI_TEST_OCI_NONCE", None)
        if test_oci and secret is not None:
            # Identity comes from the runtime-assigned hostname and the broker-injected secret,
            # not from a container ID the environment merely asserts.
            token = store.claim_attested(
                selected_id,
                worker_id,
                secret=secret,
                nonce=UUID(nonce or ""),
                container_prefix=socket.gethostname(),
                ttl=120,
            )
        else:
            token = store.claim(selected_id, worker_id, ttl=120, test_oci=test_oci)
        if identity is not None:
            store.register_process(selected_id, worker_id, token, UUID(supervisor), identity)

        with factory() as session:
            owner_for_heartbeat = UUID(session.get(AIWorkerJob, selected).owner_id)

        def heartbeat():
            while not stop.wait(0.25):
                try:
                    if store.get(owner_for_heartbeat, selected_id)["cancel_requested"]:
                        os.kill(os.getpid(), signal.SIGTERM)
                        if not stop.wait(2):
                            os.kill(os.getpid(), signal.SIGKILL)
                        return
                    store.heartbeat(selected_id, worker_id, token, ttl=120)
                except Exception:
                    # Fenced calls and finalization will fail closed on loss.
                    stop.set()

        heartbeat_thread = Thread(target=heartbeat, daemon=True, name="ai-test-heartbeat")
        heartbeat_thread.start()
        pre_dispatch_delay = int(os.getenv("AI_TEST_PRE_DISPATCH_DELAY_SECONDS", "0"))
        if not 0 <= pre_dispatch_delay <= 20:
            raise ValueError("테스트 지연 설정이 올바르지 않습니다.")
        if pre_dispatch_delay:
            time.sleep(pre_dispatch_delay)
        with factory() as session:
            job = session.get(AIWorkerJob, selected)
            row = (
                session.execute(
                    select(runs).where(runs.c.id == job.run_id, runs.c.owner_id == job.owner_id)
                )
                .mappings()
                .one()
            )
            owner, run_id, reservation = (
                UUID(job.owner_id),
                UUID(job.run_id),
                UUID(job.reservation_id),
            )
            context = load_context(
                session,
                UUID(row["scan_id"]),
                owner,
                SnapshotStore(settings.snapshot_root, settings.max_snapshot_size_mb * 1024**2),
            )
            if (
                str(context.version_id) != row["version_id"]
                or context.digest != row["source_digest"]
            ):
                raise ValueError("검사 입력이 변경됐습니다.")
            model = row["model"]
            session.expunge_all()
        budget = AIBudgetService(factory)
        provider = TestFakeProvider(context, model)
        if fake_http:
            # Broker-provisioned test workers may use only the fixed gateway transport.
            # Without an explicit gateway retain the existing in-memory test path.
            import secrets

            import httpx

            from app.ai.provider import OpenAIConfig, OpenAIProvider

            gateway_url = os.getenv("AI_OPENAI_GATEWAY_URL")
            if gateway_url:
                if not test_oci:
                    raise ValueError("게이트웨이는 OCI 테스트에서만 사용할 수 있습니다.")
                from app.services.ai_oci_egress import GatewayTransport

                transport = GatewayTransport(gateway_url)
            else:
                fake_provider = provider

                def respond(request):
                    if request.url.host != "api.openai.com" or request.method != "POST":
                        return httpx.Response(400)
                    if request.url.path == "/v1/responses/input_tokens":
                        return httpx.Response(200, json={"input_tokens": 10})
                    if request.url.path != "/v1/responses":
                        return httpx.Response(400)
                    payload = json.loads(request.content)
                    result = fake_provider.respond_with_guard(payload, 60, lambda *_: None)
                    return httpx.Response(200, json=result)

                transport = httpx.MockTransport(respond)

            provider = OpenAIProvider(
                OpenAIConfig(model=model, api_key=secrets.token_urlsafe(24), retries=0),
                transport=transport,
            )
        started = time.monotonic()

        def fence(session):
            return lease_condition(session, selected_id, worker_id, token, owner, reservation)

        def finalize(report):
            report["analysis_mode"] = "FAKE_HTTP_TEST_ONLY" if fake_http else "FAKE_TEST_ONLY"
            store.finish_result(
                selected_id, worker_id, token, report, int((time.monotonic() - started) * 1000)
            )

        run_budgeted_analysis(
            context,
            provider,
            budget,
            owner,
            reservation,
            run_id=run_id,
            fence=fence,
            finalize=finalize,
            timeout=60,
        )
        if test_oci:
            # Test-only observation window: report saved but OCI unit remains alive.
            delay = int(os.getenv("AI_TEST_OCI_OBSERVE_SECONDS", "3"))
            if not 0 <= delay <= 15:
                raise ValueError("OCI 테스트 대기 시간이 올바르지 않습니다.")
            time.sleep(delay)
        return True
    finally:
        stop.set()
        if heartbeat_thread is not None:
            heartbeat_thread.join(timeout=2)
        factory.kw["bind"].dispose()


def run_azure_job(settings, job_id: UUID, worker_id: UUID) -> bool:
    """Run one attested OCI job through a fixed egress gateway and fenced budget."""
    from app.ai.provider import OpenAIConfig, OpenAIProvider, azure_base_url
    from app.services.ai_oci_egress import GatewayTransport

    gateway_url = os.getenv("AI_AZURE_GATEWAY_URL")
    endpoint = os.getenv("AZURE_AI_FOUNDRY_ENDPOINT")
    nonce = os.getenv("AI_OCI_NONCE")
    secret = os.environ.pop("AI_OCI_START_SECRET", None)
    if not all((gateway_url, endpoint, nonce, secret)):
        raise ValueError("Azure OCI 작업 설정이 없습니다.")
    base_url = azure_base_url(endpoint)
    factory = create_session_factory(settings.database_url)
    leases = AILeaseStore(factory)
    stop = Event()
    heartbeat = None
    try:
        token = leases.claim_attested(
            job_id,
            worker_id,
            secret=secret,
            nonce=UUID(nonce),
            container_prefix=socket.gethostname(),
            ttl=120,
        )
        with factory() as session:
            job = session.get(AIWorkerJob, str(job_id))
            row = (
                session.execute(
                    select(runs).where(
                        runs.c.id == job.run_id,
                        runs.c.owner_id == job.owner_id,
                        runs.c.provider == "azure",
                        runs.c.model == "gpt-oss-120b",
                    )
                )
                .mappings()
                .one()
            )
            owner, run_id, reservation = (
                UUID(job.owner_id),
                UUID(job.run_id),
                UUID(job.reservation_id),
            )
            context = load_context(
                session,
                UUID(row["scan_id"]),
                owner,
                SnapshotStore(settings.snapshot_root, settings.max_snapshot_size_mb * 1024**2),
            )
            if (
                str(context.version_id) != row["version_id"]
                or context.digest != row["source_digest"]
            ):
                raise ValueError("검사 입력이 변경됐습니다.")
            session.expunge_all()

        def maintain():
            while not stop.wait(1):
                try:
                    if leases.get(owner, job_id)["cancel_requested"]:
                        os.kill(os.getpid(), signal.SIGTERM)
                        return
                    leases.heartbeat(job_id, worker_id, token, ttl=120)
                except Exception:
                    stop.set()
                    return

        heartbeat = Thread(target=maintain, daemon=True, name="ai-azure-heartbeat")
        heartbeat.start()
        provider = OpenAIProvider(
            OpenAIConfig(
                model="gpt-oss-120b",
                api_key="gateway-only",
                retries=0,
                base_url=base_url,
                flavor="azure",
            ),
            transport=GatewayTransport(gateway_url, azure_endpoint=endpoint),
        )
        started = time.monotonic()

        def fence(session):
            return lease_condition(session, job_id, worker_id, token, owner, reservation)

        def finalize(report):
            report["analysis_mode"] = "AZURE"
            leases.finish_result(
                job_id, worker_id, token, report, int((time.monotonic() - started) * 1000)
            )

        run_budgeted_analysis(
            context,
            provider,
            AIBudgetService(factory),
            owner,
            reservation,
            run_id=run_id,
            fence=fence,
            finalize=finalize,
            timeout=60,
        )
        return True
    finally:
        stop.set()
        if heartbeat is not None:
            heartbeat.join(timeout=2)
        factory.kw["bind"].dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-fake", action="store_true")
    parser.add_argument("--azure-oci", action="store_true")
    parser.add_argument("--test-openai-http", action="store_true")
    parser.add_argument("--job-id", type=UUID)
    parser.add_argument("--worker-id", type=UUID)
    args = parser.parse_args()
    if args.azure_oci:
        if args.test_fake or args.test_openai_http or not args.job_id or not args.worker_id:
            parser.error("Azure OCI 작업에는 job-id와 worker-id가 필요합니다.")
        try:
            return 0 if run_azure_job(Settings(), args.job_id, args.worker_id) else 1
        except Exception:
            print("Azure OCI 작업이 실패했습니다.", file=sys.stderr)
            return 1
    if not args.test_fake:
        parser.error("실행 모드를 지정하십시오.")

    def terminate(_signum, _frame):
        raise SystemExit(2)

    signal.signal(signal.SIGTERM, terminate)
    pid_file = os.getenv("AI_TEST_WORKER_PID_FILE")
    if pid_file and os.getenv("APP_ENVIRONMENT") == "test":
        from pathlib import Path

        Path(pid_file).write_text(str(os.getpid()))
    try:
        if not run_test_job(
            Settings(), args.job_id, args.worker_id, fake_http=args.test_openai_http
        ):
            print("대기 중인 작업이 없습니다.")
            return 1
    except Exception:
        # Exceptions may contain sensitive data from external systems.
        print("AI 테스트 작업이 실패했습니다.", file=sys.stderr)
        return 1
    print("AI 테스트 작업이 완료됐습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
