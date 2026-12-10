"""Dedicated OCI runtime broker for the AI Worker. The ONLY component that talks to Docker.

Run it as its own process, never inside the API server or the Supervisor:

    python -m app.services.ai_oci_broker --config /etc/module-guard/oci-broker.json

Trust model (read before relying on it):
  * Transport: an AF_UNIX socket with mode 0600. Every request is also HMAC-signed with a
    per-Supervisor key (timestamp window + replay cache) so the file permission is not the only gate.
  * Authorization is re-derived from the DATABASE on every call: the authenticated Supervisor must
    own the job row, the job must be in the phase the operation needs, and the container must carry
    the broker's own labels for that Supervisor and job. Requests name only IDs; the broker builds the
    container itself from a server-fixed policy. Unknown request fields are rejected, so an `image`,
    `privileged`, `mounts` or `docker_args` key is an error, never silently ignored.
  * The broker still holds the Docker socket and is therefore host-root-equivalent. Splitting it from
    the Supervisor is a code and privilege boundary only unless it also runs as a different OS user
    (or against a dedicated/rootless daemon), which this repository does not configure or verify.
  * The replay cache lives in memory and is empty after a restart; every state-changing operation is
    additionally guarded by DB preconditions, so a replayed request is harmless.
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import socketserver
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.ai.storage import runs
from app.core.database import create_session_factory
from app.models.ai_worker_job import AIWorkerJob
from app.models.module_version import ModuleVersion
from app.models.scan import Scan
from app.services.ai_worker_lease import AILeaseStore, LeaseError, _now
from app.utils.subprocess import ProcessRunner

LABEL_MANAGED = "moduleguard.broker"
LABEL_OWNER = "moduleguard.test-owner"
LABEL_JOB = "moduleguard.test-job"
LABEL_NONCE = "moduleguard.test-nonce"
MAX_BODY = 4096
CLOCK_SKEW = 30
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_FORBIDDEN_ROOTS = (
    "/var/run", "/private/var/run", "/run", "/etc", "/private/etc", "/proc", "/sys", "/dev",
    "/root", "/private/var/root", "/var/lib/docker",
)  # fmt: skip

# operation -> required request fields; anything else is a 400
SCHEMA = {
    "runtime": (),
    "create": ("job_id", "nonce"),
    "candidates": ("job_id", "nonce"),
    "inspect": ("job_id", "container_id"),
    "exists": ("job_id", "container_id"),
    "approve": ("job_id", "container_id"),
    "start": ("job_id", "container_id"),
    "stop": ("job_id", "container_id", "grace"),
    "kill": ("job_id", "container_id"),
    "remove": ("job_id", "container_id"),
}


class BrokerError(Exception):
    def __init__(self, status, message="denied"):
        super().__init__(message)
        self.status, self.message = status, message


def _safe_dir(directory: Path) -> str:
    """Realpath of an existing, non-sensitive directory; anything else is a config error."""
    real = os.path.realpath(directory)
    if (
        not directory.is_absolute()
        or not os.path.isdir(real)
        or real == "/"
        or "docker.sock" in real
        or any(
            path == root or path.startswith(root + "/")
            for root in _FORBIDDEN_ROOTS
            for path in (str(directory), real)  # as configured AND after symlinks
        )
        or stat.S_ISSOCK(os.stat(real).st_mode)
    ):
        raise BrokerError(500, "config")
    return real


def _json_equal(text: str, document: dict) -> bool:
    try:
        return json.loads(text) == document
    except ValueError:
        return False


def _parse_keys(raw_supervisors) -> dict:
    """supervisor -> {key_id: key bytes}. A bare hex string is the legacy single-key form;
    {"keys": [{"id": ..., "key": ...}, ...]} supports rotation (new key added, old removed)."""
    if not isinstance(raw_supervisors, dict) or not raw_supervisors:
        raise BrokerError(500, "config")
    result = {}
    for supervisor, spec in raw_supervisors.items():
        entries = (
            [{"id": "default", "key": spec}] if isinstance(spec, str) else (spec or {}).get("keys")
        )
        if not _UUID.fullmatch(supervisor) or not isinstance(entries, list) or not entries:
            raise BrokerError(500, "config")
        keys = {}
        for entry in entries:
            key_id, key = entry.get("id"), entry.get("key")
            if (
                not isinstance(key_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", key_id)
                or key_id in keys
                or not isinstance(key, str)
                or not re.fullmatch(r"[0-9a-f]{64,128}", key)
            ):
                raise BrokerError(500, "config")
            keys[key_id] = bytes.fromhex(key)
        result[supervisor] = keys
    return result


class BrokerConfig:
    """Server-fixed policy. Nothing in here is ever taken from a request."""

    def __init__(self, raw: dict):
        try:
            self.socket = Path(raw["socket"])
            self.docker = Path(raw["docker"])
            self.image_id = raw["image_id"]  # Docker LOCAL content ID, never a manifest digest
            self.image_digest = raw.get("image_digest")  # registry manifest digest, optional
            self.require_digest = bool(raw.get("require_digest", False))
            self.require_image_signature = bool(raw.get("require_image_signature", False))
            self.database_url = raw["database_url"]
            self.worker_database_url = raw["worker_database_url"]
            self.network = raw["network"]
            self.snapshot_root = Path(raw["snapshot_root"])
            self.code_dir = Path(raw["code_dir"]) if raw.get("code_dir") else None
            self.allow_code_mount = bool(raw.get("allow_code_mount", False))
            self.seccomp_profile = Path(raw["seccomp_profile"])
            self.apparmor_profile = raw.get("apparmor_profile")
            self.egress_gateway_url = raw.get("egress_gateway_url")
            self.entry = raw.get("entry", "worker")
            self.provider = raw.get("provider", "test-fake")
            self.azure_endpoint = raw.get("azure_endpoint")
            self.azure_billing_profile = raw.get("azure_billing_profile")
            self.allow_probe = bool(raw.get("allow_probe", False))
            self.probe_action = raw.get("probe_action", "inspect")
            self.socket_group = raw.get("socket_group")
            self.socket_mode = int(str(raw.get("socket_mode", "0600")), 8)
            self.user = str(raw["user"])
            self.memory = raw.get("memory", "512m")
            self.cpus = float(raw.get("cpus", 1))
            self.pids = int(raw.get("pids", 64))
            self.job_timeout = int(raw.get("job_timeout_seconds", 900))
            self.observe_seconds = int(raw.get("observe_seconds", 3))
            self.fake_delay_seconds = int(raw.get("fake_delay_seconds", 0))
            self.keys = _parse_keys(raw["supervisors"])
        except (KeyError, TypeError, ValueError, AttributeError):
            raise BrokerError(500, "config") from None
        digest = r"sha256:[0-9a-f]{64}"
        if not (
            self.socket.is_absolute()
            and self.docker.is_absolute()
            and re.fullmatch(digest, self.image_id)
            and (self.image_digest is None or re.fullmatch(digest, self.image_digest))
            # Production gates: an unpinned digest, or a signature policy that nothing enforces,
            # is a refusal to start. Signature verification is NOT implemented in this layer.
            and (self.image_digest is not None or not self.require_digest)
            and not self.require_image_signature
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", self.network)
            and self.network not in ("host", "bridge", "none", "default")
            and re.fullmatch(r"[0-9]{1,10}", self.user)
            and self.user != "0"  # the Worker never runs as root
            and re.fullmatch(r"[0-9]{2,5}m", self.memory)
            and 0.1 <= self.cpus <= 4
            and 8 <= self.pids <= 256
            and 1 <= self.job_timeout <= 86400
            and 0 <= self.observe_seconds <= 15
            and 0 <= self.fake_delay_seconds <= 20
            and self.provider in ("test-fake", "azure")
            and (
                self.provider != "azure"
                or (
                    self.entry == "worker"
                    and self.egress_gateway_url is not None
                    and not self.allow_code_mount
                    and self.azure_billing_profile == "koreacentral-global-standard-2026-03-01"
                )
            )
            and self.entry in ("worker", "probe")
            and (self.entry == "worker" or self.allow_probe)  # the probe is a test-only entry
            and self.probe_action in ("inspect", "oom", "forkbomb", "egress")
            and (self.code_dir is None or self.allow_code_mount)  # no host code mount by default
            and (
                self.apparmor_profile is None
                or re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.apparmor_profile)
            )
            and (
                self.socket_group is None
                or re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", self.socket_group)
            )
            and self.socket_mode in (0o600, 0o660)
            and (self.socket_mode == 0o600 or self.socket_group)  # group access needs a named group
            and (
                self.egress_gateway_url is None
                or re.fullmatch(
                    r"http://[a-z0-9][a-z0-9.-]{0,62}:[0-9]{2,5}", self.egress_gateway_url
                )
            )
        ):
            raise BrokerError(500, "config")
        if self.provider == "azure":
            from app.ai.provider import ProviderError, azure_base_url

            try:
                azure_base_url(self.azure_endpoint or "")
            except (ProviderError, ValueError):
                raise BrokerError(500, "config") from None
        self.snapshot_root_real = _safe_dir(self.snapshot_root)
        self.code_dir_real = _safe_dir(self.code_dir) if self.code_dir else None
        try:
            self.seccomp_doc = json.loads(self.seccomp_profile.read_text())
        except (OSError, ValueError):
            raise BrokerError(500, "config") from None
        if not isinstance(self.seccomp_doc, dict) or "defaultAction" not in self.seccomp_doc:
            raise BrokerError(500, "config")

    @classmethod
    def load(cls, path: Path):
        info = os.stat(path)
        if info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise BrokerError(500, "config file must be owner-only (0600)")  # it holds the keys
        return cls(json.loads(path.read_text()))


class Docker:
    """The broker's own Docker access: ProcessRunner only, no shell, no stderr in any response."""

    def __init__(self, executable: Path):
        self.executable, self.runner = str(executable), ProcessRunner()
        self.env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "")}
        if os.getenv("DOCKER_HOST"):
            self.env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]

    def run(self, args):
        try:
            result = self.runner.run(
                [self.executable, *args], cwd=Path("/tmp"), timeout=30, env=self.env,
                output_limit=200000,
            )  # fmt: skip
        except Exception:
            raise BrokerError(502, "runtime") from None
        if result.returncode:
            raise BrokerError(502, "runtime")
        return result.stdout.strip()

    def inspect(self, container_id):
        try:
            return json.loads(self.run(["inspect", container_id]))[0]
        except BrokerError:
            # Distinguish "no such container" (daemon answers, nothing listed) from a daemon fault.
            listed = self.run(
                ["ps", "--all", "--no-trunc", "--quiet", "--filter", f"id={container_id}"]
            )
            if container_id not in listed.split():
                raise BrokerError(404, "gone") from None
            raise
        except (ValueError, IndexError, TypeError):
            raise BrokerError(502, "runtime") from None


class Broker:
    def __init__(self, config: BrokerConfig):
        self.config = config
        self.docker = Docker(config.docker)
        self.factory = create_session_factory(config.database_url)
        self.leases = AILeaseStore(self.factory)
        self._seen: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()
        self.runtime_id = None
        self._image_env_keys = set()

    # ------------------------------------------------------------------ startup self-checks
    def preflight(self):
        c = self.config
        image = json.loads(self.docker.run(["image", "inspect", c.image_id]))[0]
        if image["Id"] != c.image_id:
            raise BrokerError(500, "approved image content ID mismatch")
        if c.image_digest and not any(
            d.endswith("@" + c.image_digest) for d in image.get("RepoDigests") or []
        ):
            raise BrokerError(500, "approved image manifest digest not present locally")
        # Two different identifiers, never conflated: `image["Id"]` is the daemon-local content ID,
        # `RepoDigests` carries registry manifest digests. require_digest makes the latter mandatory.
        self.digest_verified = bool(c.image_digest)
        self._image_env_keys = {e.split("=", 1)[0] for e in image["Config"].get("Env") or []}
        network = json.loads(self.docker.run(["network", "inspect", c.network]))[0]
        if not network.get("Internal"):
            raise BrokerError(500, "worker network must be internal")
        daemon = self.docker.run(["info", "--format", "{{.ID}}"])
        import socket

        self.runtime_id = hashlib.sha256(
            (socket.gethostname() + "\0" + daemon).encode()
        ).hexdigest()

    # ------------------------------------------------------------------ authentication
    def authenticate(self, method, path, headers, body: bytes) -> str:
        supervisor = headers.get("X-MG-Supervisor", "")
        keys = self.config.keys.get(supervisor)  # {key_id: bytes}; replaced atomically on reload
        timestamp, request_nonce = headers.get("X-MG-Timestamp", ""), headers.get("X-MG-Nonce", "")
        signature, key_id = headers.get("X-MG-Signature", ""), headers.get("X-MG-Key-Id")
        if (
            keys is None
            or not timestamp.isdigit()
            or not re.fullmatch(r"[0-9a-f]{32}", request_nonce)
            or (key_id is not None and key_id not in keys)
        ):
            raise BrokerError(401)
        if abs(time.time() - int(timestamp)) > CLOCK_SKEW:
            raise BrokerError(401)
        message = (
            f"{method}\n{path}\n{timestamp}\n{request_nonce}\n{hashlib.sha256(body).hexdigest()}"
        ).encode()
        candidates = [keys[key_id]] if key_id else list(keys.values())
        # Evaluate every candidate (no early exit) so timing does not reveal which key matched.
        matches = [
            hmac.compare_digest(hmac.new(k, message, hashlib.sha256).hexdigest(), signature)
            for k in candidates
        ]
        if not any(matches):
            raise BrokerError(401)
        with self._lock:
            now = time.time()
            self._seen = {k: v for k, v in self._seen.items() if v > now}
            if (supervisor, request_nonce) in self._seen:
                raise BrokerError(401)
            self._seen[(supervisor, request_nonce)] = now + 2 * CLOCK_SKEW
        return supervisor

    def reload_keys(self, config_path: Path) -> bool:
        """SIGHUP: swap ONLY the key table from a freshly validated config; keep old on any error.

        Rotation = add the new key, move the Supervisor to it, then remove the old key and
        reload; a removed key is rejected immediately.
        """
        try:
            fresh = BrokerConfig.load(config_path)
        except Exception:
            return False
        self.config.keys = fresh.keys
        return True

    # ------------------------------------------------------------------ authorization (DB-derived)
    def _row(self, supervisor, job_id):
        with self.factory() as session:
            row = session.scalar(select(AIWorkerJob).where(AIWorkerJob.id == job_id))
            if row is None or row.oci_test_owner != supervisor:
                raise BrokerError(403)  # unknown job and other Supervisor's job look the same
            run = session.execute(
                select(runs.c.provider, runs.c.scan_id).where(
                    runs.c.id == row.run_id, runs.c.owner_id == row.owner_id
                )
            ).first()
            if run is None or run.provider != self.config.provider:
                raise BrokerError(403)
            snapshot_sha = None
            try:
                scan = session.get(Scan, UUID(run.scan_id))
                version = session.get(ModuleVersion, scan.module_version_id) if scan else None
                snapshot_sha = version.snapshot_sha256 if version else None
            except (ValueError, TypeError):
                pass
            return {
                k: getattr(row, k)
                for k in (
                    "id",
                    "owner_id",
                    "status",
                    "oci_phase",
                    "oci_nonce",
                    "oci_image_id",
                    "oci_runtime_id",
                    "oci_image_digest",
                    "oci_container_id",
                    "oci_start_hash",
                    "cancel_requested",
                )  # fmt: skip
            } | {
                "snapshot_sha": snapshot_sha,
                "intent_open": row.oci_deadline is not None
                and row.oci_deadline > session.scalar(select(_now(session))),
            }

    def _authorize_container(self, supervisor, row, container_id, *, pre_registration=False):
        if not _HEX64.fullmatch(container_id):
            raise BrokerError(400)
        registered = row["oci_container_id"] == container_id
        if not registered and not (pre_registration and row["oci_phase"] == "INTENT"):
            raise BrokerError(403)

    def _managed(self, supervisor, job_id, info):
        labels = (info.get("Config") or {}).get("Labels") or {}
        if (
            labels.get(LABEL_MANAGED) != "1"
            or labels.get(LABEL_OWNER) != supervisor
            or labels.get(LABEL_JOB) != job_id
            or info.get("Image") != self.config.image_id
        ):
            raise BrokerError(403)
        return labels

    # ------------------------------------------------------------------ fixed container policy
    def _snapshot_file(self, row) -> Path | None:
        """The ONE verified snapshot file this job may read; derived from the DB, never a request."""
        sha = row.get("snapshot_sha")
        if sha is None:
            return None
        if not _HEX64.fullmatch(sha):
            raise BrokerError(409, "snapshot")
        path = Path(self.config.snapshot_root_real) / f"{sha}.tar.gz"
        real = os.path.realpath(path)
        if (
            path.is_symlink()
            or not path.is_file()
            or os.path.dirname(real) != self.config.snapshot_root_real
        ):
            raise BrokerError(409, "snapshot")
        return Path(real)

    def _expected_env(self, supervisor, job_id, nonce, secret):
        c = self.config
        env = {
            "APP_ENVIRONMENT": "test",
            "AI_TEST_OCI_MODE": "1",
            "AI_TEST_OCI_OBSERVE_SECONDS": str(c.observe_seconds),
            "AI_TEST_FAKE_DELAY_SECONDS": str(c.fake_delay_seconds),
            "DATABASE_URL": c.worker_database_url,
            "SNAPSHOT_ROOT": "/work/snapshots",
            "AI_TEST_OCI_NONCE": nonce,
            "AI_TEST_OCI_START_SECRET": secret,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if c.provider == "azure":
            env = {
                "APP_ENVIRONMENT": "production",
                "DATABASE_URL": c.worker_database_url,
                "SNAPSHOT_ROOT": "/work/snapshots",
                "AI_OCI_NONCE": nonce,
                "AI_OCI_START_SECRET": secret,
                "PYTHONDONTWRITEBYTECODE": "1",
                "AI_AZURE_GATEWAY_URL": c.egress_gateway_url,
                "AZURE_AI_FOUNDRY_ENDPOINT": c.azure_endpoint,
                "AZURE_AI_BILLING_PROFILE": c.azure_billing_profile,
            }
            return env
        if c.egress_gateway_url:
            env["AI_OPENAI_GATEWAY_URL"] = c.egress_gateway_url  # no API key ever enters a Worker
        return env

    def _command(self, job_id):
        if self.config.provider == "azure":
            return [
                "-m",
                "app.services.ai_worker",
                "--azure-oci",
                "--job-id",
                job_id,
                "--worker-id",
                job_id,
            ]
        if self.config.entry == "probe":
            return ["-m", "app.services.ai_oci_probe", "--action", self.config.probe_action]
        return [
            "-m",
            "app.services.ai_worker",
            "--test-fake",
            "--test-openai-http",
            "--job-id",
            job_id,
        ]

    def _create_args(self, supervisor, job_id, nonce, secret, snapshot: Path | None):
        c = self.config
        args = [
            "create", "--network", c.network, "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
            "--security-opt", f"seccomp={c.seccomp_profile}",
            "--pids-limit", str(c.pids),
            "--memory", c.memory, "--memory-swap", c.memory, "--cpus", str(c.cpus),
            "--user", c.user, "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
            "--workdir", "/app",
            "--label", f"{LABEL_MANAGED}=1", "--label", f"{LABEL_OWNER}={supervisor}",
            "--label", f"{LABEL_JOB}={job_id}", "--label", f"{LABEL_NONCE}={nonce}",
        ]  # fmt: skip
        if c.apparmor_profile:
            args += ["--security-opt", f"apparmor={c.apparmor_profile}"]
        if c.code_dir_real:  # explicit test-only deviation (allow_code_mount)
            args += ["--mount", f"type=bind,src={c.code_dir_real},dst=/app,readonly"]
        if snapshot is not None:
            args += [
                "--mount",
                f"type=bind,src={snapshot},dst=/work/snapshots/{snapshot.name},readonly",
            ]
        for key, value in self._expected_env(supervisor, job_id, nonce, secret).items():
            args += ["--env", f"{key}={value}"]
        return args + ["--entrypoint", "python", c.image_id, *self._command(job_id)]

    def _policy_violations(self, info, supervisor, job_id, nonce, snapshot):
        """Read the created container back; every deviation from the fixed policy is a violation."""
        c, host = self.config, info.get("HostConfig") or {}
        conf = info.get("Config") or {}
        mounts = {
            (
                m.get("Type"),
                os.path.realpath(m.get("Source", "")),
                m.get("Target"),
                m.get("ReadOnly"),
            )
            for m in host.get("Mounts") or []
        }
        wanted = set()
        if c.code_dir_real:
            wanted.add(("bind", c.code_dir_real, "/app", True))
        if snapshot is not None:
            wanted.add(("bind", str(snapshot), f"/work/snapshots/{snapshot.name}", True))
        env = dict(e.split("=", 1) for e in conf.get("Env") or [])
        fixed = self._expected_env(
            supervisor,
            job_id,
            nonce,
            env.get(
                "AI_OCI_START_SECRET" if c.provider == "azure" else "AI_TEST_OCI_START_SECRET", ""
            ),
        )
        options = host.get("SecurityOpt") or []
        seccomp = [o[len("seccomp=") :] for o in options if o.startswith("seccomp=")]
        apparmor = [o for o in options if o.startswith("apparmor=")]
        checks = {
            "image": info.get("Image") == c.image_id,
            "user": conf.get("User") == c.user,
            "privileged": host.get("Privileged") is False,
            "readonly_root": host.get("ReadonlyRootfs") is True,
            "cap_drop": host.get("CapDrop") == ["ALL"] and not host.get("CapAdd"),
            "no_new_privs": "no-new-privileges:true" in options,
            # The daemon default may be unconfined (Docker Desktop is): require OUR profile back.
            "seccomp": len(seccomp) == 1 and _json_equal(seccomp[0], c.seccomp_doc),
            "no_unconfined": not any("unconfined" in o for o in options),
            "apparmor": apparmor == ([f"apparmor={c.apparmor_profile}"] if c.apparmor_profile else []),
            "pid_ns": host.get("PidMode") in ("", None),
            "ipc_ns": host.get("IpcMode") in ("", "private", None),
            "uts_ns": host.get("UTSMode") in ("", None),
            "userns": host.get("UsernsMode") in ("", None),
            "network": host.get("NetworkMode") == c.network,
            "devices": not host.get("Devices"),
            "binds": not host.get("Binds"),
            "ports": not host.get("PortBindings") and not host.get("PublishAllPorts"),
            "memory": host.get("Memory") == int(c.memory[:-1]) * 1024 * 1024,
            "cpus": host.get("NanoCpus") == int(c.cpus * 1e9),
            "pids": host.get("PidsLimit") == c.pids,
            "mounts": mounts == wanted,
            "tmpfs": set((host.get("Tmpfs") or {}).keys()) == {"/tmp"},
            "env": all(env.get(k) == v for k, v in fixed.items())
            and not (set(env) - set(fixed) - self._image_env_keys),
            "entrypoint": conf.get("Entrypoint") == ["python"]
            and conf.get("Cmd") == self._command(job_id),
            "hostname": conf.get("Hostname") == info.get("Id", "")[:12],  # runtime-assigned, unset
        }  # fmt: skip
        return [name for name, ok in checks.items() if not ok]

    @staticmethod
    def _summary(info):
        state = info.get("State") or {}
        labels = (info.get("Config") or {}).get("Labels") or {}
        return {
            "container_id": info.get("Id"),
            "running": state.get("Running"),
            "pid": state.get("Pid"),
            "image_id": info.get("Image"),
            "status": state.get("Status"),
            "exit_code": state.get("ExitCode"),
            "nonce": labels.get(LABEL_NONCE),
        }

    # ------------------------------------------------------------------ operations
    def dispatch(self, supervisor, op, request):
        row = None if op == "runtime" else self._row(supervisor, request["job_id"])
        return getattr(self, "op_" + op)(supervisor, request, row)

    def op_runtime(self, supervisor, request, row):
        return {
            "runtime_id": self.runtime_id,
            "provider": self.config.provider,
            "image_id": self.config.image_id,
            "image_digest": self.config.image_digest,  # manifest digest (or None): NOT the content ID
            "image_digest_verified": self.digest_verified,
        }

    def op_create(self, supervisor, request, row):
        job_id, nonce = request["job_id"], request["nonce"]
        if (
            row["status"] != "QUEUED"
            or row["oci_phase"] != "INTENT"
            or row["oci_nonce"] != nonce
            or row["oci_container_id"] is not None
            or row["cancel_requested"]
            or not row["intent_open"]
            or row["oci_image_id"] != self.config.image_id
            or row["oci_image_digest"] != self.config.image_digest
            or row["oci_runtime_id"] != self.runtime_id
        ):
            raise BrokerError(403)
        snapshot = self._snapshot_file(row)
        if self._candidates(supervisor, job_id, nonce):
            raise BrokerError(409, "already created")
        secret = secrets.token_hex(32)
        container_id = self.docker.run(
            self._create_args(supervisor, job_id, nonce, secret, snapshot)
        )
        if not _HEX64.fullmatch(container_id):
            raise BrokerError(502, "runtime")
        info = self.docker.inspect(container_id)
        if (
            self._policy_violations(info, supervisor, job_id, nonce, snapshot)
            or info.get("Id") != container_id
        ):
            try:  # configuration drift: refuse and undo
                self.docker.run(["rm", "-f", container_id])
            except BrokerError:
                pass
            raise BrokerError(403, "policy")
        return {
            "container_id": container_id,
            "image_id": info["Image"],
            "runtime_id": self.runtime_id,
            # Only the hash leaves the broker; the secret exists in the container's environment.
            "start_hash": hashlib.sha256(secret.encode()).hexdigest(),
        }

    def _candidates(self, supervisor, job_id, nonce):
        out = self.docker.run(
            ["ps", "--all", "--no-trunc", "--quiet",
             "--filter", f"label={LABEL_MANAGED}=1", "--filter", f"label={LABEL_OWNER}={supervisor}",
             "--filter", f"label={LABEL_JOB}={job_id}", "--filter", f"label={LABEL_NONCE}={nonce}"]
        )  # fmt: skip
        ids = out.split()
        if any(not _HEX64.fullmatch(i) for i in ids):
            raise BrokerError(502, "runtime")
        return sorted(set(ids))

    def op_candidates(self, supervisor, request, row):
        if row["oci_nonce"] != request["nonce"] or row["oci_phase"] not in (
            "INTENT", "REGISTERED", "APPROVED"
        ):  # fmt: skip
            raise BrokerError(403)
        return {"candidates": self._candidates(supervisor, request["job_id"], request["nonce"])}

    def _checked(self, supervisor, row, request, *, pre_registration=False):
        cid = request["container_id"]
        self._authorize_container(supervisor, row, cid, pre_registration=pre_registration)
        info = self.docker.inspect(cid)
        self._managed(supervisor, request["job_id"], info)
        if info.get("Id") != cid:
            raise BrokerError(403)
        return info

    def op_inspect(self, supervisor, request, row):
        info = self._checked(supervisor, row, request, pre_registration=True)
        return self._summary(info)

    def op_exists(self, supervisor, request, row):
        cid = request["container_id"]
        self._authorize_container(supervisor, row, cid, pre_registration=True)
        out = self.docker.run(
            ["ps", "--all", "--no-trunc", "--quiet", "--filter", f"id={cid}",
             "--filter", f"label={LABEL_MANAGED}=1", "--filter", f"label={LABEL_OWNER}={supervisor}"]
        )  # fmt: skip
        return {"exists": cid in out.split()}

    def op_approve(self, supervisor, request, row):
        """The broker, not the Supervisor, verifies the live container and writes APPROVED."""
        info = self._checked(supervisor, row, request)
        job_id, cid, nonce = request["job_id"], request["container_id"], row["oci_nonce"]
        env = dict(e.split("=", 1) for e in (info.get("Config") or {}).get("Env") or [])
        secret_hash = hashlib.sha256(
            env.get(
                "AI_OCI_START_SECRET"
                if self.config.provider == "azure"
                else "AI_TEST_OCI_START_SECRET",
                "",
            ).encode()
        ).hexdigest()
        state = info.get("State") or {}
        if (
            row["oci_phase"] != "REGISTERED"
            or row["status"] != "QUEUED"
            or row["oci_image_id"] != self.config.image_id
            or row["oci_runtime_id"] != self.runtime_id
            or row["oci_start_hash"] != secret_hash
            or env.get("AI_OCI_NONCE" if self.config.provider == "azure" else "AI_TEST_OCI_NONCE")
            != nonce
            or state.get("Status") != "created"  # never started before approval
            or self._policy_violations(info, supervisor, job_id, nonce, self._snapshot_file(row))
        ):
            raise BrokerError(403)
        try:
            self.leases.approve_attested(
                row["owner_id"], job_id, container_id=cid, supervisor_id=supervisor, nonce=nonce,
                image_id=self.config.image_id, start_hash=secret_hash,
                timeout_seconds=self.config.job_timeout,
            )  # fmt: skip
        except LeaseError:
            raise BrokerError(409, "not approvable") from None
        return {"approved": True}

    def op_start(self, supervisor, request, row):
        info = self._checked(supervisor, row, request)
        if (
            row["oci_phase"] != "APPROVED"
            or row["status"] != "QUEUED"
            or row["cancel_requested"]
            or (info.get("State") or {}).get("Status") != "created"
        ):
            raise BrokerError(403)
        self.docker.run(["start", request["container_id"]])
        return {"started": True}

    def op_stop(self, supervisor, request, row):
        self._checked(supervisor, row, request)
        grace = request["grace"]
        if type(grace) is not int or not 0 <= grace <= 30:
            raise BrokerError(400)
        self.docker.run(["stop", "--time", str(grace), request["container_id"]])
        return {"stopped": True}

    def op_kill(self, supervisor, request, row):
        self._checked(supervisor, row, request)
        self.docker.run(["kill", "--signal", "KILL", request["container_id"]])
        return {"killed": True}

    def op_remove(self, supervisor, request, row):
        info = self._checked(supervisor, row, request)
        if (info.get("State") or {}).get("Running"):
            raise BrokerError(409, "running")  # never force-remove: stop must be confirmed first
        self.docker.run(["rm", request["container_id"]])
        return {"removed": True}

    # ------------------------------------------------------------------ request validation
    @staticmethod
    def validate(op, request):
        if op not in SCHEMA or not isinstance(request, dict) or set(request) != set(SCHEMA[op]):
            raise BrokerError(400)
        for key in ("job_id", "nonce"):
            if key in request and not (
                isinstance(request[key], str) and _UUID.fullmatch(request[key])
            ):
                raise BrokerError(400)
        if "container_id" in request and not (
            isinstance(request["container_id"], str) and _HEX64.fullmatch(request["container_id"])
        ):
            raise BrokerError(400)


def make_handler(broker: Broker):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):  # no request or error text is ever logged
            pass

        def _send(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "-1"))
                if not 0 <= length <= MAX_BODY:
                    raise BrokerError(400)
                body = self.rfile.read(length)
                supervisor = broker.authenticate("POST", self.path, self.headers, body)
                match = re.fullmatch(r"/v1/([a-z]+)", self.path)
                if not match:
                    raise BrokerError(404)
                op = match.group(1)
                if op not in SCHEMA:
                    raise BrokerError(404)
                try:
                    request = json.loads(body or b"{}")
                except ValueError:
                    raise BrokerError(400) from None
                broker.validate(op, request)
                self._send(200, broker.dispatch(supervisor, op, request))
            except BrokerError as error:
                self._send(error.status, {"error": error.message})
            except Exception:  # never leak internals
                self._send(500, {"error": "internal"})

        do_GET = do_PUT = do_DELETE = do_PATCH = lambda self: self._send(405, {"error": "method"})

    return Handler


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def bind_socket(path: Path, handler, *, group: str | None = None, mode: int = 0o600):
    """Create the AF_UNIX server. It is born 0600; group access is only ever widened afterwards,
    to exactly one named group and mode 0660 (the Supervisors' group), never world-accessible."""
    if path.exists():
        path.unlink()
    previous = os.umask(0o177)
    try:
        server = Server(str(path), handler)
    finally:
        os.umask(previous)
    if group:
        import grp

        # A setgid socket directory already gives the socket this group, so the broker user does
        # not have to be a member of the Supervisors' group (and cannot be tricked into joining).
        if os.stat(path).st_gid != grp.getgrnam(group).gr_gid:
            shutil.chown(path, group=group)
    os.chmod(path, mode)
    return server


def serve(config: BrokerConfig, ready: threading.Event | None = None, config_path=None):
    broker = Broker(config)
    broker.preflight()
    server = bind_socket(
        config.socket, make_handler(broker), group=config.socket_group, mode=config.socket_mode
    )
    if ready is not None:
        ready.set()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    if config_path is not None:  # key rotation without a restart
        signal.signal(
            signal.SIGHUP,
            lambda *_: threading.Thread(target=broker.reload_keys, args=(config_path,)).start(),
        )
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        if config.socket.exists():
            config.socket.unlink()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    serve(BrokerConfig.load(args.config), config_path=args.config)


if __name__ == "__main__":
    main()
