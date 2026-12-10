"""Supervisor-side client of the OCI runtime broker. Holds no Docker access and no Docker path.

It implements the same named runtime protocol as the direct test runtime (`owner`,
`runtime_identity`, `inspect`, `exists`, `find_launch_candidates`, `start`, `stop`, `kill`,
`remove`) so the Finalizer, Terminator and orphan recovery run unchanged on top of it.
"""

import hashlib
import hmac
import http.client
import json
import re
import secrets
import socket
import time
from pathlib import Path
from uuid import UUID

from app.services.ai_oci_test_isolation import IsolationError, RuntimeUnavailable

_HEX64 = re.compile(r"[0-9a-f]{64}")
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
MAX_RESPONSE = 65536


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("broker", timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


class BrokerRuntime:
    def __init__(
        self, socket_path: Path, supervisor_id: UUID, key_hex: str, *, timeout=20.0, key_id=None
    ):
        self.socket_path, self.owner = str(socket_path), str(supervisor_id)
        self._key, self.key_id = bytes.fromhex(key_hex), key_id
        self.timeout = timeout

    # ------------------------------------------------------------------ transport
    def _call(self, op: str, **fields) -> dict:
        body = json.dumps(fields, separators=(",", ":")).encode()
        path, stamp, nonce = f"/v1/{op}", str(int(time.time())), secrets.token_hex(16)
        signature = hmac.new(
            self._key,
            f"POST\n{path}\n{stamp}\n{nonce}\n{hashlib.sha256(body).hexdigest()}".encode(),
            hashlib.sha256,
        ).hexdigest()
        headers = {
            "X-MG-Supervisor": self.owner, "X-MG-Timestamp": stamp, "X-MG-Nonce": nonce,
            "X-MG-Signature": signature, "Content-Type": "application/json",
        }  # fmt: skip
        if self.key_id:
            headers["X-MG-Key-Id"] = self.key_id
        connection = _UnixConnection(self.socket_path, self.timeout)
        try:
            connection.request("POST", path, body, headers)
            response = connection.getresponse()
            data = response.read(MAX_RESPONSE + 1)
        except (OSError, http.client.HTTPException):
            raise RuntimeUnavailable("broker unreachable") from None
        finally:
            connection.close()
        if response.status == 503 or len(data) > MAX_RESPONSE:
            raise RuntimeUnavailable("broker unavailable")
        if response.status != 200:
            # 401/403/404/409/5xx: an answer, and a negative one. Never retried as success.
            raise IsolationError(f"broker refused ({response.status})")
        try:
            payload = json.loads(data)
        except ValueError:
            raise IsolationError("malformed broker response") from None
        if not isinstance(payload, dict):
            raise IsolationError("malformed broker response")
        return payload

    @staticmethod
    def _field(payload, key, kind, pattern=None):
        value = payload.get(key)
        if not isinstance(value, kind) or isinstance(value, bool) != (kind is bool):
            raise IsolationError("malformed broker response")
        if pattern is not None and not pattern.fullmatch(value):
            raise IsolationError("malformed broker response")
        return value

    # ------------------------------------------------------------------ runtime protocol
    def runtime_identity(self):
        return self._field(self._call("runtime"), "runtime_id", str, _HEX64)

    def provider(self):
        provider = self._field(self._call("runtime"), "provider", str)
        if provider not in {"azure", "test-fake"}:
            raise IsolationError("unsupported broker provider")
        return provider

    def approved_image_id(self):
        return self._field(self._call("runtime"), "image_id", str, _IMAGE)

    def approved_image_digest(self):
        """Registry manifest digest the broker pinned, or None. Not the local content ID."""
        value = self._call("runtime").get("image_digest")
        if value is not None and not (isinstance(value, str) and _IMAGE.fullmatch(value)):
            raise IsolationError("malformed broker response")
        return value

    def create_worker(self, job_id, nonce) -> dict:
        r = self._call("create", job_id=str(job_id), nonce=str(nonce))
        return {
            "container_id": self._field(r, "container_id", str, _HEX64),
            "image_id": self._field(r, "image_id", str, _IMAGE),
            "runtime_id": self._field(r, "runtime_id", str, _HEX64),
            "start_hash": self._field(r, "start_hash", str, _HEX64),
        }

    def inspect(self, container_id: str, job_id: UUID):
        r = self._call("inspect", job_id=str(job_id), container_id=container_id)
        if self._field(r, "container_id", str, _HEX64) != container_id:
            raise IsolationError("broker answered for another container")
        exit_code = r.get("exit_code")
        if exit_code is not None and (type(exit_code) is not int):
            raise IsolationError("malformed broker response")
        nonce = r.get("nonce")
        if nonce is not None and not isinstance(nonce, str):
            raise IsolationError("malformed broker response")
        return {
            "running": self._field(r, "running", bool),
            "pid": r.get("pid"),
            "image_id": self._field(r, "image_id", str, _IMAGE),
            "status": self._field(r, "status", str),
            "exit_code": exit_code,
            "nonce": nonce,
        }

    def exists(self, container_id: str, job_id: UUID | None = None):
        if job_id is None:
            raise IsolationError("job scope required")
        return self._field(
            self._call("exists", job_id=str(job_id), container_id=container_id), "exists", bool
        )

    def find_launch_candidates(self, job_id: UUID, nonce: UUID):
        r = self._call("candidates", job_id=str(job_id), nonce=str(nonce))
        ids = r.get("candidates")
        if not isinstance(ids, list) or any(
            not isinstance(i, str) or not _HEX64.fullmatch(i) for i in ids
        ):
            raise IsolationError("malformed broker response")
        return sorted(set(ids))

    def approve(self, job_id, container_id):
        self._field(
            self._call("approve", job_id=str(job_id), container_id=container_id), "approved", bool
        )

    def start(self, container_id: str, job_id: UUID):
        self._call("start", job_id=str(job_id), container_id=container_id)

    def stop(self, container_id: str, job_id: UUID, grace_seconds: int = 2):
        self._call("stop", job_id=str(job_id), container_id=container_id, grace=int(grace_seconds))

    def kill(self, container_id: str, job_id: UUID):
        self._call("kill", job_id=str(job_id), container_id=container_id)

    def remove(self, container_id: str, job_id: UUID):
        self._call("remove", job_id=str(job_id), container_id=container_id)
