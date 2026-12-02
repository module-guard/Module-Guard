"""AI analysis persistence contract; schema creation requires an approved migration.

These tables intentionally use separate metadata: production code must not call
create_all; the database owner must provision them through the project's migration process.
"""

import hashlib
import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    insert,
    select,
    update,
)
from sqlalchemy.orm import Session

metadata = MetaData()
runs = Table(
    "ai_analysis_runs",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("owner_id", String(36), nullable=False, index=True),
    Column("scan_id", String(36), nullable=False, index=True),
    Column("module_id", String(36), nullable=False),
    Column("version_id", String(36), nullable=False),
    Column("source_digest", String(64), nullable=False),
    Column("input_key", String(64), nullable=False),
    Column("provider", String(64), nullable=False),
    Column("model", String(255), nullable=False),
    Column("prompt_version", String(64), nullable=False),
    Column("harness_version", String(64), nullable=False),
    Column("validation_version", String(64), nullable=False),
    Column("status", String(20), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("duration_ms", Integer),
    Column("total_tokens", Integer),
    Column("report", JSON),
    Column("error_code", Text),
)
Index("ix_ai_runs_reuse", runs.c.owner_id, runs.c.scan_id, runs.c.input_key, runs.c.status)
Index(
    "uq_ai_mock_running_owner",
    runs.c.owner_id,
    unique=True,
    sqlite_where=(runs.c.status == "RUNNING") & (runs.c.provider == "mock"),
    postgresql_where=(runs.c.status == "RUNNING") & (runs.c.provider == "mock"),
)


def input_key(
    *,
    owner_id: UUID,
    scan_id: UUID,
    module_id: UUID,
    version_id: UUID,
    source_digest: str,
    graph: dict,
    findings: list[dict],
    provider: str,
    model: str,
    prompt_version: str,
    harness_version: str,
    validation_version: str,
    options: dict,
) -> str:
    """Digest all supplied inputs; callers must provide complete scan-scoped data."""
    payload = {
        "owner_id": str(owner_id),
        "scan_id": str(scan_id),
        "module_id": str(module_id),
        "version_id": str(version_id),
        "source_digest": source_digest,
        "graph": graph,
        "findings": findings,
        "provider": provider,
        "model": model,
        "prompt_version": prompt_version,
        "harness_version": harness_version,
        "validation_version": validation_version,
        "options": options,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


class RunStore:
    """Owner-scoped storage primitives. Caller must also recheck scan visibility."""

    def __init__(self, session: Session):
        self.session = session

    def create(
        self,
        *,
        owner_id,
        scan_id,
        module_id,
        version_id,
        source_digest,
        key,
        provider,
        model,
        prompt_version,
        harness_version,
        validation_version,
    ):
        run_id = uuid4()
        self.session.execute(
            insert(runs).values(
                id=str(run_id),
                owner_id=str(owner_id),
                scan_id=str(scan_id),
                module_id=str(module_id),
                version_id=str(version_id),
                source_digest=source_digest,
                input_key=key,
                provider=provider,
                model=model,
                prompt_version=prompt_version,
                harness_version=harness_version,
                validation_version=validation_version,
                status="RUNNING",
                created_at=datetime.now(timezone.utc),
            )
        )
        return run_id

    def complete(self, owner_id, run_id, report, duration_ms):
        if (
            duration_ms < 0
            or not isinstance(report.get("total_tokens"), int)
            or report["total_tokens"] < 0
        ):
            raise ValueError("invalid usage")
        result = self.session.execute(
            update(runs)
            .where(
                runs.c.id == str(run_id),
                runs.c.owner_id == str(owner_id),
                runs.c.status == "RUNNING",
            )
            .values(
                status="COMPLETED",
                finished_at=datetime.now(timezone.utc),
                duration_ms=duration_ms,
                total_tokens=report["total_tokens"],
                report=report,
            )
        )
        return result.rowcount == 1

    def get(self, owner_id, scan_id, run_id):
        row = (
            self.session.execute(
                select(runs).where(
                    runs.c.owner_id == str(owner_id),
                    runs.c.scan_id == str(scan_id),
                    runs.c.id == str(run_id),
                )
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None

    def history(self, owner_id, scan_id, limit=20):
        if not 1 <= limit <= 50:
            raise ValueError("invalid limit")
        return [
            dict(row)
            for row in self.session.execute(
                select(runs)
                .where(runs.c.owner_id == str(owner_id), runs.c.scan_id == str(scan_id))
                .order_by(runs.c.created_at.desc(), runs.c.id.desc())
                .limit(limit)
            ).mappings()
        ]

    def reusable(self, owner_id, scan_id, key):
        row = (
            self.session.execute(
                select(runs)
                .where(
                    runs.c.owner_id == str(owner_id),
                    runs.c.scan_id == str(scan_id),
                    runs.c.input_key == key,
                    runs.c.status == "COMPLETED",
                )
                .order_by(runs.c.created_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None
