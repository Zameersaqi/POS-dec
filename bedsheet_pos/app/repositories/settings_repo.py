"""Parameterized repository for settings_values (T02), settings_history (T03), shop_profile (T01), and workstation_profiles (T04)."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from app.config.errors import SettingsConcurrencyError


@dataclass(frozen=True)
class StoredSettingRow:
    setting_key: str
    scope: str
    scope_owner_id: str
    value_json: str
    value_type: str
    version_int: int
    updated_by: int | None
    updated_at: str


class SettingsRepository:
    """Data access layer for scoped configuration and shop/workstation identities."""

    def get_row(
        self,
        conn: sqlite3.Connection,
        setting_key: str,
        scope: str,
        scope_owner_id: str,
    ) -> StoredSettingRow | None:
        row = conn.execute(
            """
            SELECT setting_key, scope, scope_owner_id, value_json, value_type,
                   version_int, updated_by, updated_at
            FROM settings_values
            WHERE setting_key = ? AND scope = ? AND scope_owner_id = ?;
            """,
            (setting_key, scope, scope_owner_id),
        ).fetchone()
        if row is None:
            return None
        return StoredSettingRow(**dict(row))

    def list_all_rows(self, conn: sqlite3.Connection) -> list[StoredSettingRow]:
        rows = conn.execute(
            """
            SELECT setting_key, scope, scope_owner_id, value_json, value_type,
                   version_int, updated_by, updated_at
            FROM settings_values;
            """
        ).fetchall()
        return [StoredSettingRow(**dict(r)) for r in rows]

    def upsert_with_concurrency(
        self,
        conn: sqlite3.Connection,
        *,
        setting_key: str,
        scope: str,
        scope_owner_id: str,
        value: Any,
        value_type: str,
        expected_version: int | None,
        changed_by: int | None,
        change_reason: str = "",
    ) -> int:
        """Upsert setting_values with optimistic concurrency check and append to settings_history."""
        new_value_json = json.dumps(value, ensure_ascii=False)
        existing = self.get_row(conn, setting_key, scope, scope_owner_id)

        if existing is None:
            if expected_version is not None and expected_version != 0:
                raise SettingsConcurrencyError(
                    f"Setting '{setting_key}' changed concurrently; please reload."
                )
            conn.execute(
                """
                INSERT INTO settings_values (
                    setting_key, scope, scope_owner_id, value_json, value_type, version_int, updated_by
                ) VALUES (?, ?, ?, ?, ?, 1, ?);
                """,
                (setting_key, scope, scope_owner_id, new_value_json, value_type, changed_by),
            )
            old_value_json = None
            new_version = 1
        else:
            if expected_version is not None and existing.version_int != expected_version:
                raise SettingsConcurrencyError(
                    f"Setting '{setting_key}' was modified by another session (expected v{expected_version}, found v{existing.version_int}).",
                    details={
                        "setting_key": setting_key,
                        "expected_version": expected_version,
                        "actual_version": existing.version_int,
                    },
                )
            cur = conn.execute(
                """
                UPDATE settings_values
                SET value_json = ?,
                    value_type = ?,
                    version_int = version_int + 1,
                    updated_by = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE setting_key = ? AND scope = ? AND scope_owner_id = ? AND version_int = ?;
                """,
                (
                    new_value_json,
                    value_type,
                    changed_by,
                    setting_key,
                    scope,
                    scope_owner_id,
                    existing.version_int,
                ),
            )
            if cur.rowcount != 1:
                raise SettingsConcurrencyError(
                    f"Concurrent update detected while saving '{setting_key}'."
                )
            old_value_json = existing.value_json
            new_version = existing.version_int + 1

        conn.execute(
            """
            INSERT INTO settings_history (
                setting_key, scope, scope_owner_id, old_value_json,
                new_value_json, changed_by, change_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (
                setting_key,
                scope,
                scope_owner_id,
                old_value_json,
                new_value_json,
                changed_by,
                change_reason,
            ),
        )
        return new_version

    def register_workstation(
        self,
        conn: sqlite3.Connection,
        *,
        workstation_id: str,
        machine_uuid: str,
        hostname: str,
        counter_name: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO workstation_profiles (
                workstation_id, machine_uuid, hostname, counter_name, is_active
            ) VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(workstation_id) DO UPDATE SET
                hostname = excluded.hostname,
                counter_name = excluded.counter_name,
                is_active = 1;
            """,
            (workstation_id, machine_uuid, hostname, counter_name),
        )

    def get_shop_profile(self, conn: sqlite3.Connection) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM shop_profile WHERE id = 1;").fetchone()
        return dict(row) if row else {}

    def update_shop_profile(
        self,
        conn: sqlite3.Connection,
        *,
        fields: dict[str, Any],
        updated_by: int | None,
    ) -> None:
        allowed = {
            "shop_name",
            "urdu_name",
            "tagline",
            "logo_path",
            "address",
            "city",
            "phone",
            "secondary_phone",
            "ntn_number",
            "strn_number",
            "currency_code",
            "currency_symbol",
            "timezone",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_clauses = ", ".join(f"{col} = ?" for col in updates)
        params = list(updates.values()) + [updated_by]
        conn.execute(
            f"""
            UPDATE shop_profile
            SET {set_clauses},
                updated_by = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE id = 1;
            """,
            params,
        )

    def get_max_existing_invoice_number(self, conn: sqlite3.Connection) -> int:
        """Compute highest numeric suffix issued in sales.invoice_no for ST-02 validation."""
        rows = conn.execute("SELECT invoice_no FROM sales;").fetchall()
        max_num = 0
        for row in rows:
            inv_no = str(row["invoice_no"])
            digits = ""
            for ch in reversed(inv_no):
                if ch.isdigit():
                    digits = ch + digits
                else:
                    break
            if digits:
                max_num = max(max_num, int(digits))
        return max_num

    def sync_invoice_sequence(
        self,
        conn: sqlite3.Connection,
        *,
        prefix: str | None = None,
        next_val: int | None = None,
    ) -> None:
        if prefix is not None and next_val is not None:
            conn.execute(
                """
                UPDATE document_sequences
                SET prefix = ?, next_val = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE doc_type = 'INVOICE';
                """,
                (prefix, next_val),
            )
        elif prefix is not None:
            conn.execute(
                """
                UPDATE document_sequences
                SET prefix = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE doc_type = 'INVOICE';
                """,
                (prefix,),
            )
        elif next_val is not None:
            conn.execute(
                """
                UPDATE document_sequences
                SET next_val = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE doc_type = 'INVOICE';
                """,
                (next_val,),
            )
