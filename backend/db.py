"""Database helpers.

Production uses MySQL (set DATABASE_URL=mysql://user:password@host:3306/voltix).
Without DATABASE_URL the API falls back to a local SQLite file, so you can run
and test it without installing MySQL. The SQL is written so it runs on both.
"""
import os
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlparse

from flask import current_app, g

HERE = Path(__file__).parent

# SQLite has no DECIMAL type: store money as text, the column turns it back into a number.
sqlite3.register_adapter(Decimal, str)
sqlite3.register_adapter(datetime, lambda d: d.isoformat(" "))


def database_url():
    return current_app.config["DATABASE_URL"]


def is_mysql():
    return database_url().startswith("mysql")


def _connect():
    url = database_url()
    if url.startswith("mysql"):
        import pymysql  # installed from requirements.txt

        u = urlparse(url)
        return pymysql.connect(
            host=u.hostname,
            port=u.port or 3306,
            user=unquote(u.username or ""),
            password=unquote(u.password or ""),
            database=u.path.lstrip("/"),
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=False,
        )
    path = url.replace("sqlite:///", "", 1) if url.startswith("sqlite:///") else str(HERE / "voltix.db")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = _connect()
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def _sql(sql):
    # Write queries with "?" placeholders; MySQL (PyMySQL) needs "%s".
    return sql.replace("?", "%s") if is_mysql() else sql


def query(sql, params=(), one=False):
    cur = get_db().cursor()
    cur.execute(_sql(sql), params)
    rows = [dict(r) for r in cur.fetchall()]
    cur.close()
    return (rows[0] if rows else None) if one else rows


def execute(sql, params=()):
    cur = get_db().cursor()
    cur.execute(_sql(sql), params)
    last_id = cur.lastrowid
    count = cur.rowcount
    cur.close()
    return last_id, count


def commit():
    get_db().commit()


def rollback():
    get_db().rollback()


def run_schema():
    """Create all tables from schema.sql (MySQL syntax, adapted for SQLite)."""
    sql = (HERE / "schema.sql").read_text(encoding="utf-8")
    if not is_mysql():
        sql = (
            sql.replace("INT AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
            .replace(" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4", "")
        )
    conn = get_db()
    cur = conn.cursor()
    for statement in [s.strip() for s in sql.split(";") if s.strip()]:
        if statement.startswith("--") and "\n" not in statement:
            continue
        cur.execute(statement)
    conn.commit()
    cur.close()


def init_app(app):
    app.config.setdefault("DATABASE_URL", os.getenv("DATABASE_URL", f"sqlite:///{HERE / 'voltix.db'}"))
    app.teardown_appcontext(close_db)
