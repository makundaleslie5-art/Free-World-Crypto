import pytest

from app.core import db_adapter


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT * FROM users WHERE id = ?", "SELECT * FROM users WHERE id = %s"),
        ("SELECT '?' AS marker, id FROM users WHERE id = ?", "SELECT '?' AS marker, id FROM users WHERE id = %s"),
        ("SELECT \"?\" FROM users WHERE id = ?", "SELECT \"?\" FROM users WHERE id = %s"),
        ("SELECT 1 -- ? ignored\nWHERE id = ?", "SELECT 1 -- ? ignored\nWHERE id = %s"),
        ("SELECT 1 /* ? ignored */ WHERE id = ?", "SELECT 1 /* ? ignored */ WHERE id = %s"),
        ("SELECT $$? ignored$$, id FROM users WHERE id = ?", "SELECT $$? ignored$$, id FROM users WHERE id = %s"),
        ("SELECT $tag$? ignored$tag$, id FROM users WHERE id = ?", "SELECT $tag$? ignored$tag$, id FROM users WHERE id = %s"),
        ("SELECT 'it''s ?' WHERE id = ?", "SELECT 'it''s ?' WHERE id = %s"),
        ('SELECT "a""?b" FROM users WHERE id = ?', 'SELECT "a""?b" FROM users WHERE id = %s'),
        ("SELECT 1 WHERE a = ? AND b = ?", "SELECT 1 WHERE a = %s AND b = %s"),
    ],
)
def test_convert_placeholders(sql, expected):
    assert db_adapter._convert_placeholders(sql) == expected


def test_backend_defaults_to_sqlite(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert db_adapter.database_backend() == "sqlite"


def test_backend_selects_postgresql(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    assert db_adapter.database_backend() == "postgresql"


def test_empty_database_url_selects_sqlite(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "   ")
    assert db_adapter.database_backend() == "sqlite"


def test_postgres_url_requires_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="DATABASE_URL is required"):
        db_adapter._postgres_url()


def test_postgres_url_returns_configured_value(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    assert db_adapter._postgres_url() == "postgresql://example"


class FakeCursor:
    def __init__(self, sql, parameters):
        self.sql = sql
        self.parameters = parameters


class FakeRawConnection:
    def __init__(self):
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, parameters=()):
        cursor = FakeCursor(sql, parameters)
        self.executed.append(cursor)
        return cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def test_postgresql_connection_converts_placeholders():
    raw = FakeRawConnection()
    connection = db_adapter.PostgreSQLConnection(raw)

    cursor = connection.execute(
        "SELECT * FROM users WHERE email = ? AND id = ?",
        ("person@example.com", 7),
    )

    assert cursor.sql == "SELECT * FROM users WHERE email = %s AND id = %s"
    assert cursor.parameters == ("person@example.com", 7)


def test_postgresql_connection_translates_begin_immediate():
    raw = FakeRawConnection()
    connection = db_adapter.PostgreSQLConnection(raw)

    connection.execute("BEGIN IMMEDIATE")

    assert raw.executed[0].sql == "BEGIN"


def test_postgresql_connection_delegates_transaction_methods():
    raw = FakeRawConnection()
    connection = db_adapter.PostgreSQLConnection(raw)

    connection.commit()
    connection.rollback()
    connection.close()

    assert raw.commits == 1
    assert raw.rollbacks == 1
    assert raw.closed is True


def test_postgresql_get_connection_commits_and_closes(monkeypatch):
    import sys
    import types

    raw = FakeRawConnection()
    fake_psycopg = types.ModuleType("psycopg")
    fake_rows = types.ModuleType("psycopg.rows")
    fake_rows.dict_row = object()

    calls = {}

    def fake_connect(url, **kwargs):
        calls["url"] = url
        calls["kwargs"] = kwargs
        return raw

    fake_psycopg.connect = fake_connect

    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_rows)

    with db_adapter.get_connection() as connection:
        connection.execute("SELECT * FROM users WHERE id = ?", (1,))

    assert calls["url"] == "postgresql://example"
    assert calls["kwargs"]["connect_timeout"] == 15
    assert calls["kwargs"]["row_factory"] is fake_rows.dict_row
    assert raw.commits == 1
    assert raw.rollbacks == 0
    assert raw.closed is True


def test_postgresql_get_connection_rolls_back_on_error(monkeypatch):
    import sys
    import types

    raw = FakeRawConnection()
    fake_psycopg = types.ModuleType("psycopg")
    fake_rows = types.ModuleType("psycopg.rows")
    fake_rows.dict_row = object()
    fake_psycopg.connect = lambda *args, **kwargs: raw

    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_rows)

    with pytest.raises(ValueError, match="simulated failure"):
        with db_adapter.get_connection():
            raise ValueError("simulated failure")

    assert raw.commits == 0
    assert raw.rollbacks == 1
    assert raw.closed is True
