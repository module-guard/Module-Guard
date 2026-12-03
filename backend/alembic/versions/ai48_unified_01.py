"""Add AI schema after main 0014, guarded against ambiguous legacy histories.

Revision ID: ai48_unified_01
Revises: 0014
"""

import hashlib
import json

import sqlalchemy as sa

from alembic import op

revision = "ai48_unified_01"
down_revision = "0014"
branch_labels = None
depends_on = None

# Fingerprint of a pristine main e6a5408/0014 schema on PostgreSQL 16.
# Strict comparison intentionally rejects modified or unrecognized databases.
_MAIN_0014_PG16_SHA256 = "29123bdd4fd46b32b9fa14b807711ee6d6e8aea1122bfc289840958649ecb7ad"


def _fingerprint(connection):
    inspector = sa.inspect(connection)
    tables = sorted(inspector.get_table_names(schema="public"))
    objects = {
        "tables": tables,
        "views": sorted(inspector.get_view_names(schema="public")),
        "materialized_views": sorted(inspector.get_materialized_view_names(schema="public")),
    }
    for table in tables:
        columns = inspector.get_columns(table, schema="public")
        objects[table] = {
            "columns": sorted(
                (c["name"], str(c["type"]), c["nullable"], str(c.get("default"))) for c in columns
            ),
            "pk": inspector.get_pk_constraint(table, schema="public").get("constrained_columns"),
            "unique": sorted(
                (c["name"], c["column_names"])
                for c in inspector.get_unique_constraints(table, schema="public")
            ),
            "checks": sorted(
                (c["name"], c["sqltext"])
                for c in inspector.get_check_constraints(table, schema="public")
            ),
            "fks": sorted(
                (
                    c["name"],
                    c["constrained_columns"],
                    c["referred_schema"],
                    c["referred_table"],
                    c["referred_columns"],
                    c.get("options", {}),
                )
                for c in inspector.get_foreign_keys(table, schema="public")
            ),
            "indexes": sorted(
                (
                    i["name"],
                    i["column_names"],
                    i["unique"],
                    str(i.get("dialect_options", {}).get("postgresql_where")),
                    i.get("duplicates_constraint"),
                )
                for i in inspector.get_indexes(table, schema="public")
            ),
        }
    payload = json.dumps(objects, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _guard():
    if op.get_context().as_sql:
        raise RuntimeError("AI migration requires an online PostgreSQL schema check")
    connection = op.get_bind()
    if connection.dialect.name != "postgresql":
        raise RuntimeError("AI migration requires PostgreSQL 16")
    version = connection.exec_driver_sql("SHOW server_version_num").scalar_one()
    if not 160000 <= int(version) < 170000:
        raise RuntimeError("AI migration supports verified PostgreSQL 16 only")
    if connection.exec_driver_sql("SELECT current_schema()").scalar_one() != "public":
        raise RuntimeError("AI migration requires the public schema")
    # Hold locks through the migration so checked tables cannot change concurrently.
    connection.exec_driver_sql("SELECT pg_advisory_xact_lock(480014)")
    extra_schema = connection.exec_driver_sql(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace "
        "WHERE nspname <> 'public' AND nspname <> 'information_schema' "
        "AND left(nspname, 3) <> 'pg_')"
    ).scalar_one()
    if extra_schema:
        raise RuntimeError("AI migration refused: unrecognized schema")
    tables = sorted(sa.inspect(connection).get_table_names(schema="public"))
    quote = connection.dialect.identifier_preparer.quote
    for table in tables:
        connection.exec_driver_sql(f"LOCK TABLE public.{quote(table)} IN ACCESS EXCLUSIVE MODE")
    versions = (
        connection.exec_driver_sql("SELECT version_num FROM public.alembic_version").scalars().all()
    )
    if versions != ["0014"] or _fingerprint(connection) != _MAIN_0014_PG16_SHA256:
        raise RuntimeError("AI migration refused: database is not the verified main 0014 schema")


def _apply_0014():
    op.create_table(
        "ai_analysis_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("scan_id", sa.String(36), nullable=False),
        sa.Column("module_id", sa.String(36), nullable=False),
        sa.Column("version_id", sa.String(36), nullable=False),
        sa.Column("source_digest", sa.String(64), nullable=False),
        sa.Column("input_key", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(255), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("harness_version", sa.String(64), nullable=False),
        sa.Column("validation_version", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("total_tokens", sa.Integer()),
        sa.Column("report", sa.JSON()),
        sa.Column("error_code", sa.Text()),
    )
    op.create_index("ix_ai_analysis_runs_owner_id", "ai_analysis_runs", ["owner_id"])
    op.create_index("ix_ai_analysis_runs_scan_id", "ai_analysis_runs", ["scan_id"])
    op.create_index(
        "ix_ai_runs_reuse", "ai_analysis_runs", ["owner_id", "scan_id", "input_key", "status"]
    )


def _apply_0015():
    condition = sa.text("status = 'RUNNING' AND provider = 'mock'")
    op.create_index(
        "uq_ai_mock_running_owner",
        "ai_analysis_runs",
        ["owner_id"],
        unique=True,
        sqlite_where=condition,
        postgresql_where=condition,
    )


def _apply_0016():
    op.create_table(
        "ai_budget_accounts",
        sa.Column("owner_id", sa.String(36), primary_key=True),
        sa.Column("budget_limit", sa.BigInteger(), nullable=False),
        sa.Column("reserved", sa.BigInteger(), nullable=False),
        sa.Column("spent", sa.BigInteger(), nullable=False),
        sa.Column("request_limit", sa.Integer(), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False),
        sa.Column("active_limit", sa.Integer(), nullable=False),
        sa.Column("active", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "budget_limit >= 0 AND reserved >= 0 AND spent >= 0", name="ck_ai_budget_amounts"
        ),
        sa.CheckConstraint(
            "request_limit >= 0 AND request_count >= 0 AND active_limit > 0 AND active >= 0",
            name="ck_ai_budget_counts",
        ),
        sa.CheckConstraint(
            "spent + reserved <= budget_limit AND active <= active_limit AND request_count <= request_limit",
            name="ck_ai_budget_limits",
        ),
    )
    op.create_table(
        "ai_budget_reservations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "owner_id", sa.String(36), sa.ForeignKey("ai_budget_accounts.owner_id"), nullable=False
        ),
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("ai_analysis_runs.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("price_version", sa.String(64), nullable=False),
        sa.Column("input_limit", sa.Integer(), nullable=False),
        sa.Column("output_limit", sa.Integer(), nullable=False),
        sa.Column("reserved_amount", sa.BigInteger(), nullable=False),
        sa.Column("settled_amount", sa.BigInteger(), nullable=False),
        sa.Column("input_used", sa.Integer()),
        sa.Column("output_used", sa.Integer()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("dispatch_state", sa.String(16), nullable=False),
        sa.UniqueConstraint("owner_id", "request_key", name="uq_ai_budget_request"),
        sa.CheckConstraint(
            "reserved_amount > 0 AND settled_amount >= 0 AND settled_amount <= reserved_amount",
            name="ck_ai_reservation_amount",
        ),
        sa.CheckConstraint("input_limit > 0 AND output_limit > 0", name="ck_ai_reservation_tokens"),
        sa.CheckConstraint(
            "status IN ('RESERVED','SETTLED','UNKNOWN','UNKNOWN_CLOSED','RELEASED')",
            name="ck_ai_reservation_status",
        ),
        sa.CheckConstraint(
            "dispatch_state IN ('NOT_SENT','MAYBE_SENT')", name="ck_ai_reservation_dispatch"
        ),
    )
    op.create_index("ix_ai_budget_reservations_owner_id", "ai_budget_reservations", ["owner_id"])


def _apply_0017():
    op.create_table(
        "ai_worker_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("ai_analysis_runs.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "reservation_id",
            sa.String(36),
            sa.ForeignKey("ai_budget_reservations.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("lease_owner", sa.String(36)),
        sa.Column("fence", sa.String(36)),
        sa.Column("lease_until", sa.BigInteger()),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "status IN ('QUEUED','RUNNING','COMPLETED','UNKNOWN','CANCELLED')",
            name="ck_ai_worker_job_status",
        ),
    )
    op.create_index("ix_ai_worker_jobs_owner_id", "ai_worker_jobs", ["owner_id"])


def _apply_0018():
    for name, kind in (
        ("supervisor_id", sa.String(36)),
        ("process_host", sa.String(64)),
        ("process_boot", sa.String(36)),
        ("process_pid", sa.BigInteger()),
        ("process_start", sa.BigInteger()),
        ("process_heartbeat", sa.BigInteger()),
    ):
        op.add_column("ai_worker_jobs", sa.Column(name, kind, nullable=True))


def _apply_0019():
    with op.batch_alter_table("ai_worker_jobs") as batch:
        batch.add_column(sa.Column("oci_container_id", sa.String(64)))
        batch.add_column(sa.Column("oci_test_owner", sa.String(36)))
        batch.add_column(sa.Column("oci_image_id", sa.String(71)))
        batch.add_column(sa.Column("oci_phase", sa.String(16)))
        batch.create_unique_constraint("uq_ai_worker_oci_id", ["oci_container_id"])


def _apply_0020():
    for name, kind, nullable, default in (
        ("oci_runtime_id", sa.String(64), True, None),
        ("oci_exit_code", sa.Integer(), True, None),
        ("oci_exit_verified_at", sa.DateTime(timezone=True), True, None),
        ("oci_deleted_at", sa.DateTime(timezone=True), True, None),
        ("oci_slot_released", sa.Boolean(), False, sa.false()),
        ("oci_cleanup_token", sa.String(36), True, None),
        ("oci_cleanup_until", sa.BigInteger(), True, None),
        ("oci_cleanup_result", sa.String(24), True, None),
    ):
        op.add_column(
            "ai_worker_jobs", sa.Column(name, kind, nullable=nullable, server_default=default)
        )


def _apply_0021():
    op.add_column("ai_worker_jobs", sa.Column("oci_deadline", sa.BigInteger(), nullable=True))


def _apply_0022():
    op.add_column("ai_worker_jobs", sa.Column("oci_nonce", sa.String(36), nullable=True))
    op.create_index("ix_ai_worker_jobs_oci_nonce", "ai_worker_jobs", ["oci_nonce"], unique=True)


def _apply_0023():
    op.add_column("ai_worker_jobs", sa.Column("oci_start_hash", sa.String(64), nullable=True))


def _apply_0024():
    op.add_column("ai_worker_jobs", sa.Column("oci_image_digest", sa.String(71), nullable=True))


def upgrade():
    _guard()
    _apply_0014()
    _apply_0015()
    _apply_0016()
    _apply_0017()
    _apply_0018()
    _apply_0019()
    _apply_0020()
    _apply_0021()
    _apply_0022()
    _apply_0023()
    _apply_0024()


def downgrade():
    raise RuntimeError("AI data migration cannot be downgraded automatically")
