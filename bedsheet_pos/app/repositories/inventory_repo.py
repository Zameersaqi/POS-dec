"""Parameterized repository for T19, T29-T34 unit conversions, bundles, fabric rolls, and stock ledgers."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.config.errors import StockUnavailableError, ValidationError


class InventoryRepository:
    """Data access layer for locations, stock balances/movements, thaan rolls, bundles, and conversions."""

    # --- Locations (T30) ---
    def list_locations(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM stock_locations WHERE is_active = 1 ORDER BY id ASC;").fetchall()
        return [dict(r) for r in rows]

    def get_location_by_code(self, conn: sqlite3.Connection, code: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM stock_locations WHERE upper(code) = upper(?);", (code.strip(),)
        ).fetchone()
        if row is None:
            raise ValidationError(f"Unknown stock location code '{code}'.")
        return dict(row)

    def get_location_by_id(self, conn: sqlite3.Connection, location_id: int) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM stock_locations WHERE id = ?;", (location_id,)).fetchone()
        if row is None:
            raise ValidationError(f"Stock location #{location_id} not found.")
        return dict(row)

    # --- Unit Conversions (T19) ---
    def upsert_unit_conversion(
        self,
        conn: sqlite3.Connection,
        *,
        from_unit_id: int,
        to_unit_id: int,
        factor_micro: int,
        product_id: int | None = None,
    ) -> int:
        if from_unit_id == to_unit_id:
            raise ValidationError("From Unit and To Unit must be different.")
        if product_id is None:
            existing = conn.execute(
                "SELECT id FROM unit_conversions WHERE from_unit_id = ? AND to_unit_id = ? AND product_id IS NULL;",
                (from_unit_id, to_unit_id),
            ).fetchone()
        else:
            existing = conn.execute(
                "SELECT id FROM unit_conversions WHERE from_unit_id = ? AND to_unit_id = ? AND product_id = ?;",
                (from_unit_id, to_unit_id, product_id),
            ).fetchone()

        if existing is not None:
            cid = int(existing["id"])
            conn.execute(
                "UPDATE unit_conversions SET factor_micro = ? WHERE id = ?;",
                (int(factor_micro), cid),
            )
            return cid

        cur = conn.execute(
            """
            INSERT INTO unit_conversions (from_unit_id, to_unit_id, product_id, factor_micro)
            VALUES (?, ?, ?, ?);
            """,
            (from_unit_id, to_unit_id, product_id, int(factor_micro)),
        )
        return int(cur.lastrowid)

    def get_conversion_factor_micro(
        self,
        conn: sqlite3.Connection,
        *,
        from_unit_id: int,
        to_unit_id: int,
        product_id: int | None = None,
    ) -> int | None:
        if from_unit_id == to_unit_id:
            return 1_000_000
        if product_id is not None:
            row = conn.execute(
                "SELECT factor_micro FROM unit_conversions WHERE from_unit_id = ? AND to_unit_id = ? AND product_id = ?;",
                (from_unit_id, to_unit_id, product_id),
            ).fetchone()
            if row is not None:
                return int(row["factor_micro"])
        row = conn.execute(
            "SELECT factor_micro FROM unit_conversions WHERE from_unit_id = ? AND to_unit_id = ? AND product_id IS NULL;",
            (from_unit_id, to_unit_id),
        ).fetchone()
        return int(row["factor_micro"]) if row is not None else None

    def list_unit_conversions(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT uc.*, u1.code AS from_code, u2.code AS to_code, p.name_en AS product_name
            FROM unit_conversions uc
            JOIN units u1 ON u1.id = uc.from_unit_id
            JOIN units u2 ON u2.id = uc.to_unit_id
            LEFT JOIN products p ON p.id = uc.product_id
            ORDER BY uc.id ASC;
            """
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Stock Balances & Append-Only Movements (T33, T34) ---
    def get_balance(
        self, conn: sqlite3.Connection, *, variant_id: int, location_id: int
    ) -> dict[str, int]:
        row = conn.execute(
            "SELECT on_hand_milli, reserved_milli FROM stock_balances WHERE variant_id = ? AND location_id = ?;",
            (variant_id, location_id),
        ).fetchone()
        if row is None:
            return {"on_hand_milli": 0, "reserved_milli": 0, "available_milli": 0}
        on_hand = int(row["on_hand_milli"])
        reserved = int(row["reserved_milli"])
        return {
            "on_hand_milli": on_hand,
            "reserved_milli": reserved,
            "available_milli": on_hand - reserved,
        }

    def append_movement_and_update_balance(
        self,
        conn: sqlite3.Connection,
        *,
        variant_id: int,
        location_id: int,
        qty_in_milli: int = 0,
        qty_out_milli: int = 0,
        source_type: str,
        source_id: int | None = None,
        unit_cost_snapshot_paisa: int | None = None,
        created_by: int | None = None,
        allow_negative: bool = False,
    ) -> int:
        if qty_in_milli < 0 or qty_out_milli < 0:
            raise ValidationError("Movement quantities cannot be negative.")
        if qty_in_milli == 0 and qty_out_milli == 0:
            raise ValidationError("Movement must have non-zero quantity.")

        bal = self.get_balance(conn, variant_id=variant_id, location_id=location_id)
        if qty_out_milli > 0 and not allow_negative:
            if bal["available_milli"] < qty_out_milli:
                raise StockUnavailableError(
                    f"Insufficient stock for variant #{variant_id}: available {bal['available_milli'] / 1000:.3f}, requested {qty_out_milli / 1000:.3f}."
                )

        new_on_hand = bal["on_hand_milli"] + int(qty_in_milli) - int(qty_out_milli)
        cur = conn.execute(
            """
            INSERT INTO stock_movements (
                variant_id, location_id, base_qty_in_milli, base_qty_out_milli,
                source_type, source_id, unit_cost_snapshot_paisa, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                variant_id,
                location_id,
                int(qty_in_milli),
                int(qty_out_milli),
                source_type,
                source_id,
                unit_cost_snapshot_paisa,
                created_by,
            ),
        )
        conn.execute(
            """
            INSERT INTO stock_balances (variant_id, location_id, on_hand_milli, reserved_milli)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(variant_id, location_id) DO UPDATE SET
                on_hand_milli = excluded.on_hand_milli;
            """,
            (variant_id, location_id, new_on_hand),
        )
        return int(cur.lastrowid)

    def adjust_reserved(
        self,
        conn: sqlite3.Connection,
        *,
        variant_id: int,
        location_id: int,
        delta_reserved_milli: int,
        allow_negative_available: bool = False,
    ) -> None:
        bal = self.get_balance(conn, variant_id=variant_id, location_id=location_id)
        new_reserved = bal["reserved_milli"] + int(delta_reserved_milli)
        if new_reserved < 0:
            new_reserved = 0
        if delta_reserved_milli > 0 and not allow_negative_available:
            if bal["on_hand_milli"] - new_reserved < 0:
                raise StockUnavailableError(
                    f"Insufficient unreserved stock to reserve for variant #{variant_id}."
                )
        conn.execute(
            """
            INSERT INTO stock_balances (variant_id, location_id, on_hand_milli, reserved_milli)
            VALUES (?, ?, 0, ?)
            ON CONFLICT(variant_id, location_id) DO UPDATE SET
                reserved_milli = excluded.reserved_milli;
            """,
            (variant_id, location_id, new_reserved),
        )

    def list_stock_balances(
        self,
        conn: sqlite3.Connection,
        *,
        query: str = "",
        location_code: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses = ["v.is_active = 1", "p.is_active = 1"]
        params: list[Any] = []
        if location_code:
            clauses.append("sl.code = ?")
            params.append(location_code)
        q = query.strip()
        if q:
            like = f"%{q}%"
            clauses.append("(v.sku = ? OR v.sku LIKE ? OR p.name_en LIKE ? OR p.name_urdu LIKE ?)")
            params.extend([q, like, like, like])
        where_sql = "WHERE " + " AND ".join(clauses)
        params.append(limit)
        rows = conn.execute(
            f"""
            SELECT sb.variant_id, sb.location_id, sl.code AS location_code, sl.name AS location_name,
                   sb.on_hand_milli, sb.reserved_milli, (sb.on_hand_milli - sb.reserved_milli) AS available_milli,
                   v.sku, v.attribute_signature, v.reorder_level_milli, v.wac_cost_paisa,
                   p.name_en, p.item_type, u.code AS unit_code, u.decimal_places, u.is_continuous
            FROM stock_balances sb
            JOIN stock_locations sl ON sl.id = sb.location_id
            JOIN variants v ON v.id = sb.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = p.base_unit_id
            {where_sql}
            ORDER BY p.name_en ASC, CAST(v.sku AS INTEGER) ASC
            LIMIT ?;
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def list_stock_movements(
        self, conn: sqlite3.Connection, *, variant_id: int | None = None, limit: int = 300
    ) -> list[dict[str, Any]]:
        if variant_id is not None:
            rows = conn.execute(
                """
                SELECT sm.*, v.sku, p.name_en, sl.code AS location_code, u.code AS unit_code, usr.username AS actor_username
                FROM stock_movements sm
                JOIN variants v ON v.id = sm.variant_id
                JOIN products p ON p.id = v.product_id
                JOIN stock_locations sl ON sl.id = sm.location_id
                JOIN units u ON u.id = p.base_unit_id
                LEFT JOIN users usr ON usr.id = sm.created_by
                WHERE sm.variant_id = ?
                ORDER BY sm.id DESC
                LIMIT ?;
                """,
                (variant_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT sm.*, v.sku, p.name_en, sl.code AS location_code, u.code AS unit_code, usr.username AS actor_username
                FROM stock_movements sm
                JOIN variants v ON v.id = sm.variant_id
                JOIN products p ON p.id = v.product_id
                JOIN stock_locations sl ON sl.id = sm.location_id
                JOIN units u ON u.id = p.base_unit_id
                LEFT JOIN users usr ON usr.id = sm.created_by
                ORDER BY sm.id DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Fabric Rolls / Thaan (T31, T32) ---
    def allocate_roll_code(self, conn: sqlite3.Connection) -> str:
        row = conn.execute(
            """
            UPDATE document_sequences
            SET next_val = next_val + 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE doc_type = 'ROLL'
            RETURNING prefix, next_val - 1;
            """
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO document_sequences (doc_type, prefix, next_val) VALUES ('ROLL', 'RL-', 1002);"
            )
            return "RL-1001"
        return f"{row[0]}{row[1]}"

    def create_fabric_roll(
        self,
        conn: sqlite3.Connection,
        *,
        roll_code: str,
        variant_id: int,
        location_id: int,
        original_length_milli: int,
        unit_id: int,
        unit_cost_paisa: int,
        mill_lot: str = "",
        grn_line_id: int | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO fabric_rolls (
                roll_code, variant_id, location_id, original_length_milli,
                remaining_length_milli, unit_id, unit_cost_paisa, mill_lot, status, grn_line_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?);
            """,
            (
                roll_code.strip(),
                variant_id,
                location_id,
                int(original_length_milli),
                int(original_length_milli),
                unit_id,
                int(unit_cost_paisa),
                mill_lot.strip(),
                grn_line_id,
            ),
        )
        return int(cur.lastrowid)

    def get_fabric_roll(self, conn: sqlite3.Connection, roll_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT fr.*, v.sku, p.name_en, p.id AS product_id, p.base_unit_id,
                   bu.code AS base_unit_code, ru.code AS unit_code, sl.code AS location_code
            FROM fabric_rolls fr
            JOIN variants v ON v.id = fr.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units bu ON bu.id = p.base_unit_id
            JOIN units ru ON ru.id = fr.unit_id
            JOIN stock_locations sl ON sl.id = fr.location_id
            WHERE fr.id = ?;
            """,
            (roll_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_fabric_roll_by_code(self, conn: sqlite3.Connection, roll_code: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT id FROM fabric_rolls WHERE roll_code = ?;",
            (roll_code.strip(),),
        ).fetchone()
        return self.get_fabric_roll(conn, int(row["id"])) if row else None

    def list_fabric_rolls(
        self,
        conn: sqlite3.Connection,
        *,
        variant_id: int | None = None,
        status: str | None = None,
        include_exhausted: bool = False,
        fifo_order: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if variant_id is not None:
            clauses.append("fr.variant_id = ?")
            params.append(variant_id)
        if status:
            clauses.append("fr.status = ?")
            params.append(status.upper())
        elif not include_exhausted:
            clauses.append("fr.status IN ('ACTIVE','REMNANT')")
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        order_sql = "fr.created_at ASC, fr.id ASC" if fifo_order else "fr.id DESC"
        rows = conn.execute(
            f"""
            SELECT fr.*, v.sku, p.name_en, ru.code AS unit_code, sl.code AS location_code
            FROM fabric_rolls fr
            JOIN variants v ON v.id = fr.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units ru ON ru.id = fr.unit_id
            JOIN stock_locations sl ON sl.id = fr.location_id
            {where_sql}
            ORDER BY {order_sql};
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def update_roll_remaining(
        self, conn: sqlite3.Connection, *, roll_id: int, remaining_after_milli: int, status: str
    ) -> None:
        conn.execute(
            "UPDATE fabric_rolls SET remaining_length_milli = ?, status = ? WHERE id = ?;",
            (int(remaining_after_milli), status, roll_id),
        )

    def append_roll_movement(
        self,
        conn: sqlite3.Connection,
        *,
        roll_id: int,
        delta_milli: int,
        remaining_after_milli: int,
        source_type: str,
        source_id: int | None = None,
        reason: str = "",
        created_by: int | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO roll_movements (
                roll_id, delta_milli, remaining_after_milli, source_type, source_id, reason, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (
                roll_id,
                int(delta_milli),
                int(remaining_after_milli),
                source_type,
                source_id,
                reason,
                created_by,
            ),
        )
        return int(cur.lastrowid)

    def list_roll_movements(self, conn: sqlite3.Connection, roll_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT rm.*, u.username AS actor_username
            FROM roll_movements rm
            LEFT JOIN users u ON u.id = rm.created_by
            WHERE rm.roll_id = ?
            ORDER BY rm.id DESC;
            """,
            (roll_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Bundle BOM (T29) ---
    def set_bundle_components(
        self, conn: sqlite3.Connection, *, bundle_variant_id: int, components: list[tuple[int, int]]
    ) -> None:
        conn.execute("DELETE FROM bundle_components WHERE bundle_variant_id = ?;", (bundle_variant_id,))
        for comp_vid, qty_milli in components:
            if comp_vid == bundle_variant_id:
                raise ValidationError("A bundle cannot include itself as a component.")
            if qty_milli <= 0:
                raise ValidationError("Component quantity must be positive.")
            conn.execute(
                """
                INSERT INTO bundle_components (bundle_variant_id, component_variant_id, qty_milli)
                VALUES (?, ?, ?);
                """,
                (bundle_variant_id, int(comp_vid), int(qty_milli)),
            )

    def get_bundle_components(self, conn: sqlite3.Connection, bundle_variant_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT bc.*, v.sku AS component_sku, p.name_en AS component_name,
                   v.wac_cost_paisa AS component_wac_paisa, u.code AS component_unit_code,
                   COALESCE((SELECT sb.on_hand_milli - sb.reserved_milli
                             FROM stock_balances sb
                             JOIN stock_locations sl ON sl.id = sb.location_id
                             WHERE sb.variant_id = bc.component_variant_id AND sl.code = 'SELLABLE'), 0) AS available_milli
            FROM bundle_components bc
            JOIN variants v ON v.id = bc.component_variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = p.base_unit_id
            WHERE bc.bundle_variant_id = ?
            ORDER BY bc.id ASC;
            """,
            (bundle_variant_id,),
        ).fetchall()
        return [dict(r) for r in rows]
