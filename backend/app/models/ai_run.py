"""AI analysis history table registered with the application database metadata."""

from app.ai.storage import runs
from app.core.database import Base


class AIAnalysisRun(Base):
    __table__ = runs.to_metadata(Base.metadata)
