"""Verify OCI nonce uniqueness against the actual isolated PostgreSQL schema."""

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.models.ai_worker_job import AIWorkerJob
from tests.integration.test_ai_unified_migrations_postgres import (
    BACKEND,
    disposable_database,
    migrate,
)

pytest_plugins = ["tests.integration.test_ai_unified_migrations_postgres"]
pytestmark = pytest.mark.postgres


def test_nonce_unique_index_and_null_behavior(admin_url, monkeypatch):
    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, BACKEND, "head")
        engine = create_engine(url)
        try:
            inspector = inspect(engine)
            indexes = [
                item
                for item in inspector.get_indexes("ai_worker_jobs")
                if item["column_names"] == ["oci_nonce"]
            ]
            assert len(indexes) == 1
            assert indexes[0]["name"] == "ix_ai_worker_jobs_oci_nonce"
            assert indexes[0]["unique"] is True
            assert all(
                item["column_names"] != ["oci_nonce"]
                for item in inspector.get_unique_constraints("ai_worker_jobs")
            )
            column = next(
                item
                for item in inspector.get_columns("ai_worker_jobs")
                if item["name"] == "oci_nonce"
            )
            assert column["nullable"] is True and column["type"].length == 36
            orm_column = AIWorkerJob.__table__.c.oci_nonce
            assert orm_column.nullable is True and orm_column.type.length == 36
            orm_indexes = [
                item
                for item in AIWorkerJob.__table__.indexes
                if [col.name for col in item.columns] == ["oci_nonce"]
            ]
            assert (
                len(orm_indexes) == 1
                and orm_indexes[0].name == indexes[0]["name"]
                and orm_indexes[0].unique
            )
            with engine.begin() as conn:
                conn.execute(
                    text("""
                    INSERT INTO ai_budget_accounts
                    (owner_id,budget_limit,reserved,spent,request_limit,request_count,active_limit,active)
                    VALUES ('owner',1000,0,0,10,0,10,0)
                """)
                )
                for number, nonce in [(1, None), (2, None), (3, "same-nonce"), (4, "same-nonce")]:
                    params = {"id": str(number), "nonce": nonce}
                    conn.execute(
                        text("""
                        INSERT INTO ai_analysis_runs
                        (id,owner_id,scan_id,module_id,version_id,source_digest,input_key,provider,
                         model,prompt_version,harness_version,validation_version,status,created_at)
                        VALUES (:id,'owner','scan','module','version','digest','key','test',
                                'fake','p','h','v','RUNNING',now())
                    """),
                        params,
                    )
                    conn.execute(
                        text("""
                        INSERT INTO ai_budget_reservations
                        (id,owner_id,run_id,request_key,model,price_version,input_limit,output_limit,
                         reserved_amount,settled_amount,status,dispatch_state)
                        VALUES (:id,'owner',:id,:id,'fake','v',1,1,1,0,'RESERVED','NOT_SENT')
                    """),
                        params,
                    )
                    statement = text("""
                        INSERT INTO ai_worker_jobs
                        (id,run_id,reservation_id,owner_id,status,cancel_requested,oci_nonce)
                        VALUES (:id,:id,:id,'owner','QUEUED',false,:nonce)
                    """)
                    if number == 4:
                        with pytest.raises(IntegrityError), conn.begin_nested():
                            conn.execute(statement, params)
                    else:
                        conn.execute(statement, params)
                assert (
                    conn.scalar(text("SELECT count(*) FROM ai_worker_jobs WHERE oci_nonce IS NULL"))
                    == 2
                )
                assert (
                    conn.scalar(
                        text("SELECT count(*) FROM ai_worker_jobs WHERE oci_nonce = 'same-nonce'")
                    )
                    == 1
                )
        finally:
            engine.dispose()
