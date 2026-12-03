"""Opt-in disposable PostgreSQL only; never run against a user database.

Tests create and remove only UUID-named databases on the explicitly supplied
loopback server. Both real migration trees are needed; no Terraform is invoked.
"""

import ast
import io
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.services.ai_migration_audit import inspect_schema
from app.utils.subprocess import ProcessRunner

pytestmark = pytest.mark.postgres
BACKEND = Path(__file__).resolve().parents[2]


@pytest.fixture
def admin_url():
    url = os.getenv("AI48_UNIFIED_TEST_ADMIN_URL")
    if not url:
        pytest.skip("explicit disposable loopback PostgreSQL server required")
    parsed = urlsplit(url)
    if parsed.hostname != "127.0.0.1" or parsed.path != "/mg_ai_test_unified":
        raise ValueError("only the explicitly isolated test server is allowed")
    return url


@pytest.fixture
def legacy_backend():
    path = os.getenv("AI48_LEGACY_BACKEND")
    if not path:
        pytest.skip("explicit legacy AI backend required")
    result = Path(path).resolve()
    assert (result / "alembic/versions/0014_ai_analysis.py").is_file()
    return result


@contextmanager
def disposable_database(admin_url):
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    name = "mg_ai_test_unified_" + uuid4().hex
    url = admin.url.set(database=name)
    created = False
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
        created = True
        yield url.render_as_string(hide_password=False)
    finally:
        if created:
            with admin.connect() as conn:
                conn.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
        admin.dispose()


def migrate(monkeypatch, url, backend, target):
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    command.upgrade(config, target)


def tables(url):
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return set(inspect(connection).get_table_names())
    finally:
        engine.dispose()


def seed_main(url):
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("""
                INSERT INTO allowblock_entries
                (id, target_kind, target_key, effect, reason, evidence_urls, created_at)
                VALUES ('11111111-1111-4111-8111-111111111111','github_owner',
                        'fixture','BLOCK','fixture','[]',now())
            """)
            )
    finally:
        engine.dispose()


def main_row_count(url):
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return conn.scalar(text("SELECT count(*) FROM allowblock_entries"))
    finally:
        engine.dispose()


def revision_config():
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    return config


def test_unique_revision_graph():
    paths = list((BACKEND / "alembic/versions").glob("*.py"))
    revisions = []
    for file in paths:
        for node in ast.parse(file.read_text()).body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "revision" for t in node.targets
            ):
                revisions.append(ast.literal_eval(node.value))
    assert len(revisions) == len(set(revisions))
    assert ScriptDirectory.from_config(revision_config()).get_heads() == ["ai48_unified_01"]


def test_offline_sql_cannot_bypass_schema_check(monkeypatch):
    config = revision_config()
    config.output_buffer = io.StringIO()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1/mg_ai_test_unified")
    with pytest.raises(RuntimeError, match="requires an online PostgreSQL schema check"):
        command.upgrade(config, "0014:head", sql=True)


def test_blank_and_main_database_upgrade(admin_url, monkeypatch):
    with disposable_database(admin_url) as empty, disposable_database(admin_url) as existing:
        migrate(monkeypatch, empty, BACKEND, "head")
        migrate(monkeypatch, existing, BACKEND, "0014")
        seed_main(existing)
        baseline = create_engine(existing)
        try:
            with baseline.connect() as connection:
                assert inspect_schema(connection).candidate == "MAIN_0014_CANDIDATE"
        finally:
            baseline.dispose()
        migrate(monkeypatch, existing, BACKEND, "head")
        assert main_row_count(existing) == 1
        for url in (empty, existing):
            engine = create_engine(url)
            try:
                with engine.connect() as conn:
                    assert (
                        conn.scalar(text("SELECT version_num FROM alembic_version"))
                        == "ai48_unified_01"
                    )
                    names = set(inspect(conn).get_table_names())
                    assert {
                        "allowblock_entries",
                        "allowblock_events",
                        "ai_analysis_runs",
                        "ai_budget_accounts",
                        "ai_budget_reservations",
                        "ai_worker_jobs",
                    } <= names
            finally:
                engine.dispose()


def signature(url):
    engine = create_engine(url)
    try:
        i = inspect(engine)
        result = {}
        for table in (
            "ai_analysis_runs",
            "ai_budget_accounts",
            "ai_budget_reservations",
            "ai_worker_jobs",
        ):
            result[table] = {
                "columns": sorted(
                    (c["name"], str(c["type"]), c["nullable"], str(c.get("default")))
                    for c in i.get_columns(table)
                ),
                "pk": i.get_pk_constraint(table)["constrained_columns"],
                "unique": sorted(
                    (c["name"], c["column_names"]) for c in i.get_unique_constraints(table)
                ),
                "checks": sorted((c["name"], c["sqltext"]) for c in i.get_check_constraints(table)),
                "fks": sorted(
                    (
                        c["name"],
                        c["constrained_columns"],
                        c["referred_table"],
                        c["referred_columns"],
                        c["options"],
                    )
                    for c in i.get_foreign_keys(table)
                ),
                "indexes": sorted(
                    (
                        c["name"],
                        c["column_names"],
                        c["unique"],
                        str(c.get("dialect_options", {}).get("postgresql_where")),
                    )
                    for c in i.get_indexes(table)
                ),
            }
        return result
    finally:
        engine.dispose()


def test_schema_matches_original_ai_migrations(admin_url, legacy_backend, monkeypatch):
    with disposable_database(admin_url) as unified, disposable_database(admin_url) as legacy:
        migrate(monkeypatch, unified, BACKEND, "head")
        migrate(monkeypatch, legacy, legacy_backend, "0024")
        assert signature(unified) == signature(legacy)


def test_downgrade_refuses_to_delete_ai_data(admin_url, monkeypatch):
    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, BACKEND, "head")
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("""
                    INSERT INTO ai_analysis_runs
                    (id, owner_id, scan_id, module_id, version_id, source_digest, input_key,
                     provider, model, prompt_version, harness_version, validation_version,
                     status, created_at)
                    VALUES ('test-run','owner','scan','module','version','digest','input',
                            'test','fake','p','h','v','COMPLETED',now())
                """)
                )
            monkeypatch.setenv("DATABASE_URL", url)
            with pytest.raises(RuntimeError, match="cannot be downgraded automatically"):
                command.downgrade(revision_config(), "0014")
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT count(*) FROM ai_analysis_runs")) == 1
                assert (
                    conn.scalar(text("SELECT version_num FROM alembic_version"))
                    == "ai48_unified_01"
                )
        finally:
            engine.dispose()


def test_schema_matches_legacy_ai_orm(admin_url, legacy_backend, monkeypatch):
    source = """
import json
from sqlalchemy.dialects import postgresql
from app.core.database import Base
import app.models
names = ['ai_analysis_runs', 'ai_budget_accounts', 'ai_budget_reservations', 'ai_worker_jobs']
dialect = postgresql.dialect()
print(json.dumps({name: {c.name: [c.type.compile(dialect=dialect), c.nullable]
                         for c in Base.metadata.tables[name].columns} for name in names}))
"""
    result = ProcessRunner().run(
        [sys.executable, "-c", source],
        cwd=legacy_backend,
        timeout=30,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": str(legacy_backend),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        output_limit=100_000,
    )
    assert result.returncode == 0
    expected = json.loads(result.stdout)
    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, BACKEND, "head")
        engine = create_engine(url)
        try:
            inspector = inspect(engine)
            for table, columns in expected.items():
                actual = {
                    c["name"]: [c["type"].compile(dialect=engine.dialect), c["nullable"]]
                    for c in inspector.get_columns(table)
                }
                assert actual == columns
        finally:
            engine.dispose()


@pytest.mark.parametrize("legacy_revision", [f"{version:04d}" for version in range(14, 25)])
def test_legacy_ai_is_never_upgraded(admin_url, legacy_backend, monkeypatch, legacy_revision):
    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, legacy_backend, legacy_revision)
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("""
                    INSERT INTO ai_analysis_runs
                    (id, owner_id, scan_id, module_id, version_id, source_digest, input_key,
                     provider, model, prompt_version, harness_version, validation_version,
                     status, created_at)
                    VALUES ('test-run','owner','scan','module','version','digest','input',
                            'test','fake','p','h','v','COMPLETED',now())
                """)
                )
            before = tables(url)
            if legacy_revision in {"0014", "0024"}:
                with engine.connect() as conn:
                    assert inspect_schema(conn).candidate == f"AI_{legacy_revision}_CANDIDATE"
            error = RuntimeError if legacy_revision == "0014" else CommandError
            with pytest.raises(error):
                migrate(monkeypatch, url, BACKEND, "head")
            assert tables(url) == before
            with engine.connect() as conn:
                assert (
                    conn.scalar(text("SELECT version_num FROM alembic_version")) == legacy_revision
                )
                assert conn.scalar(text("SELECT count(*) FROM ai_analysis_runs")) == 1
        finally:
            engine.dispose()


def test_incomplete_main_is_rejected_and_data_preserved(admin_url, monkeypatch):
    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, BACKEND, "0014")
        seed_main(url)
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.execute(text("DROP INDEX ix_allowblock_events_entry_id"))
            before = tables(url)
            with pytest.raises(RuntimeError, match="not the verified main 0014 schema"):
                migrate(monkeypatch, url, BACKEND, "head")
            assert tables(url) == before
            assert main_row_count(url) == 1
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0014"
        finally:
            engine.dispose()


def test_wrong_partial_index_is_rejected(admin_url, monkeypatch):
    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, BACKEND, "0014")
        seed_main(url)
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.execute(text("DROP INDEX uq_allowblock_active_target"))
                conn.execute(
                    text("CREATE INDEX uq_allowblock_active_target ON allowblock_entries (effect)")
                )
            with pytest.raises(RuntimeError, match="not the verified main 0014 schema"):
                migrate(monkeypatch, url, BACKEND, "head")
            assert main_row_count(url) == 1
            assert "ai_analysis_runs" not in tables(url)
        finally:
            engine.dispose()


def test_unrecognized_schema_is_rejected(admin_url, monkeypatch):
    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, BACKEND, "0014")
        seed_main(url)
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE SCHEMA unexpected_fixture"))
            with pytest.raises(RuntimeError, match="unrecognized schema"):
                migrate(monkeypatch, url, BACKEND, "head")
            assert main_row_count(url) == 1
            assert "ai_analysis_runs" not in tables(url)
        finally:
            engine.dispose()


def test_unversioned_partial_database_rolls_back(admin_url, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    with disposable_database(admin_url) as url:
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE allowblock_entries (sentinel TEXT NOT NULL)"))
                conn.execute(text("INSERT INTO allowblock_entries VALUES ('keep')"))
            with pytest.raises(SQLAlchemyError):
                migrate(monkeypatch, url, BACKEND, "head")
            assert tables(url) == {"allowblock_entries"}
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT sentinel FROM allowblock_entries")) == "keep"
        finally:
            engine.dispose()


def test_both_schemas_are_not_auto_upgraded(admin_url, legacy_backend, monkeypatch):
    import runpy

    with disposable_database(admin_url) as url:
        migrate(monkeypatch, url, legacy_backend, "0014")
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                context = MigrationContext.configure(conn)
                with Operations.context(context):
                    runpy.run_path(str(BACKEND / "alembic/versions/0014_allowblock.py"))[
                        "upgrade"
                    ]()
                conn.execute(
                    text("""
                    INSERT INTO ai_analysis_runs
                    (id, owner_id, scan_id, module_id, version_id, source_digest, input_key,
                     provider, model, prompt_version, harness_version, validation_version,
                     status, created_at)
                    VALUES ('test-run','owner','scan','module','version','digest','input',
                            'test','fake','p','h','v','COMPLETED',now())
                """)
                )
            seed_main(url)
            before = tables(url)
            with pytest.raises(RuntimeError, match="not the verified main 0014 schema"):
                migrate(monkeypatch, url, BACKEND, "head")
            assert tables(url) == before
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0014"
                assert conn.scalar(text("SELECT count(*) FROM ai_analysis_runs")) == 1
                assert conn.scalar(text("SELECT count(*) FROM allowblock_entries")) == 1
        finally:
            engine.dispose()
