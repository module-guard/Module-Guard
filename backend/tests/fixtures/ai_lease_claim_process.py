"""Test-only child process for database lease races."""

import sys
from uuid import UUID

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.services.ai_worker_lease import AILeaseStore, LeaseError

engine = create_engine(sys.argv[1])
try:
    try:
        AILeaseStore(sessionmaker(engine)).claim(UUID(sys.argv[2]), UUID(sys.argv[3]))
        print("CLAIMED")
    except LeaseError:
        print("REJECTED")
finally:
    engine.dispose()
