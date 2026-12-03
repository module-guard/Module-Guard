"""What a broker-created Worker container is ACTUALLY limited to, observed from inside it.

Environment: whatever Linux kernel the Docker daemon runs on. On macOS that is Docker Desktop's
LinuxKit VM with a root daemon, so this proves the policy reaches the kernel there; it does NOT
prove rootless-daemon behaviour or cgroup delegation on a production host (see
backend/docs/ai-oci-deploy/README.md and tests/test_ai_oci_linux_host.py for those).

Needs AI_OCI_INTEGRATION=1. No Terraform and no model API: the probe has no secrets, no DB access.
"""

import json
import os
import secrets
from uuid import uuid4

import pytest

from tests.test_ai_oci_broker import (
    BrokerProc,
    base_config,
    build_worker_image,
    docker_runtime,
    finish_ctx,
    make_worker,
    prepare_ctx,
    register,
)

pytest_plugins = ["tests.test_ai_oci_termination"]
oci = pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI only")
MEMORY_MB, PIDS = 64, 32


@pytest.fixture(scope="module")
def probe_net():
    if os.getenv("AI_OCI_INTEGRATION") != "1":
        pytest.skip("explicit OCI only")
    sandbox = docker_runtime()
    name = "mg-ai48-" + uuid4().hex
    sandbox._run(["network", "create", "--internal", name])
    yield name
    sandbox._run(["network", "rm", name])


def run_probe(action, pg, prepared, pg_url, probe_net, tmp_path_factory, extra=None):
    snapshots = tmp_path_factory.mktemp("probe-snapshots")
    snapshots.chmod(0o755)
    keys = {str(uuid4()): secrets.token_hex(32), str(uuid4()): secrets.token_hex(32)}
    config = base_config(
        image_id=build_worker_image(), pg_url=pg_url, net=probe_net, snapshot_root=snapshots,
        entry="probe", allow_probe=True, probe_action=action, memory=f"{MEMORY_MB}m", pids=PIDS,
        **(extra or {}),
    )  # fmt: skip
    proc = BrokerProc(config, keys).start()
    proc.sup_a, proc.sup_b = list(keys)
    proc.image_id = config["image_id"]
    ctx = prepare_ctx(proc, prepared)
    try:
        made = make_worker(ctx)
        register(ctx, made)
        ctx.client.approve(ctx.job, made["container_id"])
        ctx.client.start(made["container_id"], ctx.job)
        sandbox = docker_runtime()
        exit_code = int(sandbox._run(["wait", made["container_id"]]))
        state = json.loads(
            sandbox._run(["inspect", "--format", "{{json .State}}", made["container_id"]])
        )
        out = sandbox._run(["logs", made["container_id"]])
        broker_log = (proc.dir / "broker.log").read_text(errors="replace")
        return exit_code, state, out, made["container_id"], broker_log
    finally:
        finish_ctx(ctx)
        proc.stop()


@oci
def test_kernel_enforces_the_fixed_sandbox_inside_the_container(
    pg, prepared, pg_url, probe_net, tmp_path_factory
):
    exit_code, _, out, *_ = run_probe("inspect", pg, prepared, pg_url, probe_net, tmp_path_factory)
    assert exit_code == 0
    facts = json.loads(out.splitlines()[-1])
    assert facts["uid"] == os.getuid() != 0  # not root
    assert int(facts["CapEff"], 16) == 0 and int(facts["CapBnd"], 16) == 0  # no capability at all
    assert facts["NoNewPrivs"] == "1"
    assert facts["Seccomp"] == "2" and int(facts["Seccomp_filters"]) >= 1  # OUR filter is loaded
    assert facts["keyctl_errno"] == 1  # a syscall our profile denies fails with EPERM
    assert facts["memory_max"] == str(MEMORY_MB * 1024 * 1024)  # cgroup v2 limits really applied
    assert facts["pids_max"] == str(PIDS)
    assert facts["cpu_max"].split()[0] == facts["cpu_max"].split()[1]  # exactly one CPU
    assert facts["root_writable"] is False and facts["tmp_writable"] is True  # read-only root
    assert facts["docker_sock_present"] is False
    assert not [m for m in facts["mounts"] if m["target"] in ("/app", "/work")]  # no host mounts
    assert facts["env_has_api_key"] is False  # no API key in a Worker's environment
    for key in ("direct_internet", "direct_metadata", "direct_dns_external"):
        assert facts[key] != "connected", key  # the internal network has no route out


@oci
def test_memory_limit_kills_a_runaway_worker(pg, prepared, pg_url, probe_net, tmp_path_factory):
    exit_code, state, *_ = run_probe("oom", pg, prepared, pg_url, probe_net, tmp_path_factory)
    assert exit_code == 137 and state["OOMKilled"] is True


@oci
def test_pid_limit_stops_a_fork_bomb(pg, prepared, pg_url, probe_net, tmp_path_factory):
    exit_code, _, out, *_ = run_probe("forkbomb", pg, prepared, pg_url, probe_net, tmp_path_factory)
    result = json.loads(out.splitlines()[-1])
    assert result["error"] == "EAGAIN" and 0 < result["forked"] < PIDS
