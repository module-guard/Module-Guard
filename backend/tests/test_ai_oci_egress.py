"""Egress gateway: only the two OpenAI calls, only the pinned upstream, never a secret in a log.

In-process tests cover the gateway's decisions precisely; the Docker test then proves the NETWORK
layout (internal Worker network, gateway as the only route) against a fake HTTPS upstream. No real
OpenAI endpoint is ever contacted and no real API key exists anywhere in these tests.
"""

import datetime
import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.services import ai_oci_egress_gateway as gateway
from app.services.ai_oci_egress import EgressDenied, GatewayTransport

pytest_plugins = ["tests.test_ai_oci_termination"]
oci = pytest.mark.skipif(os.getenv("AI_OCI_INTEGRATION") != "1", reason="explicit OCI only")
KEY = "sk-test-" + secrets.token_hex(16)  # a sentinel: it exists only to be searched for in logs


# ----------------------------------------------------------------------------- certificates
def make_ca_and_cert(directory: Path, names: list[str]):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    def build(subject, issuer, key, signer, san=None, ca=False):
        now = datetime.datetime.now(datetime.UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        )
        if san:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName(n) for n in san]), critical=False
            )
        return builder.sign(signer, hashes.SHA256())

    ca_key, server_key = (
        ec.generate_private_key(ec.SECP256R1()),
        ec.generate_private_key(ec.SECP256R1()),
    )
    ca_cert = build("mg test ca", "mg test ca", ca_key, ca_key, ca=True)
    server_cert = build(names[0], "mg test ca", server_key, ca_key, san=names)
    pem = serialization.Encoding.PEM
    (directory / "ca.pem").write_bytes(ca_cert.public_bytes(pem))
    (directory / "server.pem").write_bytes(server_cert.public_bytes(pem))
    (directory / "server.key").write_bytes(
        server_key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    for name in ("ca.pem", "server.pem", "server.key"):
        (directory / name).chmod(0o644)


# The fake upstream is shared by the in-process and the Docker tests (same behaviours).
UPSTREAM_SCRIPT = r"""
import hashlib, json, os, ssl, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EXPECTED = os.environ.get("EXPECTED_AUTH_SHA256", "")
SEEN = os.environ.get("SEEN_FILE")

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        auth = self.headers.get("Authorization", "")
        if SEEN:
            with open(SEEN, "a") as f:
                f.write(json.dumps({"path": self.path, "headers": sorted(k.lower() for k in self.headers.keys()),
                                    "auth_ok": hashlib.sha256(auth.encode()).hexdigest() == EXPECTED}) + "\n")
        mode = body.get("fake")
        if mode == "redirect":
            self.send_response(302); self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.send_header("Content-Length", "0"); self.end_headers(); return
        if mode == "slow":
            time.sleep(15)
        data = b"x" * (5 << 20) if mode == "huge" else json.dumps({
            "auth_ok": hashlib.sha256(auth.encode()).hexdigest() == EXPECTED,
            "path": self.path, "usage": {"input_tokens": 1, "output_tokens": 1}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(os.environ["CERT"], os.environ["CERT_KEY"])
server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8443"))), Handler)
server.socket = context.wrap_socket(server.socket, server_side=True)
sys.stderr.write("upstream ready\n"); sys.stderr.flush()
server.serve_forever()
"""


# ----------------------------------------------------------------------------- address policy
@pytest.mark.parametrize(
    "address,allowed",
    [
        ("8.8.8.8", True), ("104.18.2.161", True), ("2606:4700:4700::1111", True),
        ("10.0.0.1", False), ("172.16.5.5", False), ("192.168.1.1", False), ("127.0.0.1", False),
        ("169.254.169.254", False),  # cloud metadata
        ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False), ("240.0.0.1", False),
        ("::1", False), ("fe80::1", False), ("fc00::1", False), ("fd00:ec2::254", False),
        ("::ffff:10.0.0.1", False), ("::ffff:169.254.169.254", False), ("::ffff:8.8.8.8", True),
        ("not-an-ip", False), ("", False), ("1.2.3", False),
    ],
)  # fmt: skip
def test_only_globally_routable_addresses_are_allowed(address, allowed):
    assert gateway.address_allowed(address) is allowed


def policy(**env):
    base = {"GW_UPSTREAM_HOST": "api.openai.com", "GW_API_KEY": KEY}
    return gateway.Policy({**base, **{k: str(v) for k, v in env.items()}})


def test_resolution_is_all_or_nothing_and_pins_one_address(monkeypatch):
    def fake(addresses):
        return lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (x, 443)) for x in addresses
        ]

    monkeypatch.setattr(gateway.socket, "getaddrinfo", fake(["104.18.2.161", "8.8.8.8"]))
    assert policy().resolve() == ["104.18.2.161", "8.8.8.8"]
    monkeypatch.setattr(
        gateway.socket, "getaddrinfo", fake(["104.18.2.161", "10.0.0.5"])
    )  # rebinding mix
    assert policy().resolve() is None
    monkeypatch.setattr(gateway.socket, "getaddrinfo", fake(["169.254.169.254"]))
    assert policy().resolve() is None
    monkeypatch.setattr(gateway.socket, "getaddrinfo", fake([]))
    assert policy().resolve() is None
    monkeypatch.setattr(gateway.socket, "getaddrinfo", fake(["10.0.0.5"]))
    assert policy(GW_ALLOW_PRIVATE_UPSTREAM="1").resolve() == [
        "10.0.0.5"
    ]  # explicit test hatch only


def test_gateway_needs_a_host_and_a_key():
    with pytest.raises(SystemExit):
        gateway.Policy({"GW_UPSTREAM_HOST": "api.openai.com"})
    with pytest.raises(SystemExit):
        gateway.Policy({"GW_API_KEY": KEY})


# ----------------------------------------------------------------------------- Worker transport
def captured_transport():
    seen = []

    def inner(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    return GatewayTransport("http://mg-egress:8080", inner=httpx.MockTransport(inner)), seen


def test_transport_rewrites_only_the_two_provider_calls_and_drops_credentials():
    transport, seen = captured_transport()
    client = httpx.Client(transport=transport)
    for path in ("/v1/responses", "/v1/responses/input_tokens"):
        response = client.post(
            f"https://api.openai.com{path}", json={"a": 1},
            headers={"Authorization": "Bearer WORKER-HELD", "Cookie": "x=1", "X-Other": "y"},
        )  # fmt: skip
        assert response.status_code == 200
    assert [str(r.url) for r in seen] == [
        "http://mg-egress:8080/v1/responses", "http://mg-egress:8080/v1/responses/input_tokens",
    ]  # fmt: skip
    assert all("authorization" not in r.headers and "cookie" not in r.headers for r in seen)
    assert all(set(r.headers) <= {"content-type", "content-length", "host"} for r in seen)


@pytest.mark.parametrize(
    "method,url",
    [
        ("GET", "https://api.openai.com/v1/responses"),
        ("POST", "https://api.openai.com/v1/files"),
        ("POST", "https://api.openai.com/v1/responses/extra"),
        ("POST", "https://api.openai.com/v1/responses?x=1"),
        ("POST", "https://api.openai.com/v1/responses#frag"),
        ("POST", "http://api.openai.com/v1/responses"),
        ("POST", "https://api.openai.com:8443/v1/responses"),
        ("POST", "https://user:pw@api.openai.com/v1/responses"),
        ("POST", "https://evil.example/v1/responses"),
        ("POST", "https://api.openai.com.evil.example/v1/responses"),
        ("POST", "https://169.254.169.254/v1/responses"),
        ("POST", "https://127.0.0.1/v1/responses"),
    ],
)  # fmt: skip
def test_transport_refuses_every_other_destination_without_sending(method, url):
    transport, seen = captured_transport()
    with pytest.raises(EgressDenied):
        httpx.Client(transport=transport).request(method, url, json={})
    assert seen == []  # nothing was ever sent anywhere


def test_transport_never_follows_or_returns_a_redirect():
    redirecting = httpx.MockTransport(
        lambda r: httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
    )
    transport = GatewayTransport("http://mg-egress:8080", inner=redirecting)
    with pytest.raises(EgressDenied):
        httpx.Client(transport=transport).post("https://api.openai.com/v1/responses", json={})


def test_transport_rejects_a_bad_gateway_url():
    for bad in ("https://mg-egress:8080", "http://mg-egress:8080/path", "mg-egress:8080"):
        with pytest.raises(EgressDenied):
            GatewayTransport(bad)


# ----------------------------------------------------------------------------- gateway, in process
class UpstreamServer:
    def __init__(self, directory: Path, cert_names, *, bad_ca=False):
        make_ca_and_cert(directory, cert_names)
        self.seen = directory / "seen.jsonl"
        env = {
            "CERT": str(directory / "server.pem"), "CERT_KEY": str(directory / "server.key"),
            "PORT": "0", "EXPECTED_AUTH_SHA256": hashlib.sha256(f"Bearer {KEY}".encode()).hexdigest(),
            "SEEN_FILE": str(self.seen),
        }  # fmt: skip
        namespace = {"__name__": "upstream"}
        source = UPSTREAM_SCRIPT.replace("server.serve_forever()", "")
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            exec(compile(source, "upstream", "exec"), namespace)  # builds `server` on a free port
        finally:
            for key, value in saved.items():
                os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.server = namespace["server"]
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.ca = str(directory / "ca.pem")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream(tmp_path):
    server = UpstreamServer(tmp_path, ["localhost"])
    yield server
    server.close()


def run_gateway(upstream, **overrides):
    env = {
        "GW_UPSTREAM_HOST": "localhost", "GW_UPSTREAM_PORT": upstream.port, "GW_API_KEY": KEY,
        "GW_CA_FILE": upstream.ca, "GW_ALLOW_PRIVATE_UPSTREAM": "1", "GW_TIMEOUT": "2",
        "GW_MAX_RESPONSE": 1 << 20, **overrides,
    }  # fmt: skip
    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.make_handler(policy(**env)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def post(server, path="/v1/responses", body=None, headers=None, raw_body=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
    payload = (
        raw_body if raw_body is not None else json.dumps(body if body is not None else {}).encode()
    )
    send = {"Content-Type": "application/json", **(headers or {})}
    connection.request("POST", path, payload, send)
    response = connection.getresponse()
    return response.status, response.read()


def test_gateway_forwards_with_its_own_key_and_nothing_from_the_client(upstream, capfd):
    server = run_gateway(upstream)
    try:
        status, data = post(
            server, body={"fake": "echo-auth"},
            headers={"Authorization": "Bearer WORKER-HELD", "Cookie": "s=1", "X-Forwarded-For": "1.2.3.4"},
        )  # fmt: skip
        assert (
            status == 200 and json.loads(data)["auth_ok"] is True
        )  # the gateway's key, not the client's
        seen = json.loads(upstream.seen.read_text().splitlines()[-1])
        assert seen["auth_ok"] is True
        assert not {"cookie", "x-forwarded-for"} & set(seen["headers"])  # nothing else is forwarded
    finally:
        server.shutdown()
    logged = capfd.readouterr()
    assert KEY not in logged.err and KEY not in logged.out and "WORKER-HELD" not in logged.err
    assert "Bearer" not in logged.err  # only "method path -> status" is ever logged


@pytest.mark.parametrize(
    "path,expected",
    [("/v1/files", 403), ("/v1/responses/", 403), ("/v1/responses?x=1", 400), ("/v1/../v1/responses", 400),
     ("/v1/%72esponses", 400), ("/v1/responses#x", 400), ("/", 403)],
)  # fmt: skip
# Note: the stdlib server collapses a leading "//" to "/" before the handler runs, so "//v1/responses"
# is exactly the allowlisted path (not an escape) and is deliberately not listed as a rejection.
def test_gateway_only_serves_the_exact_allowlisted_paths(upstream, path, expected):
    server = run_gateway(upstream)
    try:
        assert post(server, path=path)[0] == expected
        assert (
            not upstream.seen.exists() or upstream.seen.read_text() == ""
        )  # never reached upstream
    finally:
        server.shutdown()


def test_gateway_rejects_other_methods_content_types_and_oversized_bodies(upstream):
    server = run_gateway(upstream, GW_MAX_REQUEST=100)
    try:
        for method in ("GET", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "CONNECT"):
            connection = http.client.HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=10
            )
            connection.request(method, "/v1/responses")
            assert connection.getresponse().status in (405, 501)  # no general-proxy verbs
        assert post(server, headers={"Content-Type": "text/plain"})[0] == 415
        assert post(server, raw_body=b"x" * 101)[0] == 413
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        connection.request(
            "POST",
            "/v1/responses",
            headers={"Content-Type": "application/json", "Transfer-Encoding": "chunked"},
        )
        assert connection.getresponse().status == 400  # chunked bodies are refused
    finally:
        server.shutdown()


def test_gateway_never_follows_a_redirect_and_bounds_time_and_size(upstream):
    server = run_gateway(upstream, GW_TIMEOUT=1, GW_MAX_RESPONSE=1 << 20)
    try:
        assert post(server, body={"fake": "redirect"})[0] == 502  # 302 -> never followed
        assert post(server, body={"fake": "slow"})[0] == 504  # bounded wait
        assert post(server, body={"fake": "huge"})[0] == 502  # bounded response
    finally:
        server.shutdown()


def test_gateway_refuses_a_private_upstream_unless_the_test_hatch_is_set(upstream):
    server = run_gateway(upstream, GW_ALLOW_PRIVATE_UPSTREAM="0")
    try:
        assert post(server, body={"fake": "echo-auth"})[0] == 403  # loopback is not routable-public
        assert not upstream.seen.exists()  # and the connection was never attempted
    finally:
        server.shutdown()


def test_gateway_verifies_the_upstream_certificate(upstream, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    make_ca_and_cert(other, ["localhost"])  # a different, untrusted CA
    server = run_gateway(upstream, GW_CA_FILE=str(other / "ca.pem"))
    try:
        assert post(server, body={"fake": "echo-auth"})[0] == 502
    finally:
        server.shutdown()
    mismatched = run_gateway(upstream, GW_UPSTREAM_HOST="127.0.0.1")  # cert is for "localhost"
    try:
        assert post(mismatched, body={"fake": "echo-auth"})[0] == 502
    finally:
        mismatched.shutdown()
    assert not upstream.seen.exists()  # no request was ever sent over an unverified channel


# ----------------------------------------------------------------------------- real networks
def container_logs(container: str) -> str:
    """stdout AND stderr of a container (test helper; application code never reads stderr)."""
    import subprocess

    result = subprocess.run(
        ["/usr/local/bin/docker", "logs", container], capture_output=True, text=True, timeout=30
    )
    return result.stdout + result.stderr


def _wait_for_log(sandbox, container, text, seconds=40):
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if text in container_logs(container):
            return
        time.sleep(0.2)
    raise AssertionError(f"{text!r} never appeared in {container[:12]} logs")


@oci
def test_worker_has_exactly_one_route_out_and_it_is_the_gateway(
    pg, prepared, pg_url, tmp_path_factory
):
    """Worker net is internal; only the gateway also sits on the egress net that holds the upstream."""
    from tests.test_ai_oci_broker import build_worker_image, docker_runtime
    from tests.test_ai_oci_sandbox import run_probe

    sandbox, image = docker_runtime(), build_worker_image()
    suffix = uuid4().hex
    worker_net, egress_net = f"mg-ai48-w-{suffix}", f"mg-ai48-e-{suffix}"
    certs = tmp_path_factory.mktemp("egress-certs")
    certs.chmod(0o755)
    make_ca_and_cert(certs, ["fake-openai"])
    (certs / "upstream.py").write_text(UPSTREAM_SCRIPT)
    (certs / "api.key").write_text(KEY)
    for name in ("upstream.py", "api.key"):
        (certs / name).chmod(0o644)
    containers = []
    sandbox._run(["network", "create", "--internal", worker_net])  # no route out of this network
    sandbox._run(["network", "create", egress_net])  # the only network with an upstream behind it
    hardening = ["--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"]
    try:
        upstream = sandbox._run(
            ["create", *hardening, "--network", egress_net, "--network-alias", "fake-openai",
             "--mount", f"type=bind,src={certs},dst=/certs,readonly",
             "--env", "CERT=/certs/server.pem", "--env", "CERT_KEY=/certs/server.key",
             "--env", f"EXPECTED_AUTH_SHA256={hashlib.sha256(f'Bearer {KEY}'.encode()).hexdigest()}",
             "--entrypoint", "python", image, "/certs/upstream.py"]
        )  # fmt: skip
        containers.append(upstream)
        sandbox._run(["start", upstream])
        gate = sandbox._run(
            ["create", *hardening, "--network", worker_net, "--network-alias", "mg-egress",
             "--mount", f"type=bind,src={certs},dst=/certs,readonly",
             "--env", "GW_UPSTREAM_HOST=fake-openai", "--env", "GW_UPSTREAM_PORT=8443",
             "--env", "GW_CA_FILE=/certs/ca.pem", "--env", "GW_API_KEY_FILE=/certs/api.key",
             "--env", "GW_ALLOW_PRIVATE_UPSTREAM=1",  # TEST ONLY: the fake upstream is on a private net
             "--env", "GW_TIMEOUT=3", "--env", "GW_MAX_RESPONSE=1048576",
             "--entrypoint", "python", image, "-m", "app.services.ai_oci_egress_gateway"]
        )  # fmt: skip
        containers.append(gate)
        sandbox._run(["network", "connect", egress_net, gate])  # gateway bridges the two networks
        sandbox._run(["start", gate])
        _wait_for_log(sandbox, upstream, "upstream ready")
        _wait_for_log(sandbox, gate, "egress gateway listening")

        exit_code, _, out, worker, broker_log = run_probe(
            "egress", pg, prepared, pg_url, worker_net, tmp_path_factory,
            extra={"egress_gateway_url": "http://mg-egress:8080"},
        )  # fmt: skip
        assert exit_code == 0
        result = json.loads(out.splitlines()[-1])
        assert result["allowed"]["status"] == 200 and '"auth_ok": true' in result["allowed"]["body"]
        assert (
            result["allowed_input_tokens"]["status"] == 200
        )  # the gateway, not the Worker, held the key
        for name in (
            "other_path",
            "get_method",
            "other_host",
            "metadata_host",
            "plain_http",
            "query_string",
        ):
            assert "denied" in result[name], name  # refused client-side: nothing left the Worker
        assert result["upstream_redirect"]["status"] == 502  # a redirect is never followed
        assert result["upstream_slow"]["status"] == 504 and result["upstream_huge"]["status"] == 502
        assert (
            result["gateway_other_path"]["status"] == 403
        )  # abusing the gateway directly fails too
        assert result["gateway_get"]["status"] == 405 and result["gateway_query"]["status"] == 400
        assert result["direct_internet"] != "connected" and result["direct_metadata"] != "connected"

        # The sentinel key reached the upstream through the gateway only, and is nowhere else.
        everything = "\n".join(
            [out, broker_log, container_logs(gate), container_logs(upstream), container_logs(worker),
             sandbox._run(["inspect", worker]) if sandbox.exists(worker) else "",
             sandbox._run(["inspect", gate]), sandbox._run(["inspect", upstream])]
        )  # fmt: skip
        assert KEY not in everything
    finally:
        for container in containers:
            sandbox._run(["rm", "-f", container])
        for network in (worker_net, egress_net):
            try:
                sandbox._run(["network", "rm", network])
            except Exception:
                pass
        shutil.rmtree(certs, ignore_errors=True)


def test_azure_gateway_transport_is_pinned_and_strips_credentials():
    seen = []

    def record(request):
        seen.append(request)
        return httpx.Response(200, json={"status": "completed"})

    transport = GatewayTransport(
        "http://mg-egress:8080",
        azure_endpoint="https://example.openai.azure.com",
        inner=httpx.MockTransport(record),
    )
    transport.handle_request(
        httpx.Request(
            "POST",
            "https://example.openai.azure.com/openai/v1/responses",
            headers={"api-key": "worker-secret", "Cookie": "private"},
            json={},
        )
    )
    assert seen[0].url.path == "/openai/v1/responses"
    assert "api-key" not in seen[0].headers and "cookie" not in seen[0].headers
    for url in (
        "https://other.openai.azure.com/openai/v1/responses",
        "https://example.openai.azure.com/openai/v1/responses?bad=1",
        "https://example.openai.azure.com/openai/v1/models",
    ):
        with pytest.raises(EgressDenied):
            transport.handle_request(httpx.Request("POST", url))


def test_azure_gateway_policy_requires_fixed_https_host():
    policy = gateway.Policy(
        {
            "GW_PROVIDER": "azure",
            "AZURE_AI_FOUNDRY_ENDPOINT": "https://example.openai.azure.com",
            "AZURE_AI_FOUNDRY_API_KEY": "example-key",
        }
    )
    assert policy.host == "example.openai.azure.com"
    assert policy.allowed == {("POST", "/openai/v1/responses")}
    assert policy.azure
    with pytest.raises(SystemExit):
        gateway.Policy(
            {
                "GW_PROVIDER": "azure",
                "AZURE_AI_FOUNDRY_ENDPOINT": "https://example.openai.azure.com",
                "AZURE_AI_FOUNDRY_API_KEY": "example-key",
                "GW_ALLOW_PRIVATE_UPSTREAM": "1",
            }
        )
