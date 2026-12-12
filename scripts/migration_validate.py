#!/usr/bin/env python3
"""Read-only SQLite data validation against the PostgreSQL migration contract."""

import json
import math
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

from scripts.migration_dry_run import (
    DEFAULT_DATABASE,
    IDENTITY_TABLES,
    TABLES,
    TIMESTAMP_COLUMNS,
    parse_timestamp,
)

EXPECTED_COLUMNS = {
    "wallet": {"id", "available_balance"},
    "holdings": {"symbol", "quantity"},
    "transactions": {"id", "side", "symbol", "quantity", "price", "total", "created_at"},
    "users": {"id", "email", "login_password_hash", "funds_password_hash", "created_at", "is_suspended"},
    "user_wallets": {"user_id", "available_balance", "currency"},
    "user_holdings": {"user_id", "symbol", "quantity"},
    "user_transactions": {"id", "user_id", "side", "symbol", "quantity", "price", "total", "created_at"},
    "auth_sessions": {"token_hash", "user_id", "created_at"},
    "admin_users": {"id", "email", "password_hash", "role", "is_active", "created_at", "last_login_at"},
    "admin_sessions": {"token_hash", "admin_id", "created_at", "expires_at", "revoked_at"},
    "admin_audit_logs": {"id", "actor_admin_id", "action", "target_type", "target_id", "details_json", "created_at"},
}

REQUIRED_COLUMNS = {
    "wallet": {"id", "available_balance"},
    "holdings": {"symbol", "quantity"},
    "transactions": {"id", "side", "symbol", "quantity", "price", "total", "created_at"},
    "users": {"id", "email", "login_password_hash", "funds_password_hash", "created_at", "is_suspended"},
    "user_wallets": {"user_id", "available_balance", "currency"},
    "user_holdings": {"user_id", "symbol", "quantity"},
    "user_transactions": {"id", "user_id", "side", "symbol", "quantity", "price", "total", "created_at"},
    "auth_sessions": {"token_hash", "user_id", "created_at"},
    "admin_users": {"id", "email", "password_hash", "role", "is_active", "created_at"},
    "admin_sessions": {"token_hash", "admin_id", "created_at", "expires_at"},
    "admin_audit_logs": {"id", "actor_admin_id", "action", "target_type", "details_json", "created_at"},
}

NUMERIC_RULES = {
    "wallet": {"available_balance": "nonnegative"},
    "holdings": {"quantity": "nonnegative"},
    "transactions": {
        "quantity": "nonnegative", "price": "nonnegative", "total": "nonnegative"
    },
    "user_wallets": {"available_balance": "nonnegative"},
    "user_holdings": {"quantity": "nonnegative"},
    "user_transactions": {
        "quantity": "nonnegative", "price": "nonnegative", "total": "nonnegative"
    },
}

EMAIL_TABLES = ("users", "admin_users")
ALLOWED_VALUES = {
    ("users", "is_suspended"): {0, 1},
    ("admin_users", "is_active"): {0, 1},
    ("admin_users", "role"): {"super_admin", "admin", "analyst"},
}


def validate_database(database_path=DEFAULT_DATABASE):
    path = Path(database_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {path}")

    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    report = {
        "database": str(path),
        "read_only": True,
        "schema_issues": [],
        "missing_tables": [],
        "unexpected_tables": [],
        "row_counts": {},
        "null_violations": [],
        "numeric_violations": [],
        "duplicate_emails": [],
        "invalid_enum_values": [],
        "invalid_timestamps": [],
        "invalid_json_values": [],
        "foreign_key_violations": [],
        "identity_sequences": {},
        "sqlite_integrity": None,
        "passed": False,
    }

    try:
        actual_tables = {
            row["name"] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        expected_tables = set(TABLES)

        report["missing_tables"] = sorted(expected_tables - actual_tables)
        report["unexpected_tables"] = sorted(
            actual_tables - expected_tables - {"sqlite_sequence"}
        )

        report["sqlite_integrity"] = connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        for table in TABLES:
            if table not in actual_tables:
                continue

            info = connection.execute(
                f'PRAGMA table_info("{table}")'
            ).fetchall()
            actual_columns = {row["name"] for row in info}
            expected_columns = EXPECTED_COLUMNS[table]

            missing = sorted(expected_columns - actual_columns)
            unexpected = sorted(actual_columns - expected_columns)

            if missing or unexpected:
                report["schema_issues"].append({
                    "table": table,
                    "missing_columns": missing,
                    "unexpected_columns": unexpected,
                })

            report["row_counts"][table] = connection.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]

            for column in sorted(REQUIRED_COLUMNS[table] & actual_columns):
                rows = connection.execute(
                    f'SELECT rowid AS migration_rowid FROM "{table}" '
                    f'WHERE "{column}" IS NULL'
                ).fetchall()
                for row in rows:
                    report["null_violations"].append({
                        "table": table,
                        "rowid": row["migration_rowid"],
                        "column": column,
                    })

            for column, rule in NUMERIC_RULES.get(table, {}).items():
                if column not in actual_columns:
                    continue
                rows = connection.execute(
                    f'SELECT rowid AS migration_rowid, "{column}" AS value '
                    f'FROM "{table}" WHERE "{column}" IS NOT NULL'
                ).fetchall()
                for row in rows:
                    value = row["value"]
                    valid = (
                        isinstance(value, (int, float))
                        and math.isfinite(value)
                        and (rule != "nonnegative" or value >= 0)
                    )
                    if not valid:
                        report["numeric_violations"].append({
                            "table": table,
                            "rowid": row["migration_rowid"],
                            "column": column,
                            "value": repr(value),
                        })

            for column in TIMESTAMP_COLUMNS.get(table, []):
                if column not in actual_columns:
                    continue
                rows = connection.execute(
                    f'SELECT rowid AS migration_rowid, "{column}" AS value '
                    f'FROM "{table}" WHERE "{column}" IS NOT NULL'
                ).fetchall()
                for row in rows:
                    parsed, _ = parse_timestamp(row["value"])
                    if parsed is None:
                        report["invalid_timestamps"].append({
                            "table": table,
                            "rowid": row["migration_rowid"],
                            "column": column,
                            "value": str(row["value"]),
                        })

            for column in actual_columns:
                allowed = ALLOWED_VALUES.get((table, column))
                if allowed is None:
                    continue
                rows = connection.execute(
                    f'SELECT rowid AS migration_rowid, "{column}" AS value '
                    f'FROM "{table}"'
                ).fetchall()
                for row in rows:
                    if row["value"] not in allowed:
                        report["invalid_enum_values"].append({
                            "table": table,
                            "rowid": row["migration_rowid"],
                            "column": column,
                            "value": repr(row["value"]),
                        })

            if table in EMAIL_TABLES and "email" in actual_columns:
                duplicates = connection.execute(
                    f"""
                    SELECT LOWER(TRIM(email)) AS normalized_email, COUNT(*) AS total
                    FROM "{table}"
                    GROUP BY LOWER(TRIM(email))
                    HAVING COUNT(*) > 1
                    """
                ).fetchall()
                for row in duplicates:
                    report["duplicate_emails"].append({
                        "table": table,
                        "normalized_email": row["normalized_email"],
                        "count": row["total"],
                    })

            if table == "admin_audit_logs" and "details_json" in actual_columns:
                rows = connection.execute(
                    """
                    SELECT rowid AS migration_rowid, details_json
                    FROM admin_audit_logs
                    WHERE details_json IS NOT NULL
                    """
                ).fetchall()
                for row in rows:
                    try:
                        json.loads(row["details_json"])
                    except (TypeError, ValueError):
                        report["invalid_json_values"].append({
                            "table": table,
                            "rowid": row["migration_rowid"],
                            "column": "details_json",
                        })

            if table in IDENTITY_TABLES and "id" in actual_columns:
                maximum = connection.execute(
                    f'SELECT MAX(id) FROM "{table}"'
                ).fetchone()[0]
                report["identity_sequences"][table] = {
                    "maximum_existing_id": maximum,
                    "next_value_after_migration": (maximum or 0) + 1,
                }

        report["foreign_key_violations"] = [
            {
                "table": row[0],
                "rowid": row[1],
                "parent_table": row[2],
                "foreign_key_index": row[3],
            }
            for row in connection.execute("PRAGMA foreign_key_check")
        ]

        report["passed"] = all([
            report["sqlite_integrity"] == "ok",
            not report["missing_tables"],
            not report["unexpected_tables"],
            not report["schema_issues"],
            not report["null_violations"],
            not report["numeric_violations"],
            not report["duplicate_emails"],
            not report["invalid_enum_values"],
            not report["invalid_timestamps"],
            not report["invalid_json_values"],
            not report["foreign_key_violations"],
        ])
        return report
    finally:
        connection.close()


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DATABASE
    try:
        report = validate_database(path)
    except (OSError, sqlite3.Error) as error:
        print(f"Validation failed: {error}", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    if not report["passed"]:
        print("\nVALIDATION: FAILED — review issues before migration.", file=sys.stderr)
        return 2

    print("\nVALIDATION: Passed. No migration was performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
