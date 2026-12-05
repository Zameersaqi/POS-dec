"""Diagnostics Summary, Audit Trail Inspection & Sanitized ZIP Support Bundle Export (SCR-31)."""
from __future__ import annotations

import json
import platform
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import APP_VERSION
from app.config.paths import AppPaths
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.repositories.audit_repo import AuditRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.settings_service import SettingsService

_SENSITIVE_TEXT_RE = re.compile(
    r"(password_hash|pin_hash|password|pin)\s*[=:]\s*([^\s,;\"']+)|(\$argon2id\$[^\s,;\"']+)",
    re.IGNORECASE,
)


def _sanitize_text(text: str) -> str:
    return _SENSITIVE_TEXT_RE.sub("[REDACTED]", text)


class DiagnosticsService:
    """Collects non-sensitive workstation/DB telemetry, audit history, and ZIP support bundles."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        workstation: WorkstationIdentity,
        paths: AppPaths,
        *,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.workstation = workstation
        self.paths = paths
        self.audit_repo = audit_repo or AuditRepository()

    def get_system_summary(self, ctx: SecurityContext) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "admin.diagnostics")
        with self.db.read_only() as conn:
            schema_ver = int(conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations;").fetchone()[0])
            failed_prints = int(
                conn.execute("SELECT COUNT(*) FROM print_jobs WHERE status = 'FAILED';").fetchone()[0]
            )
            open_shifts = int(
                conn.execute("SELECT COUNT(*) FROM cash_sessions WHERE status = 'OPEN';").fetchone()[0]
            )
            users_count = int(conn.execute("SELECT COUNT(*) FROM users WHERE is_active = 1;").fetchone()[0])
            table_counts = {}
            for tbl in ("products", "variants", "fabric_rolls", "sales", "purchases", "customers", "suppliers"):
                table_counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()[0])

        log_files = sorted(self.paths.logs_dir.glob("*.log*")) if self.paths.logs_dir.exists() else []
        return {
            "app_version": APP_VERSION,
            "python_version": sys.version.split()[0],
            "os_platform": platform.platform(),
            "workstation_id": self.workstation.workstation_id,
            "hostname": self.workstation.hostname,
            "schema_version": schema_ver,
            "db_path": str(self.paths.db_path),
            "backups_dir": str(self.paths.backups_dir),
            "logs_dir": str(self.paths.logs_dir),
            "exports_dir": str(self.paths.exports_dir),
            "log_file_count": len(log_files),
            "failed_print_jobs": failed_prints,
            "open_cash_shifts": open_shifts,
            "active_users": users_count,
            "table_counts": table_counts,
        }

    def list_recent_audit(self, ctx: SecurityContext, *, limit: int = 200) -> list[dict[str, Any]]:
        if not (ctx.has_permission("admin.view_audit") or ctx.has_permission("admin.diagnostics")):
            self.auth_service.require_permission(ctx, "admin.diagnostics")
        with self.db.read_only() as conn:
            rows = conn.execute(
                """
                SELECT a.id, a.created_at, a.action, a.entity, a.entity_id,
                       COALESCE(u1.username, '') AS actor,
                       COALESCE(u2.username, '') AS approver,
                       a.reason, a.after_json
                FROM audit_log a
                LEFT JOIN users u1 ON u1.id = a.actor_id
                LEFT JOIN users u2 ON u2.id = a.approver_id
                ORDER BY a.id DESC
                LIMIT ?;
                """,
                (int(limit),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                if d.get("after_json"):
                    d["after_json"] = _sanitize_text(str(d["after_json"]))
                out.append(d)
            return out

    def export_support_bundle(
        self,
        ctx: SecurityContext,
        *,
        output_path: Path | None = None,
    ) -> Path:
        self.auth_service.require_permission(ctx, "admin.diagnostics")
        self.paths.exports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        target = output_path or (self.paths.exports_dir / f"BedsheetPOS_SupportBundle_{stamp}.zip")
        target.parent.mkdir(parents=True, exist_ok=True)

        summary = self.get_system_summary(ctx)
        audit_rows = self.list_recent_audit(ctx, limit=250)
        settings_json = self.settings_service.export_settings_json(ctx)

        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(summary, indent=2, default=str))
            zf.writestr("settings_resolved.json", settings_json)
            zf.writestr("recent_audit_log.json", json.dumps(audit_rows, indent=2, default=str))
            if self.paths.logs_dir.exists():
                for log_file in sorted(self.paths.logs_dir.glob("*.log*")):
                    if log_file.is_file():
                        raw_txt = log_file.read_text(encoding="utf-8", errors="replace")
                        zf.writestr(f"logs/{log_file.name}", _sanitize_text(raw_txt))

        with self.db.transaction(immediate=True) as conn:
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="diagnostics",
                entity_id=target.name,
                action="SUPPORT_BUNDLE_EXPORTED",
                after={"bundle_path": str(target)},
            )
        return target
