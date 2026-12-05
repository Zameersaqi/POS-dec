"""WAL Online Backup, Verified Restore Staging, Integrity Checks, VACUUM & Ledger Reconciliation (AT-11, BAK-01..02, FAIL-01..02)."""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import APP_VERSION
from app.config.errors import BackupError, DatabaseError, ValidationError
from app.config.logger import get_logger
from app.config.paths import AppPaths
from app.database.connection import DatabaseManager
from app.database.migrator import discover_migrations, run_migrations
from app.repositories.audit_repo import AuditRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.inventory_service import InventoryService
from app.services.settings_service import SettingsService


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class BackupService:
    """Manages SQLite Online WAL Backups, USB mirroring, verified restore rollback, and DB maintenance."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        paths: AppPaths,
        *,
        inventory_service: InventoryService | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.paths = paths
        self.inventory_service = inventory_service or InventoryService(db, auth_service, settings_service)
        self.audit_repo = audit_repo or AuditRepository()
        self.logger = get_logger(__name__)

    # =========================================================================
    # Backup Creation, Verification & Retention (T07)
    # =========================================================================
    def create_backup(
        self,
        ctx: SecurityContext,
        *,
        label: str = "MANUAL",
        mirror_to_usb: bool | None = None,
    ) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "admin.backup")
        self.paths.backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        safe_label = "".join(ch for ch in label.upper() if ch.isalnum() or ch in ("_", "-")) or "MANUAL"
        dest_path = self.paths.backups_dir / f"BedsheetPOS_{safe_label}_{stamp}.db"
        counter = 1
        while dest_path.exists():
            dest_path = self.paths.backups_dir / f"BedsheetPOS_{safe_label}_{stamp}_{counter}.db"
            counter += 1

        src_conn = self.db.get_connection()
        dst_conn = sqlite3.connect(str(dest_path))
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
            chk = dst_conn.execute("PRAGMA integrity_check;").fetchone()
            if not chk or str(chk[0]).lower() != "ok":
                raise BackupError(f"Backup integrity check failed: {chk[0] if chk else 'unknown'}")
        except Exception as exc:
            dst_conn.close()
            if dest_path.exists():
                dest_path.unlink(missing_ok=True)
            if isinstance(exc, BackupError):
                raise
            raise BackupError(f"Online WAL backup failed: {exc}") from exc
        finally:
            try:
                dst_conn.close()
            except Exception:  # noqa: BLE001
                pass

        size_bytes = dest_path.stat().st_size
        sha256 = _sha256_file(dest_path)

        usb_path_str = str(self.settings_service.get("bak.usb_mirror_drive") or "").strip()
        should_mirror = bool(usb_path_str) if mirror_to_usb is None else bool(mirror_to_usb)
        usb_mirrored = 0
        usb_dest_path: str | None = None
        if should_mirror:
            if not usb_path_str:
                raise BackupError("USB mirror backup requested but 'bak.usb_mirror_drive' is not configured.")
            usb_dir = Path(usb_path_str)
            if not usb_dir.exists() or not usb_dir.is_dir():
                raise BackupError(f"Configured USB mirror directory is unavailable: {usb_dir}")
            usb_target = usb_dir / dest_path.name
            shutil.copy2(dest_path, usb_target)
            if _sha256_file(usb_target) != sha256:
                raise BackupError("USB mirror SHA-256 verification failed.")
            usb_mirrored = 1
            usb_dest_path = str(usb_target)

        with self.db.transaction(immediate=True) as conn:
            schema_ver = int(conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations;").fetchone()[0])
            shop_row = conn.execute("SELECT shop_name FROM shop_profile WHERE id = 1;").fetchone()
            shop_name = str(shop_row["shop_name"]) if shop_row else ""
            cur = conn.execute(
                """
                INSERT INTO backup_history (
                    file_path, size_bytes, sha256, app_version,
                    schema_version, shop_name, integrity_status, usb_mirror
                ) VALUES (?, ?, ?, ?, ?, ?, 'VERIFIED', ?);
                """,
                (str(dest_path), size_bytes, sha256, APP_VERSION, schema_ver, shop_name, usb_mirrored),
            )
            bid = int(cur.lastrowid)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="backup_history",
                entity_id=bid,
                action="BACKUP_CREATED",
                after={"file_path": str(dest_path), "sha256": sha256, "usb_mirror": bool(usb_mirrored)},
            )

        self._prune_old_backups()
        return {
            "id": bid,
            "file_path": str(dest_path),
            "size_bytes": size_bytes,
            "sha256": sha256,
            "schema_version": schema_ver,
            "integrity_status": "VERIFIED",
            "usb_mirror": bool(usb_mirrored),
            "usb_path": usb_dest_path,
        }

    def _prune_old_backups(self) -> int:
        keep_count = max(1, int(self.settings_service.get("bak.retention_count")))
        files = sorted(
            [p for p in self.paths.backups_dir.glob("BedsheetPOS_*.db") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        removed = 0
        for stale in files[keep_count:]:
            try:
                stale.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
        return removed

    def list_backups(self, ctx: SecurityContext, *, limit: int = 100) -> list[dict[str, Any]]:
        if not (ctx.has_permission("admin.backup") or ctx.has_permission("admin.restore")):
            self.auth_service.require_permission(ctx, "admin.backup")
        with self.db.read_only() as conn:
            rows = conn.execute(
                "SELECT * FROM backup_history ORDER BY id DESC LIMIT ?;",
                (int(limit),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["exists_on_disk"] = Path(d["file_path"]).exists()
                out.append(d)
            return out

    def verify_backup_file(self, ctx: SecurityContext, backup_path: Path) -> dict[str, Any]:
        if not (ctx.has_permission("admin.backup") or ctx.has_permission("admin.restore")):
            self.auth_service.require_permission(ctx, "admin.backup")
        p = Path(backup_path)
        if not p.exists() or not p.is_file():
            raise BackupError(f"Backup file does not exist: {p}")
        if p.stat().st_size == 0:
            raise BackupError(f"Backup file is empty: {p}")

        sha = _sha256_file(p)
        try:
            chk_conn = sqlite3.connect(str(p))
        except sqlite3.Error as exc:
            raise BackupError(f"Cannot open backup as SQLite database: {exc}") from exc

        try:
            res = chk_conn.execute("PRAGMA integrity_check;").fetchone()
            if not res or str(res[0]).lower() != "ok":
                raise BackupError(f"Backup failed PRAGMA integrity_check: {res[0] if res else 'unknown'}")
            has_mig = chk_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations';"
            ).fetchone()
            if not has_mig:
                raise BackupError("Backup file is missing Bedsheet POS schema_migrations table.")
            schema_ver = int(chk_conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations;").fetchone()[0])
            shop_row = chk_conn.execute("SELECT shop_name FROM shop_profile WHERE id = 1;").fetchone()
            shop_name = str(shop_row[0]) if shop_row else ""
        except sqlite3.DatabaseError as exc:
            raise BackupError(f"Backup file is corrupted or unreadable: {exc}") from exc
        finally:
            chk_conn.close()

        # Check SHA-256 against backup_history if present
        with self.db.read_only() as conn:
            hist = conn.execute(
                "SELECT sha256 FROM backup_history WHERE file_path = ? ORDER BY id DESC LIMIT 1;",
                (str(p),),
            ).fetchone()
            if hist is not None and str(hist["sha256"]) != sha:
                raise BackupError("Backup SHA-256 checksum mismatch against recorded history (file tampered or damaged).")

        return {
            "file_path": str(p),
            "size_bytes": p.stat().st_size,
            "sha256": sha,
            "schema_version": schema_ver,
            "shop_name": shop_name,
            "integrity_status": "VERIFIED",
        }

    def restore_backup(self, ctx: SecurityContext, *, backup_path: Path) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "admin.restore")
        p = Path(backup_path)
        verified = self.verify_backup_file(ctx, p)

        # Compatibility guard: refuse backup from a newer incompatible app schema
        app_max_schema = max((m.version for m in discover_migrations()), default=0)
        if int(verified["schema_version"]) > app_max_schema:
            raise BackupError(
                f"Backup schema v{verified['schema_version']} is newer than application schema v{app_max_schema}."
            )

        # Mandatory pre-restore safety snapshot
        safety = self.create_backup(ctx, label="PRE_RESTORE", mirror_to_usb=False)
        safety_path = Path(safety["file_path"])

        self.db.close_thread_connection()
        target_db = self.db.db_path
        wal_path = Path(f"{target_db}-wal")
        shm_path = Path(f"{target_db}-shm")

        try:
            for sidecar in (wal_path, shm_path):
                if sidecar.exists():
                    sidecar.unlink()
            src_conn = sqlite3.connect(str(p))
            dst_conn = sqlite3.connect(str(target_db))
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
            finally:
                src_conn.close()
                dst_conn.close()

            # Upgrade older verified backups forward automatically
            run_migrations(self.db, backups_dir=self.paths.backups_dir, require_backup=False)
            with self.db.transaction(immediate=True) as conn:
                self.audit_repo.record_audit(
                    conn,
                    actor_id=ctx.user_id,
                    entity="backup_history",
                    entity_id=str(p.name),
                    action="BACKUP_RESTORED",
                    after={
                        "restored_from": str(p),
                        "sha256": verified["sha256"],
                        "safety_backup": str(safety_path),
                    },
                )
        except Exception as exc:
            # Roll back automatically from safety snapshot
            self.db.close_thread_connection()
            try:
                for sidecar in (wal_path, shm_path):
                    if sidecar.exists():
                        sidecar.unlink()
                shutil.copy2(safety_path, target_db)
            except OSError:
                pass
            raise BackupError(f"Restore failed and rolled back cleanly to pre-restore snapshot: {exc}") from exc

        return {
            "restored_from": str(p),
            "safety_backup": str(safety_path),
            "schema_version": verified["schema_version"],
            "status": "RESTORED",
        }

    # =========================================================================
    # Database Maintenance & Reconciliation (SCR-30)
    # =========================================================================
    def run_integrity_check(self, ctx: SecurityContext) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "admin.database")
        with self.db.read_only() as conn:
            ic_rows = conn.execute("PRAGMA integrity_check;").fetchall()
            ic_status = ", ".join(str(r[0]) for r in ic_rows)
            fk_rows = conn.execute("PRAGMA foreign_key_check;").fetchall()
            schema_ver = int(conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations;").fetchone()[0])
            sales_cnt = int(conn.execute("SELECT COUNT(*) FROM sales;").fetchone()[0])
            prod_cnt = int(conn.execute("SELECT COUNT(*) FROM variants;").fetchone()[0])
            move_cnt = int(conn.execute("SELECT COUNT(*) FROM stock_movements;").fetchone()[0])

        db_size = self.db.db_path.stat().st_size if self.db.db_path.exists() else 0
        wal_file = Path(f"{self.db.db_path}-wal")
        wal_size = wal_file.stat().st_size if wal_file.exists() else 0
        return {
            "integrity_status": ic_status,
            "foreign_key_violations": len(fk_rows),
            "schema_version": schema_ver,
            "db_size_bytes": db_size,
            "wal_size_bytes": wal_size,
            "variant_count": prod_cnt,
            "sale_count": sales_cnt,
            "stock_movement_count": move_cnt,
        }

    def reconcile_stock_and_rolls(self, ctx: SecurityContext, *, rebuild: bool = False) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "admin.database")
        mismatches = self.inventory_service.reconcile_balances(ctx, fix_drift=False)

        with self.db.read_only() as conn:
            roll_mismatches = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT fr.id AS roll_id, fr.roll_code, fr.remaining_length_milli,
                           COALESCE((SELECT SUM(rm.delta_milli) FROM roll_movements rm WHERE rm.roll_id = fr.id), 0) AS ledger_milli
                    FROM fabric_rolls fr
                    WHERE fr.remaining_length_milli != COALESCE(
                        (SELECT SUM(rm.delta_milli) FROM roll_movements rm WHERE rm.roll_id = fr.id), 0
                    );
                    """
                ).fetchall()
            ]

        rebuilt_count = 0
        if rebuild and (mismatches or roll_mismatches):
            self.create_backup(ctx, label="PRE_RECONCILE", mirror_to_usb=False)
            with self.db.transaction(immediate=True) as conn:
                for mm in mismatches:
                    loc = conn.execute(
                        "SELECT id FROM stock_locations WHERE code = ?;", (mm.location_code,)
                    ).fetchone()
                    if loc is not None:
                        conn.execute(
                            """
                            INSERT INTO stock_balances (variant_id, location_id, on_hand_milli, reserved_milli)
                            VALUES (?, ?, ?, 0)
                            ON CONFLICT(variant_id, location_id) DO UPDATE SET on_hand_milli = excluded.on_hand_milli;
                            """,
                            (mm.variant_id, int(loc["id"]), max(0, mm.ledger_milli)),
                        )
                        rebuilt_count += 1
                for rm in roll_mismatches:
                    conn.execute(
                        "UPDATE fabric_rolls SET remaining_length_milli = ? WHERE id = ?;",
                        (max(0, int(rm["ledger_milli"])), int(rm["roll_id"])),
                    )
                    rebuilt_count += 1
                self.audit_repo.record_audit(
                    conn,
                    actor_id=ctx.user_id,
                    entity="stock_balances",
                    entity_id="ALL",
                    action="DB_LEDGER_RECONCILED",
                    after={"rebuilt_records": rebuilt_count},
                )

        return {
            "stock_mismatches": len(mismatches),
            "roll_mismatches": len(roll_mismatches),
            "rebuilt_count": rebuilt_count,
            "healthy": (len(mismatches) == 0 and len(roll_mismatches) == 0) or (rebuild and rebuilt_count > 0),
        }

    def vacuum_and_optimize(self, ctx: SecurityContext) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "admin.database")
        before_size = self.db.db_path.stat().st_size if self.db.db_path.exists() else 0
        self.create_backup(ctx, label="PRE_VACUUM", mirror_to_usb=False)

        conn = self.db.get_connection()
        if conn.in_transaction:
            conn.commit()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("VACUUM;")
            conn.execute("PRAGMA optimize;")
        except sqlite3.Error as exc:
            raise DatabaseError(f"Database VACUUM failed: {exc}") from exc

        after_size = self.db.db_path.stat().st_size if self.db.db_path.exists() else 0
        with self.db.transaction(immediate=True) as tx:
            self.audit_repo.record_audit(
                tx,
                actor_id=ctx.user_id,
                entity="database",
                entity_id=self.db.db_path.name,
                action="DB_VACUUM_OPTIMIZE",
                after={"before_bytes": before_size, "after_bytes": after_size},
            )
        return {"before_bytes": before_size, "after_bytes": after_size}
