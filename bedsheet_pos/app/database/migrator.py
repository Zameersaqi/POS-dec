"""Sequential, checksummed, backup-protected database migration runner (Section 7.6, 12, 15.2)."""
from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from app import APP_VERSION
from app.config.errors import MigrationError
from app.config.logger import get_logger
from app.database.connection import DatabaseManager

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


@dataclass(frozen=True)
class MigrationFile:
    version: int
    name: str
    path: Path
    kind: str  # "sql" or "py"
    checksum: str


def split_sql_statements(sql_text: str) -> list[str]:
    """Split SQL text into executable statements while preserving CREATE TRIGGER BEGIN..END blocks."""
    statements: list[str] = []
    buf: list[str] = []
    in_single_quote = False
    in_double_quote = False
    in_line_comment = False
    in_block_comment = False
    trigger_depth = 0

    i = 0
    n = len(sql_text)
    upper_sql = sql_text.upper()

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""

        if in_line_comment:
            buf.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if not in_single_quote and not in_double_quote:
            if ch == "-" and nxt == "-":
                buf.append(ch)
                buf.append(nxt)
                in_line_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "*":
                buf.append(ch)
                buf.append(nxt)
                in_block_comment = True
                i += 2
                continue

        if ch == "'" and not in_double_quote:
            buf.append(ch)
            if in_single_quote and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            in_single_quote = not in_single_quote
            i += 1
            continue

        if ch == '"' and not in_single_quote:
            buf.append(ch)
            in_double_quote = not in_double_quote
            i += 1
            continue

        if not in_single_quote and not in_double_quote:
            # Detect CREATE TRIGGER ... BEGIN ... END;
            if (ch.isalpha() or ch == "_") and (i == 0 or not (sql_text[i - 1].isalnum() or sql_text[i - 1] == "_")):
                # Read identifier token
                j = i
                while j < n and (sql_text[j].isalnum() or sql_text[j] == "_"):
                    j += 1
                token = upper_sql[i:j]
                current_stmt_upper = "".join(buf).upper()
                if token == "BEGIN" and "TRIGGER" in current_stmt_upper:
                    trigger_depth += 1
                elif token == "END" and trigger_depth > 0:
                    trigger_depth -= 1

            if ch == ";" and trigger_depth == 0:
                stmt = "".join(buf).strip()
                if stmt:
                    statements.append(stmt)
                buf = []
                i += 1
                continue

        buf.append(ch)
        i += 1

    trailing = "".join(buf).strip()
    if trailing:
        statements.append(trailing)
    return statements


def _compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compute_sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def discover_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[MigrationFile]:
    """Discover numbered .sql and .py migration files sorted by version integer."""
    if not migrations_dir.exists():
        return []
    found: list[MigrationFile] = []
    seen_versions: set[int] = set()
    for path in sorted(migrations_dir.iterdir()):
        if not path.is_file():
            continue
        if path.name.startswith("__"):
            continue
        suffix = path.suffix.lower()
        if suffix not in {".sql", ".py"}:
            continue
        prefix = path.name.split("_", 1)[0]
        if not prefix.isdigit():
            continue
        version = int(prefix)
        if version in seen_versions:
            raise MigrationError(f"Duplicate migration version {version:03d}: {path.name}")
        seen_versions.add(version)
        checksum = _compute_sha256_bytes(path.read_bytes())
        found.append(
            MigrationFile(
                version=version,
                name=path.name,
                path=path,
                kind=suffix.lstrip("."),
                checksum=checksum,
            )
        )
    found.sort(key=lambda m: m.version)
    return found


def _create_pre_migration_backup(
    db: DatabaseManager,
    backups_dir: Path,
) -> Path | None:
    """Create a WAL-safe Online Backup API snapshot before applying pending migrations."""
    if not db.db_path.exists() or db.db_path.stat().st_size == 0:
        return None
    conn = db.get_connection()
    existing_tables = conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
    ).fetchone()[0]
    if existing_tables == 0:
        return None

    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = backups_dir / f"BedsheetPOS_PRE_MIGRATION_{ts}.db"
    counter = 1
    while backup_path.exists():
        backup_path = backups_dir / f"BedsheetPOS_PRE_MIGRATION_{ts}_{counter}.db"
        counter += 1

    dst_conn = sqlite3.connect(str(backup_path))
    try:
        conn.backup(dst_conn)
        dst_conn.commit()
        integrity_row = dst_conn.execute("PRAGMA integrity_check;").fetchone()
        if not integrity_row or str(integrity_row[0]).lower() != "ok":
            raise MigrationError(
                f"Pre-migration backup failed integrity_check: {integrity_row[0] if integrity_row else 'unknown'}"
            )
    finally:
        dst_conn.close()

    sha256 = _compute_sha256_file(backup_path)
    size_bytes = backup_path.stat().st_size

    has_backup_history = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='backup_history';"
    ).fetchone()
    if has_backup_history:
        schema_ver_row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM schema_migrations;"
        ).fetchone() if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations';"
        ).fetchone() else (0,)
        shop_name_row = conn.execute(
            "SELECT shop_name FROM shop_profile WHERE id = 1;"
        ).fetchone() if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shop_profile';"
        ).fetchone() else None
        with db.transaction(immediate=True):
            conn.execute(
                """
                INSERT INTO backup_history (
                    file_path, size_bytes, sha256, app_version,
                    schema_version, shop_name, integrity_status, usb_mirror
                ) VALUES (?, ?, ?, ?, ?, ?, 'VERIFIED', 0);
                """,
                (
                    str(backup_path),
                    size_bytes,
                    sha256,
                    APP_VERSION,
                    int(schema_ver_row[0]),
                    str(shop_name_row[0]) if shop_name_row else "",
                ),
            )
    return backup_path


def _execute_python_migration(path: Path, conn: sqlite3.Connection) -> None:
    spec = importlib.util.spec_from_file_location(f"bedsheet_mig_{path.stem}", str(path))
    if spec is None or spec.loader is None:
        raise MigrationError(f"Unable to load Python migration: {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    upgrade_fn: Callable[[sqlite3.Connection], None] | None = getattr(module, "upgrade", None)
    if upgrade_fn is None:
        raise MigrationError(f"Python migration {path.name} missing upgrade(conn) function")
    upgrade_fn(conn)


def run_migrations(
    db: DatabaseManager,
    *,
    backups_dir: Path | None = None,
    migrations_dir: Path = MIGRATIONS_DIR,
    require_backup: bool = True,
) -> list[MigrationFile]:
    """Apply all pending migrations atomically; halt safely on any fault."""
    logger = get_logger(__name__)
    migrations = discover_migrations(migrations_dir)
    if not migrations:
        return []

    conn = db.get_connection()
    has_mig_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations';"
    ).fetchone()

    applied_map: dict[int, tuple[str, str]] = {}
    if has_mig_table:
        rows = conn.execute("SELECT version, name, checksum FROM schema_migrations ORDER BY version;").fetchall()
        for row in rows:
            applied_map[int(row["version"])] = (str(row["name"]), str(row["checksum"]))

    pending: list[MigrationFile] = []
    for mig in migrations:
        if mig.version in applied_map:
            recorded_name, recorded_checksum = applied_map[mig.version]
            if recorded_checksum != mig.checksum:
                raise MigrationError(
                    f"Migration checksum mismatch for {mig.name} (recorded {recorded_name}).",
                    details={"version": mig.version, "file": mig.name},
                )
        else:
            pending.append(mig)

    if not pending:
        return []

    if require_backup and backups_dir is not None:
        backup_path = _create_pre_migration_backup(db, backups_dir)
        if backup_path is not None:
            logger.info("Pre-migration backup created at %s", backup_path)

    applied_now: list[MigrationFile] = []
    for mig in pending:
        try:
            with db.transaction(immediate=True) as tx_conn:
                if mig.kind == "sql":
                    sql_text = mig.path.read_text(encoding="utf-8")
                    for stmt in split_sql_statements(sql_text):
                        tx_conn.execute(stmt)
                else:
                    _execute_python_migration(mig.path, tx_conn)

                tx_conn.execute(
                    """
                    INSERT INTO schema_migrations (version, name, checksum)
                    VALUES (?, ?, ?);
                    """,
                    (mig.version, mig.name, mig.checksum),
                )
            applied_now.append(mig)
            logger.info("Applied migration %03d (%s)", mig.version, mig.name)
        except Exception as exc:
            logger.error("Migration %s failed and rolled back: %s", mig.name, exc)
            raise MigrationError(
                f"Upgrade halted safely during {mig.name}; no data changed.",
                details={"version": mig.version, "migration": mig.name, "cause": str(exc)},
            ) from exc

    return applied_now
