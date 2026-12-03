"""Exercise Python audit events in a disposable process; no commands are run."""

import os
import subprocess
import sys

from app.services.ai_process_guard import install_test_guard

install_test_guard()
for operation in (
    lambda: subprocess.Popen([sys.executable, "-c", "pass"]),
    lambda: os.system("exit 0"),
    os.fork,
):
    try:
        operation()
    except PermissionError:
        continue
    raise AssertionError("child creation was not blocked")
print("blocked")
