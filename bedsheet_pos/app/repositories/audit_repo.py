"""Parameterized repository for append-only audit_log (T08) and settings_history (T03)."""
from __future__ import annotations

import json
import sqlite3
from typing import Any


class AuditRepository:
    """Reads and appends immutable security and operational audit records."""

    def record_audit(
        self,
        conn: sqlite3.Connection,
        *,
        actor_id: int | None,
        entity: str,
        entity_id: str | int = "",
        action: str,
        approver_id: int | None = None,
        before: Any = None,
        after: Any = None,
        reason: str = "",
        correlation_id: str = "",
    ) -> int:
        before_json = json.dumps(before, ensure_ascii=False) if before is not None else None
        after_json = json.dumps(after, ensure_ascii=False) if after is not None else None
        cur = conn.execute(
            """
            INSERT INTO audit_log (
                actor_id, approver_id, entity, entity_id, action,
                before_json, after_json, reason, correlation_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                actor_id,
                approver_id,
                entity,
                str(entity_id),
                action,
                before_json,
                after_json,
                reason,
                correlation_id,
            ),
        )
        return int(cur.lastrowid)

    def query_audit_logs(
        self,
        conn: sqlite3.Connection,
        *,
        entity: str | None = None,
        actor_id: int | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if entity:
            clauses.append("a.entity = ?")
            params.append(entity)
        if actor_id is not None:
            clauses.append("a.actor_id = ?")
            params.append(actor_id)
        if start_at:
            clauses.append("a.created_at >= ?")
            params.append(start_at)
        if end_at:
            clauses.append("a.created_at <= ?")
            params.append(end_at)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 5000)))
        rows = conn.execute(
            f"""
            SELECT a.*, u1.username AS actor_username, u2.username AS approver_username
            FROM audit_log a
            LEFT JOIN users u1 ON u1.id = a.actor_id
            LEFT JOIN users u2 ON u2.id = a.approver_id
            {where_sql}
            ORDER BY a.id DESC
            LIMIT ?;
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def query_settings_history(
        self,
        conn: sqlite3.Connection,
        *,
        setting_key: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        if setting_key:
            rows = conn.execute(
                """
                SELECT h.*, u.username AS changed_by_username
                FROM settings_history h
                LEFT JOIN users u ON u.id = h.changed_by
                WHERE h.setting_key = ?
                ORDER BY h.hist_id DESC
                LIMIT ?;
                """,
                (setting_key, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT h.*, u.username AS changed_by_username
                FROM settings_history h
                LEFT JOIN users u ON u.id = h.changed_by
                ORDER BY h.hist_id DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
