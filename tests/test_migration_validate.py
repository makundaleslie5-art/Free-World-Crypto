import sqlite3

from test_migration_dry_run import create_database
from scripts.migration_validate import validate_database


def test_valid_database_passes(tmp_path):
    db = tmp_path / "valid.db"
    create_database(db)

    report = validate_database(db)

    assert report["read_only"] is True
    assert report["passed"] is True
    assert report["schema_issues"] == []
    assert report["null_violations"] == []
    assert report["numeric_violations"] == []


def test_detects_duplicate_emails_ignoring_case(tmp_path):
    db = tmp_path / "duplicate.db"

    # Simulate a legacy database missing the case-insensitive unique constraint.
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            email TEXT NOT NULL,
            login_password_hash TEXT NOT NULL,
            funds_password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            is_suspended INTEGER NOT NULL DEFAULT 0
        );

        INSERT INTO users(email, login_password_hash, funds_password_hash)
        VALUES
            ('test@example.com', 'hash1', 'hash1'),
            ('TEST@example.com', 'hash2', 'hash2');
    """)
    con.commit()
    con.close()

    report = validate_database(db)

    assert report["duplicate_emails"]
    assert report["passed"] is False


def test_detects_negative_wallet_balance(tmp_path):
    db = tmp_path / "negative.db"
    create_database(db)

    con = sqlite3.connect(db)
    con.execute(
        "UPDATE user_wallets SET available_balance = -10 WHERE user_id = 1"
    )
    con.commit()
    con.close()

    report = validate_database(db)

    assert report["numeric_violations"]
    assert report["passed"] is False


def test_detects_invalid_admin_role(tmp_path):
    db = tmp_path / "role.db"
    create_database(db)

    con = sqlite3.connect(db)
    con.execute("UPDATE admin_users SET role = 'unknown'")
    con.commit()
    con.close()

    report = validate_database(db)

    assert report["invalid_enum_values"]
    assert report["passed"] is False


def test_detects_invalid_audit_json(tmp_path):
    db = tmp_path / "json.db"
    create_database(db)

    con = sqlite3.connect(db)
    con.execute("""
        INSERT INTO admin_audit_logs
        (actor_admin_id, action, target_type, details_json)
        VALUES (1, 'test', 'user', 'not-json')
    """)
    con.commit()
    con.close()

    report = validate_database(db)

    assert report["invalid_json_values"]
    assert report["passed"] is False


def test_validator_does_not_modify_database(tmp_path):
    db = tmp_path / "readonly.db"
    create_database(db)

    before = db.read_bytes()
    validate_database(db)
    after = db.read_bytes()

    assert before == after
