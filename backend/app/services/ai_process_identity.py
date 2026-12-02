"""Linux process identity helpers. Never signal a PID without an acquired pidfd."""

import hashlib
import os
import select
import signal
import socket
import sys
from dataclasses import dataclass
from pathlib import Path


class IdentityError(Exception):
    pass


@dataclass(frozen=True)
class ProcessIdentity:
    host: str
    boot: str
    pid: int
    start: int


def host_boot():
    if (
        sys.platform != "linux"
        or not hasattr(os, "pidfd_open")
        or not hasattr(signal, "pidfd_send_signal")
    ):
        raise IdentityError("안전한 프로세스 식별을 지원하지 않는 환경입니다.")
    try:
        machine = Path("/etc/machine-id").read_text().strip()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if not machine or not boot:
            raise ValueError
        namespace = os.readlink("/proc/self/ns/pid")
        host = hashlib.sha256(
            (machine + "\0" + socket.gethostname() + "\0" + namespace).encode()
        ).hexdigest()
        return host, boot
    except (OSError, ValueError):
        raise IdentityError("호스트 식별 정보를 확인할 수 없습니다.") from None


def process_start(pid):
    try:
        # comm may contain whitespace or parentheses: split only after its final ')'.
        stat = Path(f"/proc/{pid}/stat").read_text()
        rest = stat[stat.rindex(")") + 2 :].split()
        return int(rest[19])  # field 22, start time in clock ticks since boot
    except (OSError, ValueError, IndexError):
        raise IdentityError("프로세스 시작 정보를 확인할 수 없습니다.") from None


def current_identity():
    host, boot = host_boot()
    pid = os.getpid()
    return ProcessIdentity(host, boot, pid, process_start(pid))


def open_verified(identity):
    """Return a pidfd pinned to the recorded process, or fail closed.

    Caller owns the returned descriptor. Verification after opening rules out PID
    recycling between reading /proc and acquiring the handle.
    """
    host, boot = host_boot()
    if identity.host != host or identity.boot != boot or identity.pid <= 0:
        raise IdentityError("다른 호스트 또는 부팅 세션입니다.")
    try:
        fd = os.pidfd_open(identity.pid)
    except OSError:
        raise IdentityError("프로세스 핸들을 열 수 없습니다.") from None
    try:
        if process_start(identity.pid) != identity.start:
            raise IdentityError("프로세스 식별 정보가 일치하지 않습니다.")
        if select.select([fd], [], [], 0)[0]:
            raise IdentityError("프로세스가 이미 종료됐습니다.")
        return fd
    except BaseException:
        os.close(fd)
        raise
