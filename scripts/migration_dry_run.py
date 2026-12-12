#!/usr/bin/env python3
"""Read-only SQLite migration preflight. Never connects to PostgreSQL."""

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE = PROJECT_ROOT / "data" / "free_world.db"

TABLES = [
    "wallet",
    "holdings",
    "transactions",
    "users",
    "user_wallets",
    "user_holdings",
    "user_transactions",
    "auth_sessions",
    "admin_users",
    "admin_sessions",
    "admin_audit_logs",
]

IDENTITY_TABLES = [
    "transactions",
    "users",
    "user_transactions",
    "admin_users",
    "admin_audit_logs",
]

TIMESTAMP_COLUMNS = {
    "transactions": ["created_at"],
    "users": ["created_at"],
    "user_transactions": ["created_at"],
    "auth_sessions": ["created_at"],
    "admin_users": ["created_at", "last_login_at"],
    "admin_sessions": ["created_at", "expires_at", "revoked_at"],
    "admin_audit_logs": ["created_at"],
}


def parse_timestamp(value):
    """Parse a timestamp and report whether it needs UTC interpretation."""
    if value is None or value == "":
        return None, False

    if isinstance(value, (int, float)):
        return None, False

    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None, False

    is_naive = parsed.tzinfo is None
    if is_naive:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc), is_naive


def inspect_database(database_path=DEFAULT_DATABASE):
    database_path = Path(database_path).resolve()

    if not database_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {database_path}")

    # URI mode=ro guarantees this inspection cannot write to the database.
    connection = sqlite3.connect(
        f"{database_path.as_uri()}?mode=ro",
        uri=True,
    )
    connection.row_factory = sqlite3.Row

    try:
        actual_tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

        report = {
            "database": str(database_path),
            "database_size_bytes": database_path.stat().st_size,
            "read_only": True,
            "tables": {},
            "missing_expected_tables": [],
            "unexpected_tables": [],
            "foreign_key_violations": [],
            "timestamp_review": {
                "values_checked": 0,
                "invalid_values": [],
                "naive_values_assumed_utc": 0,
            },
            "identity_sequences": {},
            "sqlite_integrity": None,
            "ready_for_migration_review": False,
        }

        report["sqlite_integrity"] = connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        report["missing_expected_tables"] = sorted(
            set(TABLES) - actual_tables
        )
        report["unexpected_tables"] = sorted(
            actual_tables - set(TABLES) - {"sqlite_sequence"}
        )

        for table in TABLES:
            if table not in actual_tables:
                continue

            columns = [
                row["name"]
                for row in connection.execute(
                    f'PRAGMA table_info("{table}")'
                )
            ]

            count = connection.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]

            report["tables"][table] = {
                "row_count": count,
                "columns": columns,
            }

            for column in TIMESTAMP_COLUMNS.get(table, []):
                if column not in columns:
                    continue

                rows = connection.execute(
                    f'SELECT rowid AS __migration_rowid, "{column}" FROM "{table}" '
                    f'WHERE "{column}" IS NOT NULL'
                ).fetchall()

                for row in rows:
                    report["timestamp_review"]["values_checked"] += 1
                    parsed, was_naive = parse_timestamp(row[column])

                    if parsed is None:
                        report["timestamp_review"]["invalid_values"].append({
                            "table": table,
                            "rowid": row["__migration_rowid"],
                            "column": column,
                            "value": str(row[column]),
                        })
                    elif was_naive:
                        report["timestamp_review"][
                            "naive_values_assumed_utc"
                        ] += 1

            if table in IDENTITY_TABLES and "id" in columns:
                maximum = connection.execute(
                    f'SELECT MAX(id) FROM "{table}"'
                ).fetchone()[0]

                report["identity_sequences"][table] = {
                    "maximum_existing_id": maximum,
                    "next_value_after_migration": (
                        (maximum or 0) + 1
                    ),
                }

        violations = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        report["foreign_key_violations"] = [
            {
                "table": row[0],
                "rowid": row[1],
                "parent_table": row[2],
                "foreign_key_index": row[3],
            }
            for row in violations
        ]

        report["ready_for_migration_review"] = all([
            report["sqlite_integrity"] == "ok",
            not report["missing_expected_tables"],
            not report["foreign_key_violations"],
            not report["timestamp_review"]["invalid_values"],
        ])

        return report

    finally:
        connection.close()


def main():
    database_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DATABASE

    try:
        report = inspect_database(database_path)
    except (OSError, sqlite3.Error) as error:
        print(f"Inspection failed: {error}", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))

    if not report["ready_for_migration_review"]:
        print(
            "\nPREFLIGHT: ISSUES FOUND — review the report before migration.",
            file=sys.stderr,
        )
        return 2

    print("\nPREFLIGHT: Passed. This is not authorization to migrate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
