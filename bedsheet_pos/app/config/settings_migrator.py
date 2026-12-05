"""Settings key migrator & scope default provisioner (Section 08)."""
from __future__ import annotations

import json
import sqlite3

from app.config.settings_registry import SettingsRegistry

DEPRECATED_KEY_MAP: dict[str, str] = {
    # Reserved for future key renames across releases
    "pos.allow_neg_stock": "pos.allow_negative_stock",
}


def ensure_scope_defaults(
    conn: sqlite3.Connection,
    registry: SettingsRegistry,
    *,
    workstation_id: str | None = None,
    user_id: int | None = None,
) -> None:
    """Ensure baseline rows exist for GLOBAL/MODULE and optionally WORKSTATION/USER scopes."""
    for defn in registry.all_definitions():
        if defn.scope in ("GLOBAL", "MODULE"):
            owner = ""
        elif defn.scope == "WORKSTATION" and workstation_id:
            owner = workstation_id
        elif defn.scope == "USER" and user_id is not None:
            owner = str(user_id)
        else:
            continue

        conn.execute(
            """
            INSERT OR IGNORE INTO settings_values (
                setting_key, scope, scope_owner_id, value_json, value_type, version_int
            ) VALUES (?, ?, ?, ?, ?, 1);
            """,
            (defn.key, defn.scope, owner, json.dumps(defn.default_value), defn.value_type),
        )


def migrate_deprecated_settings(conn: sqlite3.Connection, registry: SettingsRegistry) -> int:
    """Rename deprecated setting keys in-place without losing user values."""
    migrated = 0
    for old_key, new_key in DEPRECATED_KEY_MAP.items():
        if new_key not in {d.key for d in registry.all_definitions()}:
            continue
        rows = conn.execute(
            "SELECT scope, scope_owner_id, value_json, value_type, version_int, updated_by FROM settings_values WHERE setting_key = ?;",
            (old_key,),
        ).fetchall()
        for row in rows:
            exists_new = conn.execute(
                "SELECT 1 FROM settings_values WHERE setting_key = ? AND scope = ? AND scope_owner_id = ?;",
                (new_key, row["scope"], row["scope_owner_id"]),
            ).fetchone()
            if not exists_new:
                conn.execute(
                    """
                    INSERT INTO settings_values (
                        setting_key, scope, scope_owner_id, value_json, value_type, version_int, updated_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        new_key,
                        row["scope"],
                        row["scope_owner_id"],
                        row["value_json"],
                        row["value_type"],
                        row["version_int"],
                        row["updated_by"],
                    ),
                )
            conn.execute(
                "DELETE FROM settings_values WHERE setting_key = ? AND scope = ? AND scope_owner_id = ?;",
                (old_key, row["scope"], row["scope_owner_id"]),
            )
            migrated += 1
    return migrated
