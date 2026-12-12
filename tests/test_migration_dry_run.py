import sqlite3

from scripts.migration_dry_run import inspect_database, parse_timestamp


def create_database(path):
    connection = sqlite3.connect(path)
    connection.executescript("""
        PRAGMA foreign_keys = ON;

        CREATE TABLE wallet (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            available_balance REAL NOT NULL
        );

        CREATE TABLE holdings (
            symbol TEXT PRIMARY KEY,
            quantity REAL NOT NULL CHECK (quantity >= 0)
        );

        CREATE TABLE transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            side TEXT NOT NULL,
            symbol TEXT NOT NULL,
            quantity REAL NOT NULL,
            price REAL NOT NULL,
            total REAL NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            login_password_hash TEXT NOT NULL,
            funds_password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            is_suspended INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE user_wallets (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            available_balance REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD'
        );

        CREATE TABLE user_holdings (
            user_id INTEGER NOT NULL REFERENCES users(id),
            symbol TEXT NOT NULL,
            quantity REAL NOT NULL,
            PRIMARY KEY (user_id, symbol)
        );

        CREATE TABLE user_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            side TEXT NOT NULL,
            symbol TEXT NOT NULL,
            quantity REAL NOT NULL,
            price REAL NOT NULL,
            total REAL NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE auth_sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE admin_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_login_at TEXT
        );

        CREATE TABLE admin_sessions (
            token_hash TEXT PRIMARY KEY,
            admin_id INTEGER NOT NULL REFERENCES admin_users(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at TEXT NOT NULL,
            revoked_at TEXT
        );

        CREATE TABLE admin_audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_admin_id INTEGER NOT NULL REFERENCES admin_users(id),
            action TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        INSERT INTO users (
            email, login_password_hash, funds_password_hash
        ) VALUES ('test@example.com', 'hash1', 'hash2');

        INSERT INTO user_wallets (user_id, available_balance)
        VALUES (1, 100);

        INSERT INTO admin_users (email, password_hash, role)
        VALUES ('admin@example.com', 'hash', 'super_admin');
    """)
    connection.commit()
    connection.close()


def test_dry_run_reports_tables_and_counts(tmp_path):
    db = tmp_path / "test.db"
    create_database(db)

    report = inspect_database(db)

    assert report["read_only"] is True
    assert report["sqlite_integrity"] == "ok"
    assert report["tables"]["users"]["row_count"] == 1
    assert report["tables"]["user_wallets"]["row_count"] == 1
    assert report["missing_expected_tables"] == []
    assert report["ready_for_migration_review"] is True


def test_dry_run_reports_identity_sequence_values(tmp_path):
    db = tmp_path / "test.db"
    create_database(db)

    report = inspect_database(db)

    assert report["identity_sequences"]["users"] == {
        "maximum_existing_id": 1,
        "next_value_after_migration": 2,
    }


def test_dry_run_detects_invalid_timestamp(tmp_path):
    db = tmp_path / "test.db"
    create_database(db)

    connection = sqlite3.connect(db)
    connection.execute("""
        INSERT INTO users (
            email, login_password_hash, funds_password_hash, created_at
        ) VALUES (?, ?, ?, ?)
    """, ("second@example.com", "hash", "hash", "not-a-date"))
    connection.commit()
    connection.close()

    report = inspect_database(db)

    assert report["timestamp_review"]["invalid_values"]
    assert report["ready_for_migration_review"] is False


def test_timestamp_parser_assumes_utc_for_naive_values():
    parsed, was_naive = parse_timestamp("2026-12-12 10:30:00")

    assert parsed.isoformat() == "2026-12-12T10:30:00+00:00"
    assert was_naive is True


def test_dry_run_does_not_modify_database(tmp_path):
    db = tmp_path / "test.db"
    create_database(db)

    before = db.read_bytes()
    inspect_database(db)
    after = db.read_bytes()

    assert before == after
