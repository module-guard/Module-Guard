"""Explicitly test-only OCI isolation experiment; not an operation broker.

Docker socket access is host-privileged. Never expose this experiment to API
requests or use it as a production supervisor.
"""

import hashlib
import json
import os
import re
import socket
from pathlib import Path
from uuid import UUID, uuid4

from app.utils.subprocess import ProcessRunner


class IsolationError(Exception):
    pass


class RuntimeUnavailable(Exception):
    """The runtime could not be reached at all (e.g. broker down). Not evidence of anything:
    callers keep state as-is and retry, unlike an IsolationError which quarantines as UNKNOWN."""


class OCIProbeIsolation:
    def __init__(
        self, *, executable: Path, image: str, app_environment: str, test_owner: UUID | None = None
    ):
        if (
            app_environment != "test"
            or not executable.is_absolute()
            or image != "module-guard-api:latest"
        ):
            raise IsolationError("격리 실험은 승인된 테스트 환경에서만 사용할 수 있습니다.")
        self.executable = str(executable)
        self.image = image
        self.runner = ProcessRunner()
        self.owner = str(test_owner or uuid4())
        self.env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "")}
        if os.getenv("DOCKER_HOST"):
            self.env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]

    @staticmethod
    def _nonce_label(nonce):
        return ["--label", f"moduleguard.test-nonce={nonce}"] if nonce is not None else []

    def _run(self, args):
        try:
            result = self.runner.run(
                [self.executable, *args],
                cwd=Path("/tmp"),
                timeout=30,
                env=self.env,
                output_limit=100000,
            )
        except Exception:
            raise IsolationError("컨테이너 런타임 요청에 실패했습니다.") from None
        if result.returncode:
            raise IsolationError("컨테이너 런타임 요청에 실패했습니다.")
        return result.stdout.strip()

    def create_tree_probe(self, job_id: UUID, nonce: UUID | None = None):
        """Create a fixed no-network probe; never accepts arbitrary image or command."""
        script = (
            "import os,time; c=os.fork(); "
            "exec('if c == 0:\\n os.setsid()\\n g=os.fork()\\n "
            "if g == 0:\\n  time.sleep(120)\\n  os._exit(0)\\n time.sleep(120)\\n os._exit(0)'); "
            "time.sleep(120)"
        )
        container_id = self._run(
            [
                "create",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--pids-limit",
                "32",
                "--label",
                f"moduleguard.test-owner={self.owner}",
                "--label",
                f"moduleguard.test-job={job_id}",
                *self._nonce_label(nonce),
                "--entrypoint",
                "python",
                self.image,
                "-c",
                script,
            ]
        )
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise IsolationError("격리 실행 식별자가 올바르지 않습니다.")
        return container_id

    def create_sqlite_worker_probe(
        self,
        job_id: UUID,
        workspace: Path,
        *,
        observe_seconds=3,
        fake_delay_seconds=0,
        nonce: UUID | None = None,
    ):
        """Run only the repository's fake-HTTP worker in a networkless container."""
        if type(observe_seconds) is not int or not 0 <= observe_seconds <= 15:
            raise IsolationError("OCI 테스트 대기 시간이 올바르지 않습니다.")
        if type(fake_delay_seconds) is not int or not 0 <= fake_delay_seconds <= 20:
            raise IsolationError("OCI 테스트 응답 지연이 올바르지 않습니다.")
        workspace = workspace.resolve()
        backend = Path(__file__).resolve().parents[2]
        if not (workspace / "test.sqlite").is_file():
            raise IsolationError("테스트 데이터베이스가 없습니다.")
        container_id = self._run(
            [
                "create",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--pids-limit",
                "32",
                "--user",
                str(os.getuid()),
                "--mount",
                f"type=bind,src={workspace},dst=/work",
                "--mount",
                f"type=bind,src={backend},dst=/app,readonly",
                "--workdir",
                "/app",
                "--env",
                "APP_ENVIRONMENT=test",
                "--env",
                "AI_TEST_OCI_MODE=1",
                "--env",
                f"AI_TEST_OCI_OBSERVE_SECONDS={observe_seconds}",
                "--env",
                f"AI_TEST_FAKE_DELAY_SECONDS={fake_delay_seconds}",
                "--env",
                "DATABASE_URL=sqlite:////work/test.sqlite",
                "--env",
                "SNAPSHOT_ROOT=/work/snapshots",
                "--label",
                f"moduleguard.test-owner={self.owner}",
                "--label",
                f"moduleguard.test-job={job_id}",
                *self._nonce_label(nonce),
                "--entrypoint",
                "python",
                self.image,
                "-m",
                "app.services.ai_worker",
                "--test-fake",
                "--test-openai-http",
                "--job-id",
                str(job_id),
            ]
        )
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise IsolationError("격리 실행 식별자가 올바르지 않습니다.")
        return container_id

    def create_postgres_worker_probe(
        self,
        job_id: UUID,
        workspace: Path,
        network: str,
        db: str,
        *,
        observe_seconds=3,
        fake_delay_seconds=0,
        nonce: UUID | None = None,
    ):
        """Fixed fake worker attached only to the test's private internal network."""
        if type(observe_seconds) is not int or not 0 <= observe_seconds <= 15:
            raise IsolationError("OCI 테스트 대기 시간이 올바르지 않습니다.")
        if type(fake_delay_seconds) is not int or not 0 <= fake_delay_seconds <= 20:
            raise IsolationError("OCI 테스트 응답 지연이 올바르지 않습니다.")
        if not re.fullmatch(r"mg-ai48-[0-9a-f]{32}", network):
            raise IsolationError("테스트 네트워크가 올바르지 않습니다.")
        if db != network + "-db":
            raise IsolationError("테스트 데이터베이스가 올바르지 않습니다.")
        backend = Path(__file__).resolve().parents[2]
        container_id = self._run(
            [
                "create",
                "--network",
                network,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--pids-limit",
                "32",
                "--user",
                str(os.getuid()),
                "--mount",
                f"type=bind,src={workspace.resolve()},dst=/work",
                "--mount",
                f"type=bind,src={backend},dst=/app,readonly",
                "--workdir",
                "/app",
                "--env",
                "APP_ENVIRONMENT=test",
                "--env",
                "AI_TEST_OCI_MODE=1",
                "--env",
                f"AI_TEST_OCI_OBSERVE_SECONDS={observe_seconds}",
                "--env",
                f"AI_TEST_FAKE_DELAY_SECONDS={fake_delay_seconds}",
                "--env",
                f"DATABASE_URL=postgresql+psycopg://postgres@{db}/ai48",
                "--env",
                "SNAPSHOT_ROOT=/work/snapshots",
                "--label",
                f"moduleguard.test-owner={self.owner}",
                "--label",
                f"moduleguard.test-job={job_id}",
                *self._nonce_label(nonce),
                "--entrypoint",
                "python",
                self.image,
                "-m",
                "app.services.ai_worker",
                "--test-fake",
                "--test-openai-http",
                "--job-id",
                str(job_id),
            ]
        )
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise IsolationError("격리 실행 식별자가 올바르지 않습니다.")
        return container_id

    def wait(self, container_id: str, job_id: UUID):
        self.inspect(container_id, job_id)
        try:
            return int(self._run(["wait", container_id]))
        except ValueError:
            raise IsolationError("격리 실행 종료 상태를 확인할 수 없습니다.") from None

    def inspect(self, container_id: str, job_id: UUID):
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise IsolationError("격리 실행 식별자가 올바르지 않습니다.")
        try:
            info = json.loads(self._run(["inspect", container_id]))[0]
            labels = info["Config"]["Labels"] or {}
            if (
                info["Id"] != container_id
                or labels.get("moduleguard.test-owner") != self.owner
                or labels.get("moduleguard.test-job") != str(job_id)
            ):
                raise ValueError
            return {
                "running": info["State"]["Running"],
                "pid": info["State"]["Pid"],
                "image_id": info["Image"],
                "status": info["State"]["Status"],
                "exit_code": info["State"]["ExitCode"],
                "nonce": labels.get("moduleguard.test-nonce"),
            }
        except (ValueError, KeyError, IndexError, TypeError):
            raise IsolationError("격리 실행의 소유권을 확인할 수 없습니다.") from None

    def local_image_id(self):
        """The local content ID of this runner's image (not a registry manifest digest)."""
        image_id = self._run(["image", "inspect", "--format", "{{.Id}}", self.image])
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise IsolationError("이미지 식별 정보를 확인할 수 없습니다.")
        return image_id

    def find_launch_candidates(self, job_id: UUID, nonce: UUID):
        """Full IDs of containers carrying this owner, job AND launch nonce labels, nothing else."""
        out = self._run(
            ["ps", "--all", "--no-trunc", "--quiet",
             "--filter", f"label=moduleguard.test-owner={self.owner}",
             "--filter", f"label=moduleguard.test-job={job_id}",
             "--filter", f"label=moduleguard.test-nonce={nonce}"]
        )  # fmt: skip
        ids = out.split()
        if any(not re.fullmatch(r"[0-9a-f]{64}", item) for item in ids):
            raise IsolationError("컨테이너 식별 정보를 확인할 수 없습니다.")
        return sorted(set(ids))

    def runtime_identity(self):
        daemon_id = self._run(["info", "--format", "{{.ID}}"])
        if not daemon_id:
            raise IsolationError("런타임 식별 정보를 확인할 수 없습니다.")
        return hashlib.sha256((socket.gethostname() + "\0" + daemon_id).encode()).hexdigest()

    def exists(self, container_id: str, job_id: UUID | None = None):
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise IsolationError("격리 실행 식별자가 올바르지 않습니다.")
        ids = self._run(["ps", "--all", "--no-trunc", "--quiet", "--filter", f"id={container_id}"])
        return container_id in ids.splitlines()

    # Named lifecycle operations: the runtime protocol shared with the broker client. Callers
    # have already verified labels and image through `inspect`.
    def stop(self, container_id: str, job_id: UUID, grace_seconds: int = 2):
        self._run(["stop", "--time", str(int(grace_seconds)), container_id])

    def kill(self, container_id: str, job_id: UUID):
        self._run(["kill", "--signal", "KILL", container_id])

    def remove(self, container_id: str, job_id: UUID):
        self._run(["rm", container_id])

    def start(self, container_id: str, job_id: UUID):
        self.inspect(container_id, job_id)
        self._run(["start", container_id])

    def kill_and_remove(self, container_id: str, job_id: UUID):
        state = self.inspect(container_id, job_id)
        if state["running"]:
            self._run(["kill", "--signal", "KILL", container_id])
        if self.inspect(container_id, job_id)["running"]:
            raise IsolationError("격리 실행 종료를 확인할 수 없습니다.")
        self._run(["rm", container_id])
