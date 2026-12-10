"""OCI runtime broker: authentication, authorization, fixed container policy, lifecycle.

No Terraform, no model API. Real-container tests need AI_OCI_INTEGRATION=1, a private PostgreSQL
container and a private internal Docker network. Worker containers created here are never started
unless a test says so, so none of them reaches a database or a model.
"""

import hashlib
import hmac
import json
import os
import secrets
import shutil
import signal
import subprocess  # test helper only: the broker is a separate OS process by design
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update

from app.ai.storage import runs
from app.models.ai_worker_job import AIWorkerJob
from app.services.ai_oci_broker import Broker, BrokerConfig, BrokerError
from app.services.ai_oci_broker_client import BrokerRuntime
from app.services.ai_oci_test_isolation import IsolationError, OCIProbeIsolation, RuntimeUnavailable
from app.services.ai_oci_test_terminator import OCIProbeTerminator, TerminationError
from app.services.ai_worker_lease import LeaseError

pytest_plugins = ["tests.test_ai_oci_termination"]
DOCKER = Path("/usr/bin/docker" if sys.platform == "linux" else "/usr/local/bin/docker")
BACKEND = Path(__file__).resolve().parents[1]
oci = pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI only")


SECCOMP = BACKEND / "docs" / "ai-oci-deploy" / "seccomp-worker.json"
_WORKER_IMAGE = {}


def build_worker_image() -> str:
    """Local content ID of a Worker image with the CURRENT app code baked in (no code mount).

    Derived from the existing local API image (no network); production builds
    docs/ai-oci-deploy/Dockerfile.worker instead and pins the registry digest. The tag is the hash
    of the code, so identical code reuses one image and a rebuild never un-tags an image that a
    running broker has already pinned by ID.
    """
    if "id" in _WORKER_IMAGE:
        return _WORKER_IMAGE["id"]
    digest = hashlib.sha256()
    for path in sorted((BACKEND / "app").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(str(path.relative_to(BACKEND)).encode() + b"\0" + path.read_bytes())
    tag = f"mg-ai48-worker-test:{digest.hexdigest()[:16]}"
    runtime = docker_runtime()
    try:
        image_id = runtime._run(["image", "inspect", "--format", "{{.Id}}", tag])
    except IsolationError:
        context = Path(tempfile.mkdtemp(prefix="mgw-", dir="/tmp"))
        try:
            shutil.copytree(
                BACKEND / "app", context / "app", ignore=shutil.ignore_patterns("__pycache__")
            )
            (context / "Dockerfile").write_text(
                "FROM module-guard-api:latest\nCOPY --chown=10001:10001 app /app/app\n"
            )
            result = runtime.runner.run(  # a build can outlast the 30 s of a short docker command
                [runtime.executable, "build", "-q", "--pull=false", "-t", tag, str(context)],
                cwd=Path("/tmp"), timeout=600, env=runtime.env, output_limit=100000,
            )  # fmt: skip
        finally:
            shutil.rmtree(context, ignore_errors=True)
        if result.returncode:
            raise IsolationError("worker image build failed")
        image_id = runtime._run(["image", "inspect", "--format", "{{.Id}}", tag])
    _WORKER_IMAGE["id"] = image_id
    return image_id


def base_config(*, image_id, pg_url, net, snapshot_root, **extra) -> dict:
    config = {
        "docker": str(DOCKER), "image_id": image_id, "database_url": pg_url,
        "worker_database_url": "postgresql+psycopg://postgres@unreachable.invalid/ai48",
        "network": net, "snapshot_root": str(snapshot_root), "seccomp_profile": str(SECCOMP),
        "user": str(os.getuid()), "job_timeout_seconds": 600,
    }  # fmt: skip
    return {**config, **extra}


def docker_runtime():
    return OCIProbeIsolation(
        executable=DOCKER, image="module-guard-api:latest", app_environment="test"
    )


# ----------------------------------------------------------------------------- broker harness
class BrokerProc:
    """A real broker OS process with its own config file (0600) and a short AF_UNIX path."""

    def __init__(self, config: dict, keys: dict):
        self.dir = Path(tempfile.mkdtemp(prefix="mgb-", dir="/tmp"))  # AF_UNIX path limit
        self.socket = self.dir / "b.sock"
        self.config_path = self.dir / "broker.json"
        self.keys = keys
        raw = {**config, "socket": str(self.socket), "supervisors": keys}
        self.config_path.write_text(json.dumps(raw))
        self.config_path.chmod(0o600)
        self.proc = None

    def start(self):
        env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", ""), "PYTHONPATH": str(BACKEND),
               "PYTHONDONTWRITEBYTECODE": "1"}  # fmt: skip
        if os.getenv("DOCKER_HOST"):
            env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
        self.log = open(self.dir / "broker.log", "ab")  # inspected for secret leakage
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "app.services.ai_oci_broker", "--config", str(self.config_path)],
            cwd=BACKEND, env=env, stdout=self.log, stderr=subprocess.STDOUT,
        )  # fmt: skip
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("broker exited during start")
            if self.socket.exists():
                try:
                    self.client(next(iter(self.keys))).runtime_identity()
                    return self
                except (RuntimeUnavailable, IsolationError):
                    pass
            time.sleep(0.1)
        raise RuntimeError("broker did not become ready")

    def kill(self):  # abrupt, like a crash: no clean shutdown
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)
        if self.socket.exists():
            self.socket.unlink()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.dir, ignore_errors=True)

    def client(self, supervisor):
        return BrokerRuntime(self.socket, UUID(supervisor), self.keys[supervisor])

    def client_with(self, supervisor, key_hex, key_id=None):
        return BrokerRuntime(self.socket, UUID(supervisor), key_hex, key_id=key_id)

    def rewrite(self, supervisors):
        raw = json.loads(self.config_path.read_text())
        raw["supervisors"] = supervisors
        self.config_path.write_text(json.dumps(raw))
        self.config_path.chmod(0o600)

    def hup(self):
        os.kill(self.proc.pid, signal.SIGHUP)


def raw_request(sock_path, path, body: bytes, headers=None, method="POST"):
    from app.services.ai_oci_broker_client import _UnixConnection

    connection = _UnixConnection(str(sock_path), 10)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def signed(proc, supervisor, op, body: dict, *, key=None, stamp=None, nonce=None):
    data = json.dumps(body, separators=(",", ":")).encode()
    stamp = str(int(time.time())) if stamp is None else stamp
    nonce = nonce or secrets.token_hex(16)
    path = f"/v1/{op}"
    key = key or proc.keys[supervisor]
    digest = hashlib.sha256(data).hexdigest()
    sig = hmac.new(key if isinstance(key, bytes) else bytes.fromhex(key),
                   f"POST\n{path}\n{stamp}\n{nonce}\n{digest}".encode(), hashlib.sha256).hexdigest()  # fmt: skip
    headers = {"X-MG-Supervisor": supervisor, "X-MG-Timestamp": stamp, "X-MG-Nonce": nonce,
               "X-MG-Signature": sig}  # fmt: skip
    return raw_request(proc.socket, path, data, headers)


@pytest.fixture(scope="module")
def net():
    if os.getenv("AI_OCI_INTEGRATION") != "1":
        pytest.skip("explicit OCI only")
    sandbox = docker_runtime()
    name = "mg-ai48-" + uuid4().hex
    sandbox._run(["network", "create", "--internal", name])
    yield name
    sandbox._run(["network", "rm", name])


@pytest.fixture(scope="module")
def worker_image():
    if os.getenv("AI_OCI_INTEGRATION") != "1":
        pytest.skip("explicit OCI only")
    return build_worker_image()


@pytest.fixture(scope="module")
def broker(pg_url, net, worker_image, tmp_path_factory):
    snapshots = tmp_path_factory.mktemp("broker-snapshots")
    snapshots.chmod(0o755)
    keys = {str(uuid4()): secrets.token_hex(32), str(uuid4()): secrets.token_hex(32)}
    config = base_config(image_id=worker_image, pg_url=pg_url, net=net, snapshot_root=snapshots)
    proc = BrokerProc(config, keys).start()
    proc.sup_a, proc.sup_b = list(keys)
    proc.image_id = config["image_id"]
    proc.config = config
    yield proc
    proc.stop()


def prepare_ctx(proc, prepared, *, supervisor=None):
    """A job with a recorded intent owned by a Supervisor identity, for the given broker."""
    store, owner, job, reservation, budget, url = prepared
    supervisor = supervisor or proc.sup_a
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    client = proc.client(supervisor)
    nonce = store.begin_test_oci_intent(
        owner, job, UUID(supervisor), proc.image_id, client.runtime_identity(), intent_seconds=3600,
        image_digest=client.approved_image_digest(),
    )  # fmt: skip
    return SimpleNamespace(
        store=store, owner=owner, job=job, reservation=reservation, budget=budget, run_id=run_id,
        nonce=nonce, client=client, other=proc.client(proc.sup_b), broker=proc, created=[],
    )  # fmt: skip


def finish_ctx(ctx):
    sandbox = docker_runtime()
    for cid in ctx.created:
        try:
            sandbox._run(["rm", "-f", cid])
        except IsolationError:
            pass
    with ctx.store.factory.begin() as session:  # never leave an open intent in the shared database
        session.execute(
            update(AIWorkerJob)
            .where(AIWorkerJob.id == str(ctx.job), AIWorkerJob.oci_phase == "INTENT")
            .values(status="CANCELLED")
        )


@pytest.fixture
def job_ctx(pg, prepared, broker):
    ctx = prepare_ctx(broker, prepared)
    yield ctx
    finish_ctx(ctx)


def make_worker(ctx):
    made = ctx.client.create_worker(ctx.job, ctx.nonce)
    ctx.created.append(made["container_id"])
    return made


def register(ctx, made):
    ctx.store.register_test_oci(
        ctx.owner, ctx.job, made["container_id"], UUID(ctx.broker.sup_a), made["image_id"],
        runtime_id=made["runtime_id"], nonce=ctx.nonce, start_hash=made["start_hash"],
    )  # fmt: skip


def docker_inspect(container_id):
    return json.loads(docker_runtime()._run(["inspect", container_id]))[0]


# ----------------------------------------------------------------------------- authentication
@oci
def test_unauthenticated_and_forged_requests_are_rejected(broker):
    a = broker.sup_a
    assert raw_request(broker.socket, "/v1/runtime", b"{}")[0] == 401  # no credentials at all
    assert signed(broker, a, "runtime", {}, key=secrets.token_bytes(32))[0] == 401  # wrong key
    assert signed(broker, a, "runtime", {}, stamp=str(int(time.time()) - 300))[0] == 401  # stale
    assert signed(broker, str(uuid4()), "runtime", {}, key=secrets.token_bytes(32))[0] == 401
    replay = secrets.token_hex(16)
    assert signed(broker, a, "runtime", {}, nonce=replay)[0] == 200
    assert signed(broker, a, "runtime", {}, nonce=replay)[0] == 401  # replayed request
    status, _ = raw_request(broker.socket, "/v1/runtime", b"{}", method="GET")
    assert status == 405
    assert raw_request(broker.socket, "/v1/runtime", b"x" * 5000)[0] == 400  # oversized body


@oci
@pytest.mark.parametrize(
    "extra",
    [
        {"image": "alpine:latest"},
        {"privileged": True},
        {"mounts": ["/:/host"]},
        {"binds": ["/var/run/docker.sock:/var/run/docker.sock"]},
        {"docker_args": ["--privileged"]},
        {"network": "host"},
        {"pid": "host"},
        {"env": {"DATABASE_URL": "x"}},
        {"user": "0"},
        {"command": ["sh"]},
    ],
)
def test_arbitrary_docker_options_in_a_request_are_an_error(broker, extra):
    body = {"job_id": str(uuid4()), "nonce": str(uuid4()), **extra}
    status, _ = signed(broker, broker.sup_a, "create", body)
    assert status == 400  # rejected by schema before any DB or Docker access
    assert signed(broker, broker.sup_a, "run", {})[0] == 404  # no generic command endpoint
    assert (
        signed(broker, broker.sup_a, "create", {"job_id": "not-a-uuid", "nonce": str(uuid4())})[0]
        == 400
    )
    assert (
        signed(broker, broker.sup_a, "create", {"job_id": str(uuid4())})[0] == 400
    )  # missing nonce


# ----------------------------------------------------------------------------- config policy
def test_config_rejects_unsafe_policy(tmp_path):
    base = {
        "socket": "/tmp/x.sock", "docker": "/usr/local/bin/docker", "image_id": "sha256:" + "a" * 64,
        "database_url": "postgresql+psycopg://x/y", "worker_database_url": "postgresql+psycopg://x/y",
        "network": "mg-ai48-net", "snapshot_root": str(tmp_path), "seccomp_profile": str(SECCOMP),
        "user": "1000", "supervisors": {str(uuid4()): "ab" * 32},
    }  # fmt: skip
    BrokerConfig(base)  # the baseline is valid
    BrokerConfig({**base, "image_digest": "sha256:" + "d" * 64, "require_digest": True})
    BrokerConfig({**base, "socket_mode": "0660", "socket_group": "mg-broker-clients"})
    BrokerConfig({**base, "entry": "probe", "allow_probe": True, "probe_action": "egress"})
    for bad in (
        {"network": "host"}, {"network": "bridge"}, {"user": "0"}, {"user": "root"},
        {"image_id": "module-guard-api:latest"},  # a mutable tag is never an identity
        {"snapshot_root": "/"}, {"snapshot_root": "/var/run"}, {"snapshot_root": "/etc"},
        {"snapshot_root": "/var/run/docker.sock"}, {"memory": "unbounded"}, {"cpus": 64},
        {"code_dir": str(BACKEND)},  # a host code mount needs the explicit allow_code_mount flag
        {"seccomp_profile": "/nonexistent/profile.json"},  # an explicit profile is mandatory
        {"seccomp_profile": str(tmp_path)},  # not a profile document
        {"require_digest": True},  # production: a pinned manifest digest is required
        {"require_image_signature": True},  # nothing verifies signatures yet: refuse to start
        {"entry": "probe"},  # the probe is test-only and needs allow_probe
        {"entry": "shell", "allow_probe": True},
        {"probe_action": "rm -rf"}, {"socket_mode": "0666"}, {"socket_mode": "0660"},
        {"socket_group": "bad group!", "socket_mode": "0660"},
        {"egress_gateway_url": "https://api.openai.com"}, {"egress_gateway_url": "http://x:1/y"},
        {"apparmor_profile": "a b"}, {"image_digest": "latest"},
        {"supervisors": {}}, {"supervisors": {"not-a-uuid": "ab" * 32}},
        {"supervisors": {str(uuid4()): "short"}},
    ):  # fmt: skip
        with pytest.raises(BrokerError):
            BrokerConfig({**base, **bad})


@oci
def test_non_internal_worker_network_is_refused_at_startup(broker, tmp_path):
    sandbox = docker_runtime()
    open_net = "mg-ai48-" + uuid4().hex
    sandbox._run(["network", "create", open_net])  # internet-capable network
    try:
        config = BrokerConfig({**broker.config, "socket": "/tmp/x.sock", "network": open_net,
                               "supervisors": broker.keys})  # fmt: skip
        with pytest.raises(BrokerError):
            Broker(config).preflight()
    finally:
        sandbox._run(["network", "rm", open_net])


# ----------------------------------------------------------------------------- fixed policy
@oci
def test_created_container_matches_the_fixed_policy_read_back_from_docker(job_ctx):
    c = job_ctx
    made = make_worker(c)
    info = docker_inspect(made["container_id"])
    host, conf = info["HostConfig"], info["Config"]
    assert info["Image"] == c.broker.image_id and made["image_id"] == c.broker.image_id
    assert host["Privileged"] is False and host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"] and not host["CapAdd"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert (
        host["PidMode"] == ""
        and host["IpcMode"] == "private"
        and host["NetworkMode"] == c.broker.config["network"]
    )
    assert not host["Devices"] and not host["Binds"] and not host["PortBindings"]
    assert (
        host["Memory"] == 512 * 1024 * 1024
        and host["NanoCpus"] == 10**9
        and host["PidsLimit"] == 64
    )
    assert conf["User"] == str(os.getuid()) != "0"
    # No host path of any kind reaches the Worker: code is in the image, and this job has no snapshot.
    assert not host.get("Mounts") and not info["Mounts"]
    seccomp = [o for o in host["SecurityOpt"] if o.startswith("seccomp=")]
    assert len(seccomp) == 1 and json.loads(seccomp[0][8:]) == json.loads(SECCOMP.read_text())
    assert not any("unconfined" in o for o in host["SecurityOpt"])
    assert conf["Labels"]["moduleguard.broker"] == "1" and conf["Labels"][
        "moduleguard.test-job"
    ] == str(c.job)
    assert conf["Hostname"] == made["container_id"][:12]  # runtime-assigned, never overridden
    env = dict(e.split("=", 1) for e in conf["Env"])
    secret = env["AI_TEST_OCI_START_SECRET"]
    assert hashlib.sha256(secret.encode()).hexdigest() == made["start_hash"]  # only the hash left
    assert secret not in json.dumps(made)
    assert docker_inspect(made["container_id"])["State"]["Status"] == "created"  # not started


@oci
def test_create_requires_the_exact_recorded_intent(job_ctx):
    c = job_ctx
    sandbox = docker_runtime()
    with pytest.raises(IsolationError):  # wrong nonce
        c.client.create_worker(c.job, uuid4())
    assert c.client.find_launch_candidates(c.job, c.nonce) == []
    with c.store.factory.begin() as session:  # intent names an image other than the approved one
        session.execute(
            update(AIWorkerJob)
            .where(AIWorkerJob.id == str(c.job))
            .values(oci_image_id="sha256:" + "e" * 64)
        )
    with pytest.raises(IsolationError):
        c.client.create_worker(c.job, c.nonce)
    with c.store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob)
            .where(AIWorkerJob.id == str(c.job))
            .values(oci_image_id=c.broker.image_id)
        )
    made = make_worker(c)
    with pytest.raises(IsolationError):  # a second container for the same intent is refused
        c.client.create_worker(c.job, c.nonce)
    assert c.client.find_launch_candidates(c.job, c.nonce) == [made["container_id"]]
    assert sandbox.exists(made["container_id"])


@oci
def test_other_supervisors_cannot_touch_this_supervisors_job(job_ctx):
    c = job_ctx
    made = make_worker(c)
    register(c, made)
    cid, job = made["container_id"], c.job
    for call in (
        lambda: c.other.inspect(cid, job),
        lambda: c.other.exists(cid, job),
        lambda: c.other.approve(job, cid),
        lambda: c.other.start(cid, job),
        lambda: c.other.stop(cid, job, 2),
        lambda: c.other.kill(cid, job),
        lambda: c.other.remove(cid, job),
        lambda: c.other.create_worker(job, c.nonce),
        lambda: c.other.find_launch_candidates(job, c.nonce),
    ):
        with pytest.raises(IsolationError):
            call()
    assert docker_inspect(cid)["State"]["Status"] == "created"  # untouched
    assert docker_runtime().exists(cid)


@oci
def test_unmanaged_foreign_container_is_never_stopped_or_removed(job_ctx):
    c = job_ctx
    sandbox = docker_runtime()
    foreign = sandbox.create_tree_probe(c.job)  # same job label, but not created by the broker
    c.created.append(foreign)
    sandbox._run(["start", foreign])
    with c.store.factory.begin() as session:  # a corrupted/forged row now points at it
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(
                oci_container_id=foreign, oci_test_owner=c.broker.sup_a, oci_phase="REGISTERED"
            )
        )  # fmt: skip
    for call in (
        lambda: c.client.stop(foreign, c.job, 2), lambda: c.client.kill(foreign, c.job),
        lambda: c.client.remove(foreign, c.job), lambda: c.client.inspect(foreign, c.job),
    ):  # fmt: skip
        with pytest.raises(IsolationError):
            call()
    assert sandbox._run(["inspect", "--format", "{{.State.Running}}", foreign]) == "true"
    with pytest.raises(IsolationError):  # a container ID the DB never mentioned is also refused
        c.client.stop(uuid4().hex + uuid4().hex, c.job, 2)


@oci
def test_approval_is_written_by_the_broker_and_only_for_the_verified_container(job_ctx):
    c = job_ctx
    made = make_worker(c)
    with pytest.raises(IsolationError):  # not registered yet
        c.client.approve(c.job, made["container_id"])
    register(c, made)
    with c.store.factory.begin() as session:  # tampered DB hash no longer matches the container
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_start_hash="f" * 64)
        )
    with pytest.raises(IsolationError):
        c.client.approve(c.job, made["container_id"])
    with c.store.factory.begin() as session:
        session.execute(
            update(AIWorkerJob)
            .where(AIWorkerJob.id == str(c.job))
            .values(oci_start_hash=made["start_hash"])
        )
    with pytest.raises(IsolationError):  # start before approval is refused
        c.client.start(made["container_id"], c.job)
    c.client.approve(c.job, made["container_id"])
    with c.store.factory() as session:
        row = session.get(AIWorkerJob, str(c.job))
        assert row.oci_phase == "APPROVED" and row.oci_deadline is not None
    assert docker_inspect(made["container_id"])["State"]["Status"] == "created"


@oci
def test_cancel_through_the_broker_removes_the_container_and_releases_once(job_ctx):
    c = job_ctx
    made = make_worker(c)
    register(c, made)
    c.client.approve(c.job, made["container_id"])
    c.store.request_cancel(c.owner, c.job)
    terminator = OCIProbeTerminator(c.store.factory, c.client)
    assert terminator.terminate(c.owner, c.job, "CANCELLED") == "TERMINATED"
    assert not docker_runtime().exists(made["container_id"])
    usage = c.budget.usage(c.owner)
    assert (usage["active"], usage["spent"], usage["reserved"]) == (0, 0, 0)
    assert terminator.terminate(c.owner, c.job, "CANCELLED") == "BUSY"


# ----------------------------------------------------------------------------- broker down / lies
@oci
def test_unreachable_broker_changes_nothing_and_resumes_after_restart(job_ctx):
    c = job_ctx
    made = make_worker(c)
    register(c, made)
    c.client.approve(c.job, made["container_id"])
    c.store.request_cancel(c.owner, c.job)
    dead = BrokerRuntime(
        c.broker.socket.with_name("gone.sock"), UUID(c.broker.sup_a), c.broker.keys[c.broker.sup_a]
    )
    with pytest.raises(RuntimeUnavailable):
        dead.runtime_identity()
    with pytest.raises(TerminationError):  # retried later; NOT quarantined as UNKNOWN
        OCIProbeTerminator(c.store.factory, dead).terminate(c.owner, c.job, "CANCELLED")
    with c.store.factory() as session:
        row = session.get(AIWorkerJob, str(c.job))
        assert row.status == "QUEUED" and not row.oci_slot_released
    assert c.budget.usage(c.owner)["active"] == 1  # slot kept, nothing refunded
    with c.store.factory.begin() as session:  # the failed attempt's token expires
        session.execute(
            update(AIWorkerJob).where(AIWorkerJob.id == str(c.job)).values(oci_cleanup_until=0)
        )
    c.broker.kill()  # the broker really crashes ...
    with pytest.raises(RuntimeUnavailable):
        c.client.runtime_identity()
    c.broker.start()  # ... and a new broker process serves the same socket path
    assert (
        OCIProbeTerminator(c.store.factory, c.client).terminate(c.owner, c.job, "CANCELLED")
        == "TERMINATED"
    )
    assert not docker_runtime().exists(made["container_id"])
    assert c.budget.usage(c.owner)["active"] == 0


class StubBroker:
    """A fake broker that answers with whatever the test dictates (a lying/buggy broker)."""

    def __init__(self, reply):
        import socketserver
        from http.server import BaseHTTPRequestHandler

        self.dir = Path(tempfile.mkdtemp(prefix="mgs-", dir="/tmp"))
        self.path = self.dir / "s.sock"
        status, body = reply

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self.server = Server(str(self.path), Handler)
        import threading

        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.mark.parametrize(
    "reply",
    [
        (200, b"not json"),
        (200, b'["list"]'),
        (200, b'{"runtime_id": "short"}'),
        (200, b'{"runtime_id": 7}'),
        (403, b'{"error": "denied"}'),
        (500, b'{"error": "internal"}'),
    ],
)
def test_wrong_or_lying_broker_answers_quarantine_instead_of_proceeding(running, reply):
    """Malformed or negative answers are evidence of a problem: UNKNOWN, slot kept, no refund."""
    c = running
    c.budget.mark_dispatched(owner_id=c.owner, reservation_id=c.reservation, fence=c.fenced)
    c.store.request_cancel(c.owner, c.job)
    stub = StubBroker(reply)
    try:
        runtime = BrokerRuntime(stub.path, c.supervisor, secrets.token_hex(32))
        with pytest.raises(TerminationError):
            OCIProbeTerminator(c.store.factory, runtime).terminate(c.owner, c.job, "CANCELLED")
    finally:
        stub.close()
    with c.store.factory() as session:
        row = session.get(AIWorkerJob, str(c.job))
        assert row.status == "UNKNOWN" and not row.oci_slot_released
    assert c.budget.usage(c.owner)["active"] == 1


def test_broker_answering_for_a_different_container_is_rejected():
    body = json.dumps({"container_id": "a" * 64, "running": False, "image_id": "sha256:" + "b" * 64,
                       "status": "exited", "exit_code": 0}).encode()  # fmt: skip
    stub = StubBroker((200, body))
    try:
        runtime = BrokerRuntime(stub.path, uuid4(), secrets.token_hex(32))
        with pytest.raises(IsolationError):
            runtime.inspect("c" * 64, uuid4())
    finally:
        stub.close()


# ----------------------------------------------------------------------------- Worker identity (DB)
def attested_job(db_mode, prepared):
    store, owner, job, reservation, budget, _ = prepared
    run_id = budget.reservation(owner, reservation)["run_id"]
    with store.factory.begin() as session:
        session.execute(update(runs).where(runs.c.id == str(run_id)).values(provider="test-fake"))
    supervisor, container = uuid4(), uuid4().hex + uuid4().hex
    image, runtime_id, secret = "sha256:" + "b" * 64, "c" * 64, secrets.token_hex(32)
    nonce = store.begin_test_oci_intent(
        owner, job, supervisor, image, runtime_id, intent_seconds=600
    )
    store.register_test_oci(
        owner, job, container, supervisor, image, runtime_id=runtime_id, nonce=nonce,
        start_hash=hashlib.sha256(secret.encode()).hexdigest(),
    )  # fmt: skip
    return SimpleNamespace(
        store=store, owner=owner, job=job, supervisor=supervisor, container=container, image=image,
        nonce=nonce, secret=secret, budget=budget, reservation=reservation,
        approve=lambda: store.approve_attested(
            owner, job, container_id=container, supervisor_id=supervisor, nonce=nonce,
            image_id=image, start_hash=hashlib.sha256(secret.encode()).hexdigest(), timeout_seconds=600,
        ),
    )  # fmt: skip


def test_worker_claim_needs_approval_secret_nonce_and_its_own_container(db_mode, prepared):
    c = attested_job(db_mode, prepared)
    worker, claim = (
        uuid4(),
        lambda **kw: c.store.claim_attested(  # noqa: E731
            c.job,
            worker,
            **{"secret": c.secret, "nonce": c.nonce, "container_prefix": c.container[:12], **kw},
        ),
    )
    with pytest.raises(LeaseError):  # registered but NOT approved: no Provider call possible
        claim()
    with pytest.raises(LeaseError):  # legacy claims are refused for any intent job
        c.store.claim(c.job, worker, test_oci=True)
    with pytest.raises(LeaseError):
        c.store.claim(c.job, worker)
    c.approve()
    for forged in (
        {"secret": secrets.token_hex(32)},  # someone else's secret
        {"nonce": uuid4()},  # another launch's nonce
        {"container_prefix": uuid4().hex[:12]},  # a different container (forged Worker identity)
        {"container_prefix": "not-hex-12!!"},
        {"secret": "short"},
    ):
        with pytest.raises(LeaseError):
            claim(**forged)
    token = claim()  # the genuine Worker, claiming exactly once
    assert token
    with pytest.raises(
        LeaseError
    ):  # the secret is consumed: no replay, not even by the same Worker
        claim()
    with pytest.raises(LeaseError):
        c.store.claim_attested(
            c.job, uuid4(), secret=c.secret, nonce=c.nonce, container_prefix=c.container[:12]
        )
    c.store.heartbeat(c.job, worker, token)  # and the fence it got is a normal one
    assert c.budget.reservation(c.owner, c.reservation)["dispatch_state"] == "NOT_SENT"


def test_a_secret_cannot_start_a_different_job(db_mode, prepared):
    from tests.test_ai_budget import create_run, reserve

    a = attested_job(db_mode, prepared)
    a.approve()
    other_owner = uuid4()  # an unrelated user's job in the same database
    a.budget.create_account(other_owner, budget_limit=10000, request_limit=2, active_limit=1)
    other_run = create_run(a.budget, other_owner)
    other_reservation = reserve(a.budget, other_owner, other_run, "other-job")
    other_job = a.store.enqueue(other_owner, other_run, other_reservation)
    with pytest.raises(LeaseError):
        a.store.claim_attested(
            other_job, uuid4(), secret=a.secret, nonce=a.nonce, container_prefix=a.container[:12]
        )
    assert a.budget.reservation(other_owner, other_reservation)["dispatch_state"] == "NOT_SENT"


# ----------------------------------------------------------------------------- Supervisor boundary
def supervisor_env(database_url: str, home: Path) -> dict:
    """An environment in which the Supervisor cannot reach Docker even if it tried."""
    return {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONPATH": str(BACKEND),
        "PYTHONDONTWRITEBYTECODE": "1", "APP_ENVIRONMENT": "test", "DATABASE_URL": database_url,
        "SNAPSHOT_ROOT": str(home / "snapshots"),
        "DOCKER_HOST": "unix:///nonexistent/mg-no-docker.sock",
    }  # fmt: skip


def run_broker_supervisor(proc, supervisor, database_url, tmp_dir, *, launch=True, idle=3,
                          extra=(), timeout=240):  # fmt: skip
    """The real Supervisor process in broker mode: no --docker, no Docker socket, no Docker PATH."""
    from app.utils.subprocess import ProcessRunner

    home = Path(tempfile.mkdtemp(prefix="mgh-", dir=str(tmp_dir)))
    key_file = home / "supervisor.key"
    key_file.write_text(proc.keys[supervisor])
    key_file.chmod(0o600)
    args = [sys.executable, "-m", "app.services.ai_oci_test_supervisor", "--test-oci",
            "--broker-socket", str(proc.socket), "--supervisor-id", supervisor,
            "--broker-key-file", str(key_file), "--idle-exit-seconds", str(idle), *extra]  # fmt: skip
    if launch:
        args.append("--launch")
    return ProcessRunner().run(
        args,
        cwd=BACKEND,
        timeout=timeout,
        env=supervisor_env(database_url, home),
        output_limit=10000,
    )


@oci
def test_supervisor_environment_really_has_no_docker_access(tmp_path):
    """Sanity for the boundary tests: with this env a direct Docker call cannot succeed."""
    from app.utils.subprocess import ProcessRunner

    result = ProcessRunner().run(
        [str(DOCKER), "ps"], cwd=Path("/tmp"), timeout=30,
        env=supervisor_env("sqlite://", tmp_path), output_limit=1000,
    )  # fmt: skip
    assert result.returncode != 0
    from app.services.ai_oci_test_supervisor import main  # broker mode never needs --docker

    assert callable(main)


# ----------------------------------------------------------------------------- key rotation
def _wait_until(condition, what, seconds=20):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.1)


def _works(client):
    try:
        client.runtime_identity()
        return True
    except IsolationError:
        return False


@oci
def test_hmac_keys_rotate_without_a_restart_and_a_retired_key_dies_at_once(
    pg_url, net, worker_image, tmp_path
):
    sup = str(uuid4())
    k1, k2, k3 = (secrets.token_hex(32) for _ in range(3))
    snapshots = tmp_path / "s"
    snapshots.mkdir()
    proc = BrokerProc(
        base_config(image_id=worker_image, pg_url=pg_url, net=net, snapshot_root=snapshots),
        {sup: k1},
    ).start()
    try:
        old, new = proc.client_with(sup, k1), proc.client_with(sup, k2, key_id="k2")
        assert _works(old) and not _works(new)  # k2 is not known yet
        proc.rewrite({sup: {"keys": [{"id": "k1", "key": k1}, {"id": "k2", "key": k2}]}})
        proc.hup()  # step 1: both keys valid, so Supervisors can move over one at a time
        _wait_until(lambda: _works(new), "k2 accepted")
        assert _works(old) and _works(proc.client_with(sup, k1, key_id="k1"))
        assert not _works(proc.client_with(sup, k2, key_id="k1"))  # a key id is bound to its key
        assert not _works(proc.client_with(sup, k1, key_id="nope"))  # unknown id
        proc.rewrite({sup: {"keys": [{"id": "k2", "key": k2}]}})
        proc.hup()  # step 2: the old key is retired
        _wait_until(lambda: not _works(old), "k1 retired")
        assert _works(new)
        proc.rewrite({sup: {"keys": [{"id": "bad", "key": "short"}]}})  # an invalid reload ...
        proc.hup()
        assert _works(new) and not _works(old)  # ... keeps the last good table
        proc.rewrite({sup: {"keys": [{"id": "k3", "key": k3}]}})
        proc.hup()
        _wait_until(lambda: _works(proc.client_with(sup, k3, key_id="k3")), "k3 accepted")
        assert not _works(new)  # and k2 is gone too
    finally:
        proc.stop()


@oci
def test_replayed_request_after_broker_restart_is_harmless(job_ctx):
    c = job_ctx
    body = {"job_id": str(c.job), "nonce": str(c.nonce)}
    nonce, stamp = secrets.token_hex(16), str(int(time.time()))
    status, data = signed(c.broker, c.broker.sup_a, "create", body, nonce=nonce, stamp=stamp)
    assert status == 200
    created = json.loads(data)["container_id"]
    c.created.append(created)
    assert (
        signed(c.broker, c.broker.sup_a, "create", body, nonce=nonce, stamp=stamp)[0] == 401
    )  # cache
    c.broker.kill()
    c.broker.start()  # the replay cache is now empty ...
    status, _ = signed(c.broker, c.broker.sup_a, "create", body, nonce=nonce, stamp=stamp)
    assert status == 409  # ... but the DB precondition (a container exists) refuses a second one
    c.store.register_test_oci(
        c.owner, c.job, created, UUID(c.broker.sup_a), c.broker.image_id,
        runtime_id=c.client.runtime_identity(), nonce=c.nonce, start_hash=json.loads(data)["start_hash"],
    )  # fmt: skip
    c.broker.kill()
    c.broker.start()  # cache cleared again: only the database can refuse the replay now
    assert signed(c.broker, c.broker.sup_a, "create", body, nonce=nonce, stamp=stamp)[0] == 403
    assert c.client.find_launch_candidates(c.job, c.nonce) == [created]  # still exactly one


def test_broker_config_and_supervisor_key_files_must_be_owner_only(tmp_path):
    from app.utils.subprocess import ProcessRunner

    config = tmp_path / "broker.json"
    config.write_text("{}")
    config.chmod(0o640)  # group-readable: the keys would be exposed
    with pytest.raises(BrokerError):
        BrokerConfig.load(config)
    key = tmp_path / "supervisor.key"
    key.write_text("ab" * 32)
    key.chmod(0o644)
    result = ProcessRunner().run(
        [sys.executable, "-m", "app.services.ai_oci_test_supervisor", "--test-oci",
         "--broker-socket", "/tmp/none.sock", "--supervisor-id", str(uuid4()),
         "--broker-key-file", str(key)],
        cwd=BACKEND, timeout=60, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(BACKEND),
                                      "APP_ENVIRONMENT": "test", "DATABASE_URL": "sqlite://"},
        output_limit=2000,
    )  # fmt: skip
    assert result.returncode != 0  # refuses to start with a world-readable key file


@oci
def test_broker_output_never_contains_key_material_or_secrets(broker):
    """Provoke every failure class, then scan everything this broker process ever wrote."""
    a = broker.sup_a
    signed(broker, a, "runtime", {}, key=secrets.token_bytes(32))  # bad signature
    signed(broker, a, "create", {"job_id": "x"})  # schema error
    signed(broker, a, "create", {"job_id": str(uuid4()), "nonce": str(uuid4())})  # authz denial
    signed(broker, a, "inspect", {"job_id": str(uuid4()), "container_id": "a" * 64})
    raw_request(broker.socket, "/v1/runtime", b"\xff\xfe not json")  # garbage
    log = (broker.dir / "broker.log").read_text(errors="replace")
    for key in broker.keys.values():
        assert key not in log
    import re

    assert not re.search(r"[0-9a-f]{40,}", log)  # no key, secret, hash or container ID either


def test_azure_broker_requires_isolated_fixed_configuration(tmp_path):
    base = {
        "socket": "/tmp/x.sock",
        "docker": "/usr/local/bin/docker",
        "image_id": "sha256:" + "a" * 64,
        "database_url": "postgresql+psycopg://x/y",
        "worker_database_url": "postgresql+psycopg://x/y",
        "network": "mg-ai48-net",
        "snapshot_root": str(tmp_path),
        "seccomp_profile": str(SECCOMP),
        "user": "1000",
        "supervisors": {str(uuid4()): "ab" * 32},
        "provider": "azure",
        "azure_endpoint": "https://example.openai.azure.com",
        "azure_billing_profile": "koreacentral-global-standard-2026-03-01",
        "egress_gateway_url": "http://mg-egress:8080",
    }
    assert BrokerConfig(base).provider == "azure"
    for change in (
        {"azure_endpoint": "http://169.254.169.254"},
        {"egress_gateway_url": None},
        {"azure_billing_profile": "unknown"},
        {"allow_code_mount": True},
        {"entry": "probe", "allow_probe": True},
    ):
        with pytest.raises(BrokerError):
            BrokerConfig({**base, **change})
