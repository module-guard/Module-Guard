"""Opt-in real OCI test: API -> broker -> worker -> gateway -> fake TLS upstream.

The fixture collectors and scanners are in-process fakes. No Terraform binary is called.
Both test networks are internal, and only the gateway joins both networks.

The browser case additionally requires AI_BROWSER_OCI=1, a frontend built with
NEXT_PUBLIC_API_BASE_URL=http://localhost:18998 and served at localhost:3198,
and optionally AI_BROWSER_NODE pointing to Node. The browser case uses the
application's own CORS policy without a test-only middleware override.
"""

import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.ai.storage import runs
from app.core.config import Settings
from app.main import create_app
from app.models.ai_budget import AIBudgetAccount, AIBudgetReservation
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_budget import AIBudgetService
from app.services.ai_oci_broker_client import BrokerRuntime
from app.services.ai_oci_test_launcher import OCILauncher
from app.services.ai_worker_lease import AILeaseStore
from app.services.publish_service import PublishService
from app.services.scan_service import ScanService
from app.uploads.secrets import SecretInspector
from app.utils.subprocess import ProcessRunner
from tests.conftest import (
    MODULE,
    FakeCheckovSecrets,
    FixtureScanner,
    NeverCollect,
    RepoCollector,
    publish,
    sign_in,
)
from tests.test_ai_oci_broker import base_config, build_worker_image, docker_runtime
from tests.test_ai_oci_egress import make_ca_and_cert

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI only"),
]
BACKEND = Path(__file__).resolve().parents[2]

# Logs contain only a path and whether the gateway supplied the expected sentinel key.
UPSTREAM = r"""
import hashlib,json,os,ssl,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def do_POST(self):
  body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  ok=hashlib.sha256(self.headers.get('Authorization','').encode()).hexdigest()==os.environ['AUTH_HASH']
  print(json.dumps({'path':self.path,'auth_ok':ok}),flush=True)
  if not ok:
   self.send_response(401); self.end_headers(); return
  if os.environ.get('TEST_MODE') in ('timeout','cancel'): time.sleep(8)
  if os.environ.get('TEST_MODE') == 'error':
   self.send_response(503); self.send_header('Content-Length','0'); self.end_headers(); return
  if self.path.endswith('/input_tokens'): result={'input_tokens':10}
  elif self.path=='/v1/responses':
   inputs=body['input']; initial=json.loads(inputs[0]['content'])
   tool=next((i for i in inputs if i.get('type')=='function_call_output'),None)
   if tool is None:
    output=[{'type':'function_call','name':'get_resource','call_id':'c1',
             'arguments':json.dumps({'node_id':initial['resources'][0]['id']})}]
   else:
    node=json.loads(tool['output']); risk={'risk_id':'fake','title':'Test risk',
      'path':[node['id']],'source_file':node['file_path'],'line_start':node['line_start'],
      'line_end':node['line_start'],'finding_ids':[initial['findings'][0]['id']],
      'condition':'test','reasoning':'test','recommendation':'review'}
    output=[{'type':'message','content':[{'type':'output_text','text':json.dumps(
       {'summary':'Fake HTTPS result','risks':[risk]})}]}]
   result={'status':'completed','usage':{'input_tokens':10,'output_tokens':5,'total_tokens':15},
           'output':output}
  else: self.send_response(403); self.end_headers(); return
  data=json.dumps(result).encode(); self.send_response(200)
  self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(data)))
  self.end_headers(); self.wfile.write(data)
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain('/certs/server.pem','/certs/server.key')
srv=ThreadingHTTPServer(('0.0.0.0',8443),Handler); srv.socket=ctx.wrap_socket(srv.socket,server_side=True)
print('ready',flush=True); srv.serve_forever()
"""

# Broker runs in its own process through ProcessRunner. Only that process reads Docker.
BROKER_WRAPPER = r"""
import os,runpy,signal,sys,threading,time
stop=sys.argv[2]; config=sys.argv[1]
def watch():
 while not os.path.exists(stop): time.sleep(.1)
 os.kill(os.getpid(),signal.SIGTERM)
threading.Thread(target=watch,daemon=True).start()
sys.argv=['app.services.ai_oci_broker','--config',config]
runpy.run_module('app.services.ai_oci_broker',run_name='__main__')
"""


def wait_for(predicate, description, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = predicate()
        if result:
            return result
        time.sleep(0.2)
    pytest.fail(f"timed out waiting for {description}")


@pytest.mark.parametrize(
    "mode",
    [
        "normal",
        pytest.param(
            "browser",
            marks=pytest.mark.skipif(
                os.getenv("AI_BROWSER_OCI") != "1", reason="explicit browser OCI only"
            ),
        ),
        "gateway_down",
        "error",
        "timeout",
        "cancel",
        "supervisor_restart",
        "broker_restart",
    ],
)
def test_authenticated_post_to_real_gateway(tmp_path, report, monkeypatch, mode):
    runtime = docker_runtime()
    token = uuid4().hex
    worker_net, upstream_net = f"mg-ai48-w-{token}", f"mg-ai48-u-{token}"
    db_name, db_id, gate, upstream, broker_future = f"mg-ai48-db-{token}", None, None, None, None
    job_id = None
    containers, networks = [], []
    engine = None
    root = Path(tempfile.mkdtemp(prefix="mg48-api-", dir="/tmp"))
    root.chmod(0o755)
    tmp_path.chmod(0o755)
    pool = ThreadPoolExecutor(max_workers=4)
    web_server = None
    web_thread = None
    browser_future = None
    stopfile = root / "stop"
    try:
        image = build_worker_image()
        for network in (worker_net, upstream_net):
            runtime._run(["network", "create", "--internal", network])
            networks.append(network)
        db_id = runtime._run([
            "run", "-d", "--name", db_name, "--network", "bridge",
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_DB=mg_ai_test_oci",
            "-p", "127.0.0.1::5432", "postgres:16-alpine",
        ])  # fmt: skip
        containers.append(db_id)
        runtime._run(["network", "connect", worker_net, db_id])
        port = int(runtime._run(["port", db_id, "5432/tcp"]).rsplit(":", 1)[1])
        url = f"postgresql+psycopg://postgres@127.0.0.1:{port}/mg_ai_test_oci"
        engine = create_engine(url)

        def database_ready():
            try:
                with engine.connect() as connection:
                    connection.execute(text("select 1"))
                return True
            except Exception:
                return False

        wait_for(database_ready, "isolated PostgreSQL")
        monkeypatch.setenv("DATABASE_URL", url)
        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "alembic"))
        command.upgrade(config, "head")
        settings = Settings(database_url=url, app_environment="development",
                            workspace_root=tmp_path / "workspace", snapshot_root=tmp_path / "snapshots",
                            upload_root=tmp_path / "uploads", cors_origins=["http://localhost:3000", "http://localhost:3198"], _env_file=None)  # fmt: skip
        sessions = sessionmaker(engine, expire_on_commit=False)
        publisher = PublishService(sessions, settings, collector=RepoCollector(MODULE),
                                   inspector=SecretInspector(settings, FakeCheckovSecrets(())))  # fmt: skip
        scanner = ScanService(sessions, settings, NeverCollect(), FixtureScanner(report))
        settings.snapshot_root.mkdir(mode=0o755)

        certs = root / "certs"
        certs.mkdir(mode=0o755)
        make_ca_and_cert(certs, ["fake-openai"])
        key = "test-only-" + secrets.token_hex(24)
        key_file = root / "gateway.key"
        key_file.write_text(key)
        (certs / "upstream.py").write_text(UPSTREAM)
        key_file.chmod(0o600)
        (certs / "upstream.py").chmod(0o644)
        # The fake upstream and gateway must read host-owned 0600 test keys on Linux too.
        hardening = [
            "--user", str(os.getuid()), "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
        ]  # fmt: skip
        upstream = runtime._run([
            "create", *hardening, "--network", upstream_net, "--network-alias", "fake-openai",
            "--mount", f"type=bind,src={certs},dst=/certs,readonly", "--env",
            f"AUTH_HASH={hashlib.sha256(f'Bearer {key}'.encode()).hexdigest()}",
            "--env", f"TEST_MODE={mode}",
            "--entrypoint", "python", image, "/certs/upstream.py",
        ])  # fmt: skip
        containers.append(upstream)
        runtime._run(["start", upstream])
        gate = runtime._run([
            "create", *hardening, "--network", worker_net, "--network-alias", "mg-egress",
            "--mount", f"type=bind,src={certs},dst=/certs,readonly",
            "--mount", f"type=bind,src={key_file},dst=/run/api.key,readonly",
            "--env", "GW_UPSTREAM_HOST=fake-openai", "--env", "GW_UPSTREAM_PORT=8443",
            "--env", "GW_CA_FILE=/certs/ca.pem", "--env", "GW_API_KEY_FILE=/run/api.key",
            "--env", "GW_ALLOW_PRIVATE_UPSTREAM=1", "--env", "GW_TIMEOUT=3",
            "--entrypoint", "python", image, "-c",
            "import os,runpy; os.dup2(1,2); runpy.run_module('app.services.ai_oci_egress_gateway',run_name='__main__')",
        ])  # fmt: skip
        containers.append(gate)
        runtime._run(["network", "connect", upstream_net, gate])
        runtime._run(["start", gate])
        wait_for(lambda: "ready" in runtime._run(["logs", upstream]), "fake HTTPS upstream")
        wait_for(lambda: "egress gateway listening" in runtime._run(["logs", gate]), "gateway")

        supervisor, secret = str(uuid4()), secrets.token_hex(32)
        socket = root / "b.sock"
        cfg = base_config(image_id=image, pg_url=url, net=worker_net, snapshot_root=settings.snapshot_root,
                          worker_database_url=f"postgresql+psycopg://postgres@{db_name}/mg_ai_test_oci",
                          egress_gateway_url="http://mg-egress:8080", observe_seconds=5)  # fmt: skip
        cfg.update(socket=str(socket), supervisors={supervisor: secret})
        cfg_path = root / "broker.json"
        cfg_path.write_text(json.dumps(cfg))
        cfg_path.chmod(0o600)
        key_path = root / "supervisor.key"
        key_path.write_text(secret)
        key_path.chmod(0o600)
        env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", ""),
               "PYTHONPATH": str(BACKEND), "PYTHONDONTWRITEBYTECODE": "1"}  # fmt: skip
        broker_future = pool.submit(ProcessRunner().run,
                                    [sys.executable, "-c", BROKER_WRAPPER, str(cfg_path), str(stopfile)],
                                    cwd=BACKEND, timeout=240, env=env, output_limit=100000)  # fmt: skip
        wait_for(lambda: socket.exists() or broker_future.done(), "broker socket")
        assert not broker_future.done(), "broker stopped before becoming ready"
        broker = BrokerRuntime(socket, UUID(supervisor), secret)

        app = create_app(settings, sessions, scanner, publish_service=publisher)
        with TestClient(app) as client:
            client.scans = scanner
            owner = sign_in(client, sessions)
            created, _ = publish(client, visibility="PRIVATE")
            scan = UUID(created["scan_id"])
            AIBudgetService(sessions).create_account(
                owner, budget_limit=100000, request_limit=4, active_limit=1
            )
            settings = settings.model_copy(update={"app_environment": "test"})
            client.app.state.settings = settings
            monkeypatch.setenv("APP_ENVIRONMENT", "test")
            monkeypatch.setenv("AI_TEST_OCI_ENABLED", "1")
            monkeypatch.setenv("AI_TEST_OCI_PROVIDER", "test-fake")
            monkeypatch.setenv("AI_TEST_OCI_DATABASE_URL", url)
            path = f"/api/scans/{scan}/ai-analyses"
            headers = {"Idempotency-Key": "oci-gateway-test"}
            if mode == "browser":
                preflight = client.options(
                    path,
                    headers={
                        "Origin": "http://localhost:3198",
                        "Access-Control-Request-Method": "POST",
                        "Access-Control-Request-Headers": "content-type,idempotency-key",
                    },
                )
                assert preflight.status_code == 200, "CORS must allow the Idempotency-Key header"
                assert (
                    "idempotency-key" in preflight.headers["access-control-allow-headers"].lower()
                )
                import threading

                import uvicorn

                web_server = uvicorn.Server(
                    uvicorn.Config(
                        client.app,
                        host="127.0.0.1",
                        port=18998,
                        log_level="warning",
                        access_log=False,
                    )
                )
                web_thread = threading.Thread(target=web_server.run, daemon=True)
                web_thread.start()
                wait_for(lambda: web_server.started or not web_thread.is_alive(), "test API server")
                assert web_server.started
                browser_config = root / "browser.json"
                response_file = root / "browser-response.json"
                browser_config.write_text(
                    json.dumps(
                        {
                            "cookie": client.cookies.get("mg_session"),
                            "scan": str(scan),
                            "response": str(response_file),
                        }
                    )
                )
                browser_config.chmod(0o600)
                browser_env = {
                    **env,
                    "AI_BROWSER_OCI": "1",
                    "AI_BROWSER_CONFIG": str(browser_config),
                    "PLAYWRIGHT_BASE_URL": "http://localhost:3198",
                }
                browser_future = pool.submit(
                    ProcessRunner().run,
                    [
                        os.getenv("AI_BROWSER_NODE", "/opt/homebrew/bin/node"),
                        str(BACKEND.parent / "node_modules/@playwright/test/cli.js"),
                        "test",
                        "e2e/ai-analysis-live.spec.ts",
                        "--reporter=line",
                    ],
                    cwd=BACKEND.parent,
                    timeout=200,
                    env=browser_env,
                    output_limit=100000,
                )
                wait_for(
                    lambda: response_file.exists() or browser_future.done(),
                    "browser POST",
                    seconds=100,
                )
                assert response_file.exists(), "browser failed before POST: " + str(
                    browser_future.result().stdout
                )
                data = json.loads(response_file.read_text())
            else:
                response = client.post(path, headers=headers)
                assert response.status_code == 202, response.text
                data = response.json()
                assert client.post(path, headers=headers).json() == data
            job_id, run_id = UUID(data["job_id"]), UUID(data["id"])
            assert (owner, job_id) in OCILauncher(sessions, broker).pending()
            if mode == "broker_restart":
                stopfile.touch()
                assert broker_future.result(timeout=30).returncode == 0
                stopfile.unlink()
                broker_future = pool.submit(ProcessRunner().run,
                                            [sys.executable, "-c", BROKER_WRAPPER, str(cfg_path), str(stopfile)],
                                            cwd=BACKEND, timeout=240, env=env, output_limit=100000)  # fmt: skip
                wait_for(lambda: socket.exists() or broker_future.done(), "restarted broker")
                assert not broker_future.done()
            if mode == "gateway_down":
                runtime._run(["stop", gate])
            supervisor_env = {**env, "APP_ENVIRONMENT": "test", "DATABASE_URL": url,
                              "DOCKER_HOST": "unix:///nonexistent/mg-no-docker.sock"}  # fmt: skip
            args = [sys.executable, "-m", "app.services.ai_oci_test_supervisor", "--test-oci",
                    "--broker-socket", str(socket), "--supervisor-id", supervisor,
                    "--broker-key-file", str(key_path), "--launch", "--idle-exit-seconds", "2"]  # fmt: skip
            if mode == "supervisor_restart":
                args.append("--test-crash-before-cleanup")
            supervisor_future = pool.submit(ProcessRunner().run, args, cwd=BACKEND, timeout=160,
                                            env=supervisor_env, output_limit=100000)  # fmt: skip

            def dispatched_job():
                with sessions() as session:
                    row = session.get(AIWorkerJob, str(job_id))
                    reservation = session.get(AIBudgetReservation, row.reservation_id)
                    return row if reservation.dispatch_state == "MAYBE_SENT" else None

            if mode in {"gateway_down", "error", "timeout", "cancel"}:
                dispatched = wait_for(dispatched_job, "worker dispatch", seconds=100)
                if mode == "cancel":
                    wait_for(lambda: '"auth_ok": true' in runtime._run(["logs", upstream]),
                             "in-flight upstream request")  # fmt: skip
                    AILeaseStore(sessions).request_cancel(owner, job_id)
                else:

                    def exited():
                        info = json.loads(runtime._run(["inspect", dispatched.oci_container_id]))[0]
                        return not info["State"]["Running"]

                    wait_for(exited, "failed worker exit")
                    with sessions.begin() as session:
                        session.execute(
                            update(AIWorkerJob)
                            .where(AIWorkerJob.id == str(job_id))
                            .values(oci_deadline=0)
                        )
                assert supervisor_future.result(timeout=100).returncode == 0
                with sessions() as session:
                    row = session.get(AIWorkerJob, str(job_id))
                    reservation = session.get(AIBudgetReservation, row.reservation_id)
                    account = session.get(AIBudgetAccount, str(owner))
                    assert row.status == "CANCELLED" and row.oci_slot_released
                    assert row.oci_exit_verified_at and row.oci_deleted_at
                    assert reservation.status == "UNKNOWN_CLOSED"
                    assert account.active == account.reserved == 0
                    assert account.spent == reservation.reserved_amount
                assert client.get(f"{path}/{run_id}").json()["status"] == (
                    "CANCELLED" if mode == "cancel" else "TIMED_OUT"
                )
                records = [json.loads(line) for line in runtime._run(["logs", upstream]).splitlines()
                           if line.startswith("{")]  # fmt: skip
                assert len(records) == (0 if mode == "gateway_down" else 1)
                assert all(record["path"] == "/v1/responses/input_tokens" and record["auth_ok"]
                           for record in records)  # fmt: skip
                assert not any(
                    key in value for value in (json.dumps(records), runtime._run(["inspect", gate]))
                )
                return

            def saved_job():
                with sessions() as session:
                    row = session.get(AIWorkerJob, str(job_id))
                    return row if row.oci_phase == "RESULT_SAVED" else None

            inspect = ""
            if mode != "browser":
                saved = wait_for(saved_job, "saved worker result", seconds=100)
                with sessions() as session:
                    assert session.get(AIBudgetAccount, str(owner)).active == 1
                assert saved.status == "RUNNING" and not saved.oci_slot_released
                inspect = runtime._run(["inspect", saved.oci_container_id])
                assert key not in inspect and "OPENAI_API_KEY" not in inspect
            if mode == "supervisor_restart":
                assert supervisor_future.result(timeout=100).returncode != 0
                args.remove("--test-crash-before-cleanup")
                supervisor_future = pool.submit(ProcessRunner().run, args, cwd=BACKEND, timeout=160,
                                                env=supervisor_env, output_limit=100000)  # fmt: skip
            assert supervisor_future.result(timeout=100).returncode == 0
            with sessions() as session:
                row = session.get(AIWorkerJob, str(job_id))
                reservation = session.get(AIBudgetReservation, row.reservation_id)
                account = session.get(AIBudgetAccount, str(owner))
                assert row.status == "COMPLETED" and row.oci_slot_released
                assert row.oci_exit_verified_at and row.oci_deleted_at
                assert (reservation.status, reservation.input_used, reservation.output_used) == (
                    "SETTLED",
                    20,
                    10,
                )
                assert account.active == account.reserved == 0 and account.spent > 0
                db_record = (
                    session.execute(select(runs).where(runs.c.id == str(run_id))).mappings().one()
                )
                db_content = json.dumps(dict(db_record), default=str)
            if browser_future:
                browser_result = browser_future.result(timeout=150)
                assert browser_result.returncode == 0, browser_result.stdout
            result = client.get(f"{path}/{run_id}").json()
            assert result["status"] == "COMPLETED" and result["total_tokens"] == 30
            assert result["report"]["risks"][0]["evidence_status"] == "VERIFIED"
            assert result["report"]["tool_calls"] == ["get_resource"]
            assert client.get(f"{path}/{job_id}").status_code == 404
            records = [
                json.loads(line)
                for line in runtime._run(["logs", upstream]).splitlines()
                if line.startswith("{")
            ]
            assert [r["path"] for r in records] == [
                "/v1/responses/input_tokens",
                "/v1/responses",
            ] * 2
            assert all(r["auth_ok"] for r in records)
            gateway_log = runtime._run(["logs", gate])
            assert gateway_log.count("POST /v1/responses/input_tokens -> 200") == 2
            assert gateway_log.count("POST /v1/responses -> 200") == 2
            gateway_inspect = runtime._run(["inspect", gate])
            upstream_inspect = runtime._run(["inspect", upstream])
            assert not any(
                key in value
                for value in (
                    json.dumps(result),
                    json.dumps(records),
                    inspect,
                    gateway_inspect,
                    upstream_inspect,
                    db_content,
                    gateway_log,
                )
            )
            client.app.state.settings = settings.model_copy(
                update={"app_environment": "production"}
            )
            assert client.post(path, headers={"Idempotency-Key": "production"}).status_code == 503
            client.app.state.settings = settings
            sign_in(client, sessions, login="other", github_id=12)
            assert client.get(f"{path}/{run_id}").status_code == 404
    finally:
        if web_server:
            web_server.should_exit = True
        if web_thread:
            web_thread.join(timeout=10)
        stopfile.touch()
        try:
            if broker_future:
                broker_future.result(timeout=30)
        finally:
            pool.shutdown(wait=True)
            if engine:
                engine.dispose()
            if job_id:
                workers = runtime._run(
                    [
                        "ps",
                        "-a",
                        "-q",
                        "--no-trunc",
                        "--filter",
                        f"label=moduleguard.test-job={job_id}",
                    ]
                )
                for worker in workers.split():
                    runtime._run(["rm", "-f", "-v", worker])
            for container in reversed(containers):
                runtime._run(["rm", "-f", "-v", container])
            for network in reversed(networks):
                runtime._run(["network", "rm", network])
            shutil.rmtree(root)
