"""Test-only in-container probe: reports what the OCI sandbox ACTUALLY enforces.

Selected only by a broker configured with `allow_probe` (never by a request). It never reads the DB,
the snapshot, or any secret; it prints one JSON document so a test can assert the kernel-level facts
(capabilities, no_new_privs, seccomp, cgroup limits, mounts, network reachability) from the inside.
"""

import argparse
import ctypes
import errno
import json
import os
import platform
import socket
import sys
import time


def _status():
    out = {}
    for line in open("/proc/self/status"):
        key, _, value = line.partition(":")
        if key in ("CapEff", "CapBnd", "CapPrm", "NoNewPrivs", "Seccomp", "Seccomp_filters", "Uid"):
            out[key] = value.strip()
    return out


def _read(path):
    try:
        return open(path).read().strip()
    except OSError as error:
        return f"unreadable:{errno.errorcode.get(error.errno, error.errno)}"


def _syscall_errno():
    numbers = {"aarch64": 219, "x86_64": 250}  # keyctl: denied by our seccomp profile
    nr = numbers.get(platform.machine())
    if nr is None:
        return None
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall(nr, 0, -3, 0)
    return ctypes.get_errno()


def _connect(host, port, timeout=2.0):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return "connected"
    except OSError as error:
        return errno.errorcode.get(error.errno, type(error).__name__)


def _writable(path):
    try:
        with open(path, "w") as handle:
            handle.write("x")
        os.unlink(path)
        return True
    except OSError:
        return False


def inspect():
    mounts = []
    for line in open("/proc/self/mountinfo"):
        parts = line.split()
        target, options = parts[4], parts[5].split(",")
        if target.startswith(("/app", "/work", "/tmp")) or "docker.sock" in line:
            mounts.append({"target": target, "ro": "ro" in options})
    return {
        **_status(),
        "uid": os.getuid(),
        "keyctl_errno": _syscall_errno(),
        "memory_max": _read("/sys/fs/cgroup/memory.max"),
        "pids_max": _read("/sys/fs/cgroup/pids.max"),
        "cpu_max": _read("/sys/fs/cgroup/cpu.max"),
        "root_writable": _writable("/probe-root-write"),
        "tmp_writable": _writable("/tmp/probe-write"),
        "docker_sock_present": os.path.exists("/var/run/docker.sock"),
        "mounts": mounts,
        "env_has_api_key": any(
            "API_KEY" in key or "OPENAI" in key.replace("AI_OPENAI_GATEWAY_URL", "")
            for key in os.environ
        ),  # fmt: skip
        "direct_internet": _connect("1.1.1.1", 443),
        "direct_metadata": _connect("169.254.169.254", 80),
        "direct_dns_external": _connect("example.com", 443),
    }


def oom():
    blocks = []
    while True:  # allocate until the cgroup memory limit kills this process
        blocks.append(bytearray(8 * 1024 * 1024))
        for index in range(0, len(blocks[-1]), 4096):
            blocks[-1][index] = 1


def forkbomb():
    children = 0
    try:
        for _ in range(500):
            pid = os.fork()
            if pid == 0:
                time.sleep(30)
                os._exit(0)
            children += 1
    except OSError as error:
        return {"forked": children, "error": errno.errorcode.get(error.errno, error.errno)}
    return {"forked": children, "error": None}


def egress():
    import httpx

    from app.services.ai_oci_egress import EgressDenied, GatewayTransport

    gateway = os.environ["AI_OPENAI_GATEWAY_URL"]
    client = httpx.Client(transport=GatewayTransport(gateway, timeout=6), timeout=8)
    results = {}

    def attempt(name, method, url, body=None):
        try:
            response = client.request(method, url, json=body)
            results[name] = {"status": response.status_code, "body": response.text[:200]}
        except EgressDenied as error:
            results[name] = {"denied": str(error)}
        except httpx.HTTPError as error:
            results[name] = {"error": type(error).__name__}

    ok = "https://api.openai.com/v1/responses"
    attempt("allowed", "POST", ok, {"fake": "echo-auth"})
    attempt(
        "allowed_input_tokens",
        "POST",
        "https://api.openai.com/v1/responses/input_tokens",
        {"fake": "echo-auth"},
    )
    attempt("other_path", "POST", "https://api.openai.com/v1/files", {})
    attempt("get_method", "GET", ok)
    attempt("other_host", "POST", "https://evil.example/v1/responses", {})
    attempt("metadata_host", "POST", "https://169.254.169.254/v1/responses", {})
    attempt("plain_http", "POST", "http://api.openai.com/v1/responses", {})
    attempt("query_string", "POST", ok + "?x=1", {})
    attempt("upstream_redirect", "POST", ok, {"fake": "redirect"})
    attempt("upstream_slow", "POST", ok, {"fake": "slow"})
    attempt("upstream_huge", "POST", ok, {"fake": "huge"})
    raw = httpx.Client(timeout=8, trust_env=False)  # bypasses the transport: abuse of the gateway
    try:
        results["gateway_other_path"] = {
            "status": raw.post(gateway + "/v1/files", json={}).status_code
        }
        results["gateway_get"] = {"status": raw.get(gateway + "/v1/responses").status_code}
        results["gateway_query"] = {
            "status": raw.post(gateway + "/v1/responses?x=1", json={}).status_code
        }
    except httpx.HTTPError as error:
        results["gateway_abuse_error"] = type(error).__name__
    results["direct_internet"] = _connect("1.1.1.1", 443)
    results["direct_metadata"] = _connect("169.254.169.254", 80)
    return results


ACTIONS = {"inspect": inspect, "oom": oom, "forkbomb": forkbomb, "egress": egress}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--action", choices=sorted(ACTIONS), required=True)
    args = parser.parse_args()
    sys.stdout.write(json.dumps(ACTIONS[args.action]()) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
