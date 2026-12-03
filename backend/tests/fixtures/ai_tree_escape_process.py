"""Synthetic leader whose child creates a separate session and a grandchild.

Both descendants exit on their own; this fixture never invokes external commands.
"""

import os
import sys
import time
from pathlib import Path

root = Path(sys.argv[1])
child = os.fork()
if child == 0:
    os.setsid()
    grandchild = os.fork()
    if grandchild == 0:
        (root / "grandchild.pid").write_text(str(os.getpid()))
        time.sleep(6)
        os._exit(0)
    (root / "child.pid").write_text(str(os.getpid()))
    os.waitpid(grandchild, 0)
    os._exit(0)
while not (root / "child.pid").exists() or not (root / "grandchild.pid").exists():
    time.sleep(0.01)
