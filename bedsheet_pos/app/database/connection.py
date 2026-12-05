"""SQLite 3 (WAL) connection factory and BEGIN IMMEDIATE transaction manager (Section 07 & 7.4)."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config.errors import DatabaseLockedError


class DatabaseManager:
    """Thread-safe SQLite WAL connection factory with explicit transaction control."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        busy_timeout_ms: int = 5000,
        wal_full_sync: bool = True,
    ) -> None:
        self.db_path = Path(db_path)
        self.busy_timeout_ms = max(1000, int(busy_timeout_ms))
        self.wal_full_sync = bool(wal_full_sync)
        self._local = threading.local()
        self._lock = threading.RLock()

    def _configure_connection(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        sync_mode = "FULL" if self.wal_full_sync else "NORMAL"
        conn.execute(f"PRAGMA synchronous = {sync_mode};")
        conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms};")
        conn.execute("PRAGMA temp_store = MEMORY;")

    def connect(self) -> sqlite3.Connection:
        """Open a newly configured connection (explicit isolation_level=None)."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._configure_connection(conn)
        return conn

    def get_connection(self) -> sqlite3.Connection:
        """Return thread-local managed connection."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self.connect()
            self._local.conn = conn
            self._local.tx_depth = 0
        return conn

    def close_thread_connection(self) -> None:
        """Close the current thread's connection if open."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None
                self._local.tx_depth = 0

    @contextmanager
    def transaction(self, *, immediate: bool = True, full_sync: bool | None = None) -> Iterator[sqlite3.Connection]:
        """Execute block inside an atomic BEGIN IMMEDIATE transaction or nested SAVEPOINT."""
        conn = self.get_connection()
        depth: int = getattr(self._local, "tx_depth", 0)
        use_full_sync = self.wal_full_sync if full_sync is None else full_sync

        if depth == 0:
            if use_full_sync:
                conn.execute("PRAGMA synchronous = FULL;")
            begin_stmt = "BEGIN IMMEDIATE;" if immediate else "BEGIN;"
            try:
                conn.execute(begin_stmt)
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if "locked" in msg or "busy" in msg:
                    raise DatabaseLockedError(
                        "Database is currently busy; please try again.",
                        details={"sqlite_error": str(exc)},
                    ) from exc
                raise

            self._local.tx_depth = 1
            try:
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._local.tx_depth = 0
                if use_full_sync and not self.wal_full_sync:
                    try:
                        conn.execute("PRAGMA synchronous = NORMAL;")
                    except sqlite3.Error:
                        pass
        else:
            sp_name = f"sp_{depth}"
            conn.execute(f"SAVEPOINT {sp_name};")
            self._local.tx_depth = depth + 1
            try:
                yield conn
                conn.execute(f"RELEASE SAVEPOINT {sp_name};")
            except Exception:
                try:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
                    conn.execute(f"RELEASE SAVEPOINT {sp_name};")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._local.tx_depth = depth

    @contextmanager
    def read_only(self) -> Iterator[sqlite3.Connection]:
        """Yield thread-local connection for read queries."""
        yield self.get_connection()
