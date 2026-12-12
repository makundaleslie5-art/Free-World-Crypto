"""Additive migration for persistent platform-level trading controls.

Run explicitly against the target database before deploying code that uses
/admin/operations/trading. This migration does not modify user funds or trades.
"""
from app.core.db_adapter import database_backend
from app.core.database import get_connection


def migrate():
    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS platform_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL,
                updated_by_admin_id BIGINT NULL REFERENCES admin_users(id) ON DELETE RESTRICT,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            INSERT INTO platform_settings (setting_key, setting_value)
            VALUES (?, ?)
            ON CONFLICT (setting_key) DO NOTHING
        """, ("trading_enabled", "true"))
    print("Platform settings migration completed on", database_backend())


if __name__ == "__main__":
    migrate()
