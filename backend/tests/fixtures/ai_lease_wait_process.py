"""Test-only process used to verify bounded ProcessRunner termination."""

import os
import sys
import time
from pathlib import Path

Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(30)
