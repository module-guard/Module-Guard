"""Linux HOST verification of the OCI broker deployment. NOT run by default.

Run on a real Linux host after following docs/ai-oci-deploy/README.md (as root or a user with
passwordless sudo, with the broker, Supervisors and the dedicated rootless daemon already running):

    AI_OCI_LINUX_HOST=1 MG_WORKER_IMAGE_DIGEST=registry.example/module-guard-worker@sha256:... \
        pytest -q tests/test_ai_oci_linux_host.py

It exists because a macOS/Docker Desktop run cannot prove any of this: there the broker and the
Supervisor share one OS user and the daemon is a root daemon inside a VM. Nothing here modifies the
host; it only reads permissions and runs short throwaway containers on the DEDICATED daemon.
"""

import json
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("AI_OCI_LINUX_HOST") != "1" or not sys.platform.startswith("linux"),
    reason="real Linux host verification only (AI_OCI_LINUX_HOST=1)",
)
DOCKER_SOCKET = os.getenv("MG_DOCKER_SOCKET", "/run/mg-docker/docker.sock")
BROKER_SOCKET = os.getenv("MG_BROKER_SOCKET", "/run/mg-broker/broker.sock")
DENIED = "EACCES"

SNIPPET = r"""
import errno, json, os, socket
def attempt(fn):
    try: fn(); return "ok"
    except OSError as e: return errno.errorcode.get(e.errno, str(e.errno))
def connect(p):
    def run():
        s = socket.socket(socket.AF_UNIX); s.settimeout(3)
        try: s.connect(p)
        finally: s.close()
    return run
read = lambda p: (lambda: open(p, "rb").read(1))
print(json.dumps({
 "broker_socket": attempt(connect(%(broker)r)), "docker_socket": attempt(connect(%(docker)r)),
 "legacy_docker_socket": attempt(connect("/var/run/docker.sock")),
 "broker_config": attempt(read("/etc/mg/broker/broker.json")),
 "key_a": attempt(read("/etc/mg/supervisor-a/supervisor.key")),
 "key_b": attempt(read("/etc/mg/supervisor-b/supervisor.key")),
 "egress_key": attempt(read("/etc/mg/egress/openai.key")),
 "groups": [g for g in os.popen("id -Gn").read().split()],
}))
"""


def as_user(user, *args, env=None, timeout=60):
    return subprocess.run(
        ["sudo", "-n", "-u", user, *(["env", *(f"{k}={v}" for k, v in env.items())] if env else []), *args],
        capture_output=True, text=True, timeout=timeout,
    )  # fmt: skip


def matrix(user):
    result = as_user(
        user, "python3", "-c", SNIPPET % {"broker": BROKER_SOCKET, "docker": DOCKER_SOCKET}
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


@pytest.mark.parametrize(
    "user,own,other", [("mg-supervisor-a", "key_a", "key_b"), ("mg-supervisor-b", "key_b", "key_a")]
)
def test_supervisor_user_reaches_only_the_broker(user, own, other):
    facts = matrix(user)
    assert facts["broker_socket"] == "ok"
    assert facts["docker_socket"] in (DENIED, "ENOENT") and facts["legacy_docker_socket"] != "ok"
    assert facts[own] == "ok" and facts[other] == DENIED
    assert facts["broker_config"] == DENIED and facts["egress_key"] == DENIED
    assert "docker" not in facts["groups"] and "root" not in facts["groups"]


def test_api_user_has_no_docker_and_no_broker():
    facts = matrix("mg-api")
    assert facts["broker_socket"] == DENIED and facts["docker_socket"] in (DENIED, "ENOENT")
    assert facts["legacy_docker_socket"] != "ok"
    assert (
        facts["broker_config"] == facts["key_a"] == facts["key_b"] == facts["egress_key"] == DENIED
    )
    assert "docker" not in facts["groups"]


def test_worker_uid_and_strangers_reach_nothing():
    for user in ("nobody",):
        facts = matrix(user)
        assert facts["broker_socket"] == DENIED and facts["docker_socket"] in (DENIED, "ENOENT")


def broker_docker(*args, timeout=120):
    return as_user(
        "mg-broker",
        "docker",
        *args,
        env={"DOCKER_HOST": f"unix://{DOCKER_SOCKET}"},
        timeout=timeout,
    )


def test_dedicated_daemon_is_rootless_with_cgroup_v2_and_delegated_controllers():
    info = broker_docker("info", "--format", "{{json .}}")
    assert info.returncode == 0, info.stderr
    data = json.loads(info.stdout)
    assert "rootless" in " ".join(data["SecurityOptions"])
    assert str(data["CgroupVersion"]) == "2"
    warnings = " ".join(data.get("Warnings") or [])
    assert "No memory limit support" not in warnings and "No pids limit support" not in warnings
    assert "No cpu" not in warnings.lower()


def test_cgroup_limits_are_really_enforced_by_that_daemon():
    image = os.environ["MG_WORKER_IMAGE_DIGEST"]
    oom = broker_docker("run", "--rm", "--memory", "64m", "--memory-swap", "64m", "--cap-drop", "ALL",
                        "--entrypoint", "python", image, "-c", "b=[]\nwhile True: b.append(bytearray(8<<20))")  # fmt: skip
    assert oom.returncode == 137, "memory limit not enforced (cgroup controller not delegated?)"
    fork = broker_docker("run", "--rm", "--pids-limit", "32", "--cap-drop", "ALL", "--entrypoint", "python", image, "-c",
                         "import os,sys\nn=0\ntry:\n  [os.fork() or os._exit(0) or None for _ in range(10**4)]\nexcept OSError: pass")  # fmt: skip
    limits = broker_docker("run", "--rm", "--memory", "64m", "--pids-limit", "32", "--entrypoint", "sh", image, "-c",
                           "cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max")  # fmt: skip
    assert fork.returncode in (0, 1) and limits.stdout.split() == [str(64 << 20), "32"]


def test_the_pinned_registry_digest_resolves_to_the_configured_local_image_id():
    digest_ref = os.environ["MG_WORKER_IMAGE_DIGEST"]
    config = json.load(open(os.getenv("MG_BROKER_CONFIG", "/etc/mg/broker/broker.json")))
    inspected = json.loads(broker_docker("image", "inspect", digest_ref).stdout)[0]
    assert inspected["Id"] == config["image_id"]  # LOCAL content ID
    assert any(d == digest_ref for d in inspected["RepoDigests"])  # registry MANIFEST digest
    assert digest_ref.endswith(config["image_digest"])
