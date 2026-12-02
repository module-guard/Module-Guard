"""OS-user / socket-permission recipe, checked in a throwaway UNPRIVILEGED Linux container.

What this proves: the repository's own provision-users.sh and bind_socket() produce a permission
layout in which Supervisor, API and Worker identities cannot read the broker config, other
Supervisors' keys, the egress key or the Docker socket, while a Supervisor can reach the broker.
What it does NOT prove: a real host (systemd units, a rootless dockerd, cgroup delegation) -
run tests/test_ai_oci_linux_host.py on a Linux host for that. The container has default
capabilities only (no --privileged, no Docker socket, no network).
"""

import json
import os
from pathlib import Path

import pytest

from tests.test_ai_oci_broker import BACKEND, build_worker_image, docker_runtime

oci = pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI only")
DENIED = "EACCES"


@oci
def test_permission_matrix_of_the_provisioned_layout():
    sandbox = docker_runtime()
    out = sandbox._run(
        ["run", "--rm", "--user", "0", "--network", "none", "--pids-limit", "64", "--memory", "256m",
         "--security-opt", "no-new-privileges:true", "--workdir", "/app",
         "--env", "PYTHONPATH=/app", "--env", "PYTHONDONTWRITEBYTECODE=1",
         "--mount", f"type=bind,src={BACKEND / 'docs' / 'ai-oci-deploy'},dst=/deploy,readonly",
         "--mount", f"type=bind,src={Path(__file__).with_name('oci_userland_probe.py')},dst=/probe.py,readonly",
         "--entrypoint", "sh", build_worker_image(), "-c",
         "sh /deploy/provision-users.sh >/dev/null && python /probe.py"]
    )  # fmt: skip
    result = json.loads(out.splitlines()[-1])
    modes, who = result["modes"], result["personas"]

    # sockets are exactly as restrictive as designed
    assert modes["broker_sock"] == {
        "mode": "0o660",
        "owner": "mg-broker",
        "group": "mg-broker-clients",
    }
    assert modes["docker_sock"] == {"mode": "0o600", "owner": "mg-broker", "group": "mg-broker"}

    for supervisor, own, other in (
        ("supervisor_a", "key_a", "key_b"),
        ("supervisor_b", "key_b", "key_a"),
    ):
        s = who[supervisor]
        assert s["broker_socket"] == "ok"  # a Supervisor reaches the broker ...
        assert s["docker_socket"] == DENIED and s["docker_dir"] == DENIED  # ... never Docker
        assert s[own] == "ok" and s[other] == DENIED  # its own key only, never a peer's
        assert s["broker_config"] == DENIED and s["egress_key"] == DENIED
        assert s["snapshots"] == DENIED and s["uid"] != 0

    api = who["api"]  # the API server: no broker, no Docker, no keys; it owns the snapshots
    assert api["broker_socket"] == DENIED and api["docker_socket"] == DENIED
    assert api["broker_config"] == api["key_a"] == api["key_b"] == api["egress_key"] == DENIED
    assert api["snapshots"] == "ok"

    for persona in ("worker", "nobody"):  # a Worker uid / any stranger reaches nothing at all
        assert {k: v for k, v in who[persona].items() if k != "uid"} == {
            k: DENIED for k in who[persona] if k != "uid"
        }, persona
    assert who["worker"]["uid"] == 10001

    broker = who["broker"]  # the broker owns Docker and its config, and not the Supervisors' keys
    assert broker["broker_socket"] == "ok" and broker["docker_socket"] == "ok"
    assert broker["broker_config"] == "ok" and broker["egress_key"] == "ok"
    assert broker["key_a"] == DENIED and broker["key_b"] == DENIED
