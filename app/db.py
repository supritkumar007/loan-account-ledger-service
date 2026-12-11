"""SQLite database management with WAL mode and serialized write transactions."""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Iterator

from app.config import CHART_OF_ACCOUNTS, SCHEMA_PATH, get_db_path

# Per-database-path re-entrant lock to coordinate concurrent in-process writers
# cleanly alongside SQLite's BEGIN IMMEDIATE transaction locking.
_DB_LOCKS_GUARD = threading.Lock()
_DB_WRITE_LOCKS: dict[str, threading.RLock] = {}


def _get_write_lock(db_path: str) -> threading.RLock:
    with _DB_LOCKS_GUARD:
        lock = _DB_WRITE_LOCKS.get(db_path)
        if lock is None:
            lock = threading.RLock()
            _DB_WRITE_LOCKS[db_path] = lock
        return lock


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """Create a configured SQLite connection with foreign keys and WAL enabled."""
    target = db_path or get_db_path()
    conn = sqlite3.connect(target, timeout=30.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    return conn


def init_db(db_path: str | None = None) -> None:
    """Initialize schema and seed immutable Chart of Accounts."""
    target = db_path or get_db_path()
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    lock = _get_write_lock(target)
    with lock:
        conn = connect(target)
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.executescript(schema_sql)
            with write_tx(conn, target):
                for code, name, acct_type, normal_side in CHART_OF_ACCOUNTS:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO ledger_accounts
                            (account_code, account_name, account_type, normal_side)
                        VALUES (?, ?, ?, ?)
                        """,
                        (code, name, acct_type, normal_side),
                    )
        finally:
            conn.close()


@contextmanager
def read_conn(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a read connection and close it cleanly."""
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_tx(conn: sqlite3.Connection, db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """
    Acquire an exclusive write transaction (`BEGIN IMMEDIATE`).

    Using an in-process RLock + SQLite `BEGIN IMMEDIATE` guarantees that two
    concurrent repayment threads on the same loan serialize strictly without
    lost updates, mid-transaction SQLITE_BUSY deadlocks, or corrupted balances.
    """
    target = db_path or get_db_path()
    lock = _get_write_lock(target)
    with lock:
        attempts = 0
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE;")
                break
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc).lower() and attempts < 20:
                    attempts += 1
                    time.sleep(0.01 * attempts)
                    continue
                raise
        try:
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise


@contextmanager
def write_conn_tx(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Open a connection, run a serialized `BEGIN IMMEDIATE` transaction, and close."""
    target = db_path or get_db_path()
    conn = connect(target)
    try:
        with write_tx(conn, target):
            yield conn
    finally:
        conn.close()
