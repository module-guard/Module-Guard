"""Read-only identification aids for the two unrelated 0014 revisions.

This is not a migration, a compatibility proof, or permission to stamp/upgrade.
It recognizes only the documented endpoints; intermediate and divergent states
are deliberately unsupported. Never infer safety from this result alone.
"""

from dataclasses import dataclass

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

MAIN_COLUMNS = {
    "allowblock_entries": "id target_kind target_key repository_id effect reason evidence_urls public_message created_by_id created_by_login created_at expires_at revoked_at revoked_by_id revoked_by_login revoke_reason revoke_evidence_urls".split(),
    "allowblock_events": "id entry_id action actor_id actor_login occurred_at reason evidence_urls snapshot".split(),
}
AI_COLUMNS = {
    "ai_analysis_runs": "id owner_id scan_id module_id version_id source_digest input_key provider model prompt_version harness_version validation_version status created_at finished_at duration_ms total_tokens report error_code".split(),
    "ai_budget_accounts": "owner_id budget_limit reserved spent request_limit request_count active_limit active".split(),
    "ai_budget_reservations": "id owner_id run_id request_key model price_version input_limit output_limit reserved_amount settled_amount input_used output_used status dispatch_state".split(),
    "ai_worker_jobs": "id run_id reservation_id owner_id status lease_owner fence lease_until cancel_requested supervisor_id process_host process_boot process_pid process_start process_heartbeat oci_container_id oci_test_owner oci_image_id oci_phase oci_runtime_id oci_exit_code oci_exit_verified_at oci_deleted_at oci_slot_released oci_cleanup_token oci_cleanup_until oci_cleanup_result oci_deadline oci_nonce oci_start_hash oci_image_digest".split(),
}
INDEXES = {
    "allowblock_entries": {
        "ix_allowblock_entries_target_key",
        "ix_allowblock_entries_repository_id",
        "uq_allowblock_active_target",
    },
    "allowblock_events": {"ix_allowblock_events_entry_id"},
    "ai_analysis_runs": {
        "ix_ai_analysis_runs_owner_id",
        "ix_ai_analysis_runs_scan_id",
        "ix_ai_runs_reuse",
        "uq_ai_mock_running_owner",
    },
    "ai_budget_reservations": {"ix_ai_budget_reservations_owner_id"},
    "ai_worker_jobs": {"ix_ai_worker_jobs_owner_id", "ix_ai_worker_jobs_oci_nonce"},
}
CHECKS = {
    "allowblock_entries": {
        "ck_allowblock_target_kind",
        "ck_allowblock_effect",
        "ck_allowblock_expiry_order",
    },
    "allowblock_events": {"ck_allowblock_event_action"},
    "ai_budget_accounts": {"ck_ai_budget_amounts", "ck_ai_budget_counts", "ck_ai_budget_limits"},
    "ai_budget_reservations": {
        "ck_ai_reservation_amount",
        "ck_ai_reservation_tokens",
        "ck_ai_reservation_status",
        "ck_ai_reservation_dispatch",
    },
    "ai_worker_jobs": {"ck_ai_worker_job_status"},
}
FOREIGN_KEYS = {
    "allowblock_entries": {
        ("repository_id", "repositories", "id"),
        ("created_by_id", "users", "id"),
        ("revoked_by_id", "users", "id"),
    },
    "allowblock_events": {("entry_id", "allowblock_entries", "id"), ("actor_id", "users", "id")},
    "ai_budget_reservations": {
        ("owner_id", "ai_budget_accounts", "owner_id"),
        ("run_id", "ai_analysis_runs", "id"),
    },
    "ai_worker_jobs": {
        ("run_id", "ai_analysis_runs", "id"),
        ("reservation_id", "ai_budget_reservations", "id"),
    },
}
UNIQUE_KEYS = {
    "ai_budget_reservations": {("owner_id", "request_key"), ("run_id",)},
    "ai_worker_jobs": {("run_id",), ("reservation_id",)},
}
UNIQUE_INDEXES = {
    "allowblock_entries": {"uq_allowblock_active_target"},
    "ai_analysis_runs": {"uq_ai_mock_running_owner"},
    "ai_worker_jobs": {"ix_ai_worker_jobs_oci_nonce"},
}


@dataclass(frozen=True)
class AuditResult:
    candidate: str
    versions: tuple[str, ...]
    issues: tuple[str, ...]


def inspect_schema(connection: Connection) -> AuditResult:
    """Inspect names and selected constraints; never mutate or approve migration."""
    if connection.dialect.name != "postgresql":
        raise ValueError("PostgreSQL is required")
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    versions = ()
    if "alembic_version" in tables:
        versions = tuple(
            connection.execute(
                text("SELECT version_num FROM alembic_version ORDER BY version_num")
            ).scalars()
        )
    issues = []

    def check_group(spec, indexes=INDEXES):
        present = set(spec) & tables
        if not present:
            return "absent"
        for table, columns in spec.items():
            if table not in tables:
                issues.append(f"missing table: {table}")
                continue
            missing = set(columns) - {c["name"] for c in inspector.get_columns(table)}
            issues.extend(f"missing column: {table}.{name}" for name in sorted(missing))
            actual_indexes = {i["name"]: i for i in inspector.get_indexes(table)}
            missing_indexes = indexes.get(table, set()) - actual_indexes.keys()
            issues.extend(f"missing index: {table}.{name}" for name in sorted(missing_indexes))
            for name in UNIQUE_INDEXES.get(table, set()) & indexes.get(table, set()):
                if name in actual_indexes and not actual_indexes[name].get("unique"):
                    issues.append(f"nonunique index: {table}.{name}")
            unique_keys = {
                tuple(item["column_names"]) for item in inspector.get_unique_constraints(table)
            }
            for columns in sorted(UNIQUE_KEYS.get(table, set()) - unique_keys):
                issues.append(f"missing unique constraint: {table}.{','.join(columns)}")
            missing_checks = CHECKS.get(table, set()) - {
                c["name"] for c in inspector.get_check_constraints(table)
            }
            issues.extend(f"missing check: {table}.{name}" for name in sorted(missing_checks))
            fks = {
                (fk["constrained_columns"][0], fk["referred_table"], fk["referred_columns"][0])
                for fk in inspector.get_foreign_keys(table)
                if len(fk["constrained_columns"]) == len(fk["referred_columns"]) == 1
            }
            issues.extend(
                f"missing foreign key: {table}.{fk[0]}"
                for fk in sorted(FOREIGN_KEYS.get(table, set()) - fks)
            )
            pk = inspector.get_pk_constraint(table).get("constrained_columns", [])
            expected_pk = "owner_id" if table == "ai_budget_accounts" else "id"
            if pk != [expected_pk]:
                issues.append(f"unexpected primary key: {table}")
        return "present"

    main = check_group(MAIN_COLUMNS)
    only_ai_history = (set(AI_COLUMNS) & tables) == {"ai_analysis_runs"} and versions == ("0014",)
    if only_ai_history:
        ai = check_group(
            {"ai_analysis_runs": AI_COLUMNS["ai_analysis_runs"]},
            {"ai_analysis_runs": INDEXES["ai_analysis_runs"] - {"uq_ai_mock_running_owner"}},
        )
    else:
        ai = check_group(AI_COLUMNS)
    if issues:
        candidate = "INCOMPLETE_OR_UNSUPPORTED"
    elif main == "present" and ai == "present" and not only_ai_history:
        candidate = "BOTH_SCHEMA_CANDIDATE"
    elif main == "present" and ai == "absent" and versions == ("0014",):
        candidate = "MAIN_0014_CANDIDATE"
    elif ai == "present" and main == "absent" and only_ai_history:
        candidate = "AI_0014_CANDIDATE"
    elif ai == "present" and main == "absent" and versions == ("0024",):
        candidate = "AI_0024_CANDIDATE"
    else:
        candidate = "INCOMPLETE_OR_UNSUPPORTED"
        issues.append("unrecognized or inconsistent migration state")
    return AuditResult(candidate, versions, tuple(issues))
