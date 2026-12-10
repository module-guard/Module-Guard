"""Restricted egress gateway for the model provider. Run by the operator, never by a Worker.

Worker --http--> gateway --TLS--> ONE fixed upstream host:port. The gateway:
  * only accepts POST to an exact path allowlist (no query string, no encoded tricks);
  * resolves the upstream itself and refuses private, loopback, link-local (incl. cloud metadata),
    CGNAT, multicast, reserved and unspecified addresses, checking EVERY resolved address and then
    connecting to the pinned address (so DNS rebinding cannot swap it between check and connect);
  * verifies the upstream certificate for the configured host name;
  * adds the API key itself and never forwards any client credential or header;
  * never follows a redirect (a 3xx from upstream becomes a 502);
  * caps request/response size and time, and logs only method, path and status (never headers,
    bodies or keys).
It is a plain Python process; the isolation that makes it the only route out is the network layout
(Worker network `internal`, gateway attached to both that and an egress network).
"""

import http.client
import ipaddress
import json
import os
import socket
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

DEFAULT_ALLOWED = {("POST", "/v1/responses"), ("POST", "/v1/responses/input_tokens")}
_EXTRA_BLOCKED = [
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT
    ipaddress.ip_network("169.254.0.0/16"),  # link-local incl. 169.254.169.254 metadata
    ipaddress.ip_network("fd00:ec2::/32"),  # AWS IPv6 metadata
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
]


def address_allowed(text: str) -> bool:
    """True only for a globally routable unicast address."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped  # ::ffff:10.0.0.1 is the private address it wraps
    if (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified or not ip.is_global
    ):  # fmt: skip
        return False
    return not any(ip in net for net in _EXTRA_BLOCKED if ip.version == net.version)


class Policy:
    def __init__(self, env=os.environ):
        self.azure = env.get("GW_PROVIDER") == "azure"
        if self.azure:
            from app.ai.provider import azure_base_url

            self.host = urlsplit(azure_base_url(env.get("AZURE_AI_FOUNDRY_ENDPOINT", ""))).hostname
        else:
            self.host = env.get("GW_UPSTREAM_HOST", "")
        self.port = int(env.get("GW_UPSTREAM_PORT", "443"))
        self.allowed = {("POST", "/openai/v1/responses")} if self.azure else DEFAULT_ALLOWED
        self.timeout = float(env.get("GW_TIMEOUT", "10"))
        self.max_request = int(env.get("GW_MAX_REQUEST", str(1 << 20)))
        self.max_response = int(env.get("GW_MAX_RESPONSE", str(4 << 20)))
        self.ca_file = env.get("GW_CA_FILE") or None  # test CA for the fake upstream only
        self.allow_private = env.get("GW_ALLOW_PRIVATE_UPSTREAM") == "1"  # test-only escape hatch
        key_file = env.get("GW_API_KEY_FILE")
        self.api_key = (
            open(key_file).read().strip()
            if key_file
            else env.get("AZURE_AI_FOUNDRY_API_KEY" if self.azure else "GW_API_KEY", "")
        )
        if self.azure and (self.port != 443 or self.allow_private or self.ca_file):
            raise SystemExit("invalid Azure gateway policy")
        if not self.host or not self.api_key:
            raise SystemExit("gateway needs an upstream host and an API key (file preferred)")

    def resolve(self):
        """Every resolved address, in order, or None when ANY of them is not allowed.

        All-or-nothing: a name that resolves to even one private/metadata address is refused
        (DNS rebinding). The caller connects to these exact addresses, never re-resolving."""
        infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(info[4][0] for info in infos))
        if not addresses or (
            not self.allow_private and not all(address_allowed(a) for a in addresses)
        ):
            return None
        return addresses


def forward(policy: Policy, path: str, body: bytes):
    """-> (status, payload bytes). 3xx, oversized or failing upstream answers become errors."""
    addresses = policy.resolve()
    if addresses is None:
        return 403, b'{"error":"upstream address not allowed"}'
    context = ssl.create_default_context(cafile=policy.ca_file)
    tls = None
    for address in addresses:  # pinned: only addresses that passed the check are ever tried
        try:
            raw = socket.create_connection((address, policy.port), timeout=policy.timeout)
        except OSError:
            continue
        try:
            tls = context.wrap_socket(raw, server_hostname=policy.host)  # verifies cert for host
            break
        except (OSError, ssl.SSLError):
            raw.close()
    if tls is None:
        return 502, b'{"error":"upstream connect failed"}'
    try:
        connection = http.client.HTTPSConnection(policy.host, policy.port, timeout=policy.timeout)
        connection.sock = tls
        connection.request(
            "POST", path, body,
            {"Content-Type": "application/json", "Accept": "application/json",
             **({"api-key": policy.api_key} if policy.azure else {"Authorization": f"Bearer {policy.api_key}"}), "User-Agent": "module-guard-egress/1"},
        )  # fmt: skip
        response = connection.getresponse()
        if 300 <= response.status < 400:
            return 502, b'{"error":"upstream redirect refused"}'
        data = response.read(policy.max_response + 1)
        if len(data) > policy.max_response:
            return 502, b'{"error":"upstream response too large"}'
        return response.status, data
    except (TimeoutError, socket.timeout):
        return 504, b'{"error":"upstream timeout"}'
    except (OSError, http.client.HTTPException):
        return 502, b'{"error":"upstream failed"}'
    finally:
        tls.close()


def make_handler(policy: Policy):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):  # nothing from the request is ever logged here
            pass

        def _send(self, status: int, data: bytes):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            sys.stderr.write(f"egress {self.command} {self.path.split('?')[0]} -> {status}\n")
            sys.stderr.flush()

        def _deny(self, status, message):
            self._send(status, json.dumps({"error": message}).encode())

        def do_POST(self):
            path = self.path
            if "?" in path or "#" in path or "%" in path or ".." in path or "//" in path:
                return self._deny(400, "path")
            if ("POST", path) not in policy.allowed:
                return self._deny(403, "not allowed")
            if self.headers.get("Transfer-Encoding"):
                return self._deny(400, "length required")
            try:
                length = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                length = -1
            if not 0 <= length <= policy.max_request:
                return self._deny(413 if length > 0 else 400, "body")
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return self._deny(415, "content type")
            status, data = forward(policy, path, self.rfile.read(length))
            self._send(status, data)

        def _other(self):
            self._deny(405, "method")

        do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _other
        do_CONNECT = _other  # not a general proxy: no tunnels

    return Handler


def main():
    policy = Policy()
    server = ThreadingHTTPServer(
        ("0.0.0.0", int(os.environ.get("GW_PORT", "8080"))), make_handler(policy)
    )
    server.daemon_threads = True
    sys.stderr.write("egress gateway listening\n")
    sys.stderr.flush()
    server.serve_forever()


if __name__ == "__main__":
    main()
