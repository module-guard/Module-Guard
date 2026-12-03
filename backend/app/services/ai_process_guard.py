"""Best-effort Python audit guard for the isolated fake-HTTP worker.

This is not an OS sandbox. Native code, early initialization and implementations
that do not emit audit events are outside its guarantees.
"""

import sys

_BLOCKED = frozenset(
    {
        "subprocess.Popen",
        "os.fork",
        "os.forkpty",
        "os.system",
        "os.posix_spawn",
        "os.exec",
        "os.spawn",
    }
)


def install_test_guard():
    def deny_process(event, _args):
        if event in _BLOCKED:
            raise PermissionError("이 AI 테스트 Worker는 자식 프로세스를 생성할 수 없습니다.")

    sys.addaudithook(deny_process)
