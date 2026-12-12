import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


DATABASE_PATH = Path(__file__).resolve().parents[2] / "data" / "free_world.db"


def database_backend():
    return "postgresql" if os.getenv("DATABASE_URL", "").strip() else "sqlite"


def _postgres_url():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is required for PostgreSQL.")
    return url


def _convert_placeholders(sql):
    """Convert unquoted, uncommented SQLite ? placeholders to psycopg %s."""
    result = []
    i = 0
    state = "normal"
    dollar_tag = None

    while i < len(sql):
        char = sql[i]
        nxt = sql[i + 1] if i + 1 < len(sql) else ""

        if state == "single":
            result.append(char)
            if char == "'" and nxt == "'":
                result.append(nxt)
                i += 2
                continue
            if char == "'":
                state = "normal"

        elif state == "double":
            result.append(char)
            if char == '"' and nxt == '"':
                result.append(nxt)
                i += 2
                continue
            if char == '"':
                state = "normal"

        elif state == "line_comment":
            result.append(char)
            if char == "\n":
                state = "normal"

        elif state == "block_comment":
            result.append(char)
            if char == "*" and nxt == "/":
                result.append(nxt)
                i += 2
                state = "normal"
                continue

        elif state == "dollar":
            if sql.startswith(dollar_tag, i):
                result.append(dollar_tag)
                i += len(dollar_tag)
                state = "normal"
                continue
            result.append(char)

        else:
            if char == "'":
                state = "single"
                result.append(char)
            elif char == '"':
                state = "double"
                result.append(char)
            elif char == "-" and nxt == "-":
                result.extend((char, nxt))
                i += 2
                state = "line_comment"
                continue
            elif char == "/" and nxt == "*":
                result.extend((char, nxt))
                i += 2
                state = "block_comment"
                continue
            elif char == "$":
                j = i + 1
                while j < len(sql) and (sql[j].isalnum() or sql[j] == "_"):
                    j += 1
                if j < len(sql) and sql[j] == "$":
                    dollar_tag = sql[i:j + 1]
                    result.append(dollar_tag)
                    i = j + 1
                    state = "dollar"
                    continue
                result.append(char)
            elif char == "?":
                result.append("%s")
            else:
                result.append(char)

        i += 1

    return "".join(result)


class PostgreSQLConnection:
    def __init__(self, connection):
        self.raw = connection

    def execute(self, sql, parameters=()):
        sql = sql.strip()
        if sql.upper() == "BEGIN IMMEDIATE":
            sql = "BEGIN"
        return self.raw.execute(_convert_placeholders(sql), parameters)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


@contextmanager
def get_connection():
    if database_backend() == "sqlite":
        DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(DATABASE_PATH, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL support requires psycopg. Install requirements.txt."
        ) from exc

    raw_connection = psycopg.connect(
        _postgres_url(),
        connect_timeout=15,
        row_factory=dict_row,
    )
    connection = PostgreSQLConnection(raw_connection)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_postgres_database():
    """Explicitly initialize PostgreSQL; never called by normal app startup."""
    if database_backend() != "postgresql":
        raise RuntimeError("PostgreSQL initialization requires DATABASE_URL.")

    import psycopg

    schema_path = Path(__file__).with_name("postgres_schema.sql")
    schema_sql = schema_path.read_text(encoding="utf-8")

    with psycopg.connect(_postgres_url(), connect_timeout=15) as connection:
        # ClientCursor uses the simple query protocol, supporting the complete
        # schema script, including its PL/pgSQL function and trigger statements.
        psycopg.ClientCursor(connection).execute(schema_sql)

    print("PostgreSQL schema initialized successfully.")
