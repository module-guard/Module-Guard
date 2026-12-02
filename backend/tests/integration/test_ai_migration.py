"""The unified AI migration intentionally rejects SQLite and destructive downgrade."""

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command


def test_ai_history_migration_rejects_unsupported_sqlite(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'migration.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    root = Path(__file__).resolve().parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    with pytest.raises(RuntimeError, match="requires PostgreSQL 16"):
        command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        assert "ai_analysis_runs" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
