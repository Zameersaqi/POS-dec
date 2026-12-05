"""Parameterized repository for T51-T52 Cash Shifts/Movements, T70-T71 Expenses, and T35-T36 Stock Counts."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.config.errors import ValidationError


class CashAndStocktakeRepository:
    """Data access layer for cash drawer sessions, operational expenses, and physical stocktakes."""

    # --- Sequence Helper ---
    def allocate_doc_no(self, conn: sqlite3.Connection, doc_type: str, default_prefix: str) -> str:
        row = conn.execute(
            """
            UPDATE document_sequences
            SET next_val = next_val + 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE doc_type = ?
            RETURNING prefix, next_val - 1;
            """,
            (doc_type,),
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO document_sequences (doc_type, prefix, next_val) VALUES (?, ?, 1002);",
                (doc_type, default_prefix),
            )
            return f"{default_prefix}1001"
        return f"{row[0]}{row[1]}"

    # --- Cash Sessions (T51) & Movements (T52) ---
    def get_open_shift(self, conn: sqlite3.Connection, workstation_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT cs.*, u.full_name AS opened_by_name, u.username AS opened_by_username
            FROM cash_sessions cs
            LEFT JOIN users u ON u.id = cs.opened_by
            WHERE cs.workstation_id = ? AND cs.status = 'OPEN';
            """,
            (workstation_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_shift(self, conn: sqlite3.Connection, shift_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT cs.*,
                   u_open.full_name AS opened_by_name,
                   u_app.full_name AS approved_by_name
            FROM cash_sessions cs
            LEFT JOIN users u_open ON u_open.id = cs.opened_by
            LEFT JOIN users u_app ON u_app.id = cs.approved_by
            WHERE cs.id = ?;
            """,
            (shift_id,),
        ).fetchone()
        return dict(row) if row else None

    def list_shifts(
        self, conn: sqlite3.Connection, *, workstation_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        if workstation_id:
            rows = conn.execute(
                """
                SELECT cs.*, u_open.full_name AS opened_by_name, u_app.full_name AS approved_by_name
                FROM cash_sessions cs
                LEFT JOIN users u_open ON u_open.id = cs.opened_by
                LEFT JOIN users u_app ON u_app.id = cs.approved_by
                WHERE cs.workstation_id = ?
                ORDER BY cs.id DESC LIMIT ?;
                """,
                (workstation_id, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT cs.*, u_open.full_name AS opened_by_name, u_app.full_name AS approved_by_name
                FROM cash_sessions cs
                LEFT JOIN users u_open ON u_open.id = cs.opened_by
                LEFT JOIN users u_app ON u_app.id = cs.approved_by
                ORDER BY cs.id DESC LIMIT ?;
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_shift(
        self,
        conn: sqlite3.Connection,
        *,
        workstation_id: str,
        opened_by: int,
        opening_float_paisa: int,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO cash_sessions (workstation_id, opened_by, opening_float_paisa, status)
            VALUES (?, ?, ?, 'OPEN');
            """,
            (workstation_id, opened_by, int(opening_float_paisa)),
        )
        return int(cur.lastrowid)

    def append_movement(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: int,
        direction: str,
        source_type: str,
        source_id: int | None,
        amount_paisa: int,
        reason: str = "",
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO cash_movements (session_id, direction, source_type, source_id, amount_paisa, reason)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (session_id, direction, source_type, source_id, int(amount_paisa), reason),
        )
        return int(cur.lastrowid)

    def list_movements(self, conn: sqlite3.Connection, shift_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM cash_movements WHERE session_id = ? ORDER BY id ASC;",
            (shift_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def compute_shift_cash_totals(self, conn: sqlite3.Connection, shift_id: int) -> dict[str, Any]:
        shift = self.get_shift(conn, shift_id)
        if shift is None:
            raise ValidationError(f"Cash shift #{shift_id} not found.")
        opening = int(shift["opening_float_paisa"])
        agg = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN direction = 'IN' THEN amount_paisa ELSE 0 END), 0) AS cash_in,
                COALESCE(SUM(CASE WHEN direction = 'OUT' THEN amount_paisa ELSE 0 END), 0) AS cash_out
            FROM cash_movements
            WHERE session_id = ?;
            """,
            (shift_id,),
        ).fetchone()
        cash_in = int(agg["cash_in"])
        cash_out = int(agg["cash_out"])
        expected = opening + cash_in - cash_out
        by_src_rows = conn.execute(
            """
            SELECT direction, source_type, COALESCE(SUM(amount_paisa), 0) AS total_paisa, COUNT(*) AS tx_count
            FROM cash_movements
            WHERE session_id = ?
            GROUP BY direction, source_type
            ORDER BY direction ASC, source_type ASC;
            """,
            (shift_id,),
        ).fetchall()
        return {
            "shift": shift,
            "opening_float_paisa": opening,
            "cash_in_paisa": cash_in,
            "cash_out_paisa": cash_out,
            "expected_cash_paisa": expected,
            "by_source": [dict(r) for r in by_src_rows],
        }

    def close_shift(
        self,
        conn: sqlite3.Connection,
        *,
        shift_id: int,
        expected_cash_paisa: int,
        counted_paisa: int,
        variance_paisa: int,
        variance_reason: str,
        approved_by: int | None,
    ) -> None:
        conn.execute(
            """
            UPDATE cash_sessions
            SET expected_cash_paisa = ?,
                counted_paisa = ?,
                variance_paisa = ?,
                variance_reason = ?,
                status = 'CLOSED',
                closed_at = strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                approved_by = ?
            WHERE id = ? AND status = 'OPEN';
            """,
            (
                int(expected_cash_paisa),
                int(counted_paisa),
                int(variance_paisa),
                variance_reason.strip(),
                approved_by,
                shift_id,
            ),
        )

    # --- Expense Categories (T71) & Expenses (T70) ---
    def list_expense_categories(self, conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict[str, Any]]:
        where = "WHERE is_active = 1" if active_only else ""
        rows = conn.execute(f"SELECT * FROM expense_categories {where} ORDER BY id ASC;").fetchall()
        return [dict(r) for r in rows]

    def get_expense_category(self, conn: sqlite3.Connection, category_id: int) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM expense_categories WHERE id = ?;", (category_id,)).fetchone()
        return dict(row) if row else None

    def create_expense_category(self, conn: sqlite3.Connection, name: str) -> int:
        clean = name.strip()
        if not clean:
            raise ValidationError("Expense category name is required.")
        cur = conn.execute(
            "INSERT INTO expense_categories (name, is_active) VALUES (?, 1);",
            (clean,),
        )
        return int(cur.lastrowid)

    def insert_expense(
        self,
        conn: sqlite3.Connection,
        *,
        expense_no: str,
        expense_date: str,
        category_id: int,
        amount_paisa: int,
        source: str,
        reference_no: str,
        description: str,
        created_by: int,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO expenses (
                expense_no, expense_date, category_id, amount_paisa,
                source, reference_no, description, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                expense_no,
                expense_date,
                int(category_id),
                int(amount_paisa),
                source,
                reference_no.strip(),
                description.strip(),
                created_by,
            ),
        )
        return int(cur.lastrowid)

    def get_expense(self, conn: sqlite3.Connection, expense_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT e.*, ec.name AS category_name, u.full_name AS created_by_name
            FROM expenses e
            JOIN expense_categories ec ON ec.id = e.category_id
            LEFT JOIN users u ON u.id = e.created_by
            WHERE e.id = ?;
            """,
            (expense_id,),
        ).fetchone()
        return dict(row) if row else None

    def list_expenses(
        self,
        conn: sqlite3.Connection,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        category_id: int | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if date_from:
            clauses.append("e.expense_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("e.expense_date <= ?")
            params.append(date_to)
        if category_id is not None:
            clauses.append("e.category_id = ?")
            params.append(int(category_id))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(int(limit))
        rows = conn.execute(
            f"""
            SELECT e.*, ec.name AS category_name, u.full_name AS created_by_name
            FROM expenses e
            JOIN expense_categories ec ON ec.id = e.category_id
            LEFT JOIN users u ON u.id = e.created_by
            {where}
            ORDER BY e.expense_date DESC, e.id DESC
            LIMIT ?;
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Stock Counts (T35, T36) ---
    def list_countable_variants_with_balance(
        self, conn: sqlite3.Connection, *, location_id: int, variant_ids: list[int] | None = None
    ) -> list[dict[str, Any]]:
        if variant_ids:
            placeholders = ",".join("?" for _ in variant_ids)
            rows = conn.execute(
                f"""
                SELECT v.id AS variant_id, v.sku, p.name_en, p.item_type,
                       COALESCE(sb.on_hand_milli, 0) AS on_hand_milli
                FROM variants v
                JOIN products p ON p.id = v.product_id
                LEFT JOIN stock_balances sb ON sb.variant_id = v.id AND sb.location_id = ?
                WHERE v.id IN ({placeholders}) AND v.is_active = 1 AND p.is_active = 1
                ORDER BY v.id ASC;
                """,
                [location_id, *[int(v) for v in variant_ids]],
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT v.id AS variant_id, v.sku, p.name_en, p.item_type,
                       COALESCE(sb.on_hand_milli, 0) AS on_hand_milli
                FROM variants v
                JOIN products p ON p.id = v.product_id
                LEFT JOIN units u ON u.id = p.base_unit_id
                LEFT JOIN stock_balances sb ON sb.variant_id = v.id AND sb.location_id = ?
                WHERE v.is_active = 1 AND p.is_active = 1
                  AND COALESCE(u.code, '') != 'SRV'
                  AND p.item_type NOT IN ('VIRTUAL_BUNDLE', 'SERVICE')
                ORDER BY v.id ASC;
                """,
                (location_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_stock_count(
        self,
        conn: sqlite3.Connection,
        *,
        count_no: str,
        location_id: int,
        blind: bool,
        created_by: int,
        lines: list[tuple[int, int]],
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO stock_counts (count_no, location_id, status, blind, created_by)
            VALUES (?, ?, 'DRAFT', ?, ?);
            """,
            (count_no, int(location_id), 1 if blind else 0, created_by),
        )
        cid = int(cur.lastrowid)
        for variant_id, expected_milli in lines:
            conn.execute(
                """
                INSERT INTO stock_count_lines (count_id, variant_id, expected_base_milli)
                VALUES (?, ?, ?);
                """,
                (cid, int(variant_id), int(expected_milli)),
            )
        return cid

    def get_stock_count(self, conn: sqlite3.Connection, count_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT sc.*, sl.code AS location_code, sl.name AS location_name,
                   u1.full_name AS created_by_name, u2.full_name AS approved_by_name
            FROM stock_counts sc
            JOIN stock_locations sl ON sl.id = sc.location_id
            LEFT JOIN users u1 ON u1.id = sc.created_by
            LEFT JOIN users u2 ON u2.id = sc.approved_by
            WHERE sc.id = ?;
            """,
            (count_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        lines = conn.execute(
            """
            SELECT scl.*, v.sku, v.wac_cost_paisa, p.name_en, p.name_urdu,
                   u.code AS unit_code, u.is_continuous
            FROM stock_count_lines scl
            JOIN variants v ON v.id = scl.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = p.base_unit_id
            WHERE scl.count_id = ?
            ORDER BY scl.id ASC;
            """,
            (count_id,),
        ).fetchall()
        d["lines"] = [dict(r) for r in lines]
        return d

    def list_stock_counts(self, conn: sqlite3.Connection, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT sc.*, sl.code AS location_code, sl.name AS location_name,
                   u1.full_name AS created_by_name, u2.full_name AS approved_by_name,
                   (SELECT COUNT(*) FROM stock_count_lines scl WHERE scl.count_id = sc.id) AS line_count,
                   (SELECT COUNT(*) FROM stock_count_lines scl WHERE scl.count_id = sc.id AND scl.counted_base_milli IS NOT NULL) AS counted_lines
            FROM stock_counts sc
            JOIN stock_locations sl ON sl.id = sc.location_id
            LEFT JOIN users u1 ON u1.id = sc.created_by
            LEFT JOIN users u2 ON u2.id = sc.approved_by
            ORDER BY sc.id DESC
            LIMIT ?;
            """,
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_count_line(
        self,
        conn: sqlite3.Connection,
        *,
        count_id: int,
        variant_id: int,
        counted_base_milli: int,
    ) -> int:
        row = conn.execute(
            "SELECT id, expected_base_milli FROM stock_count_lines WHERE count_id = ? AND variant_id = ?;",
            (count_id, variant_id),
        ).fetchone()
        if row is None:
            raise ValidationError(f"Variant #{variant_id} is not in stocktake #{count_id}.")
        variance = int(counted_base_milli) - int(row["expected_base_milli"])
        conn.execute(
            """
            UPDATE stock_count_lines
            SET counted_base_milli = ?, variance_base_milli = ?
            WHERE id = ?;
            """,
            (int(counted_base_milli), variance, int(row["id"])),
        )
        return variance

    def set_stock_count_status(
        self,
        conn: sqlite3.Connection,
        *,
        count_id: int,
        status: str,
        approved_by: int | None = None,
        set_posted_at: bool = False,
    ) -> None:
        if set_posted_at:
            conn.execute(
                """
                UPDATE stock_counts
                SET status = ?, approved_by = ?, posted_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE id = ?;
                """,
                (status, approved_by, count_id),
            )
        else:
            conn.execute(
                "UPDATE stock_counts SET status = ? WHERE id = ?;",
                (status, count_id),
            )
