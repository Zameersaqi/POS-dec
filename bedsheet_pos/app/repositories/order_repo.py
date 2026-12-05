"""Parameterized repository for T55-T65 Quotations, Advance Orders, Stitching, Deliveries & Sales Returns."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.config.errors import ValidationError


class OrderRepository:
    """Data access layer for quotations, advance bookings, stitching work orders, deliveries, and returns."""

    def _allocate_doc_no(self, conn: sqlite3.Connection, doc_type: str, default_prefix: str) -> str:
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

    # --- Sales Returns (T63, T64, T65) ---
    def get_already_returned_qty_milli(self, conn: sqlite3.Connection, sale_line_id: int) -> int:
        row = conn.execute(
            "SELECT COALESCE(SUM(qty_milli), 0) FROM return_lines WHERE sale_line_id = ?;",
            (sale_line_id,),
        ).fetchone()
        return int(row[0]) if row else 0

    def insert_sale_return(
        self,
        conn: sqlite3.Connection,
        *,
        sale_id: int,
        return_date: str,
        settlement_mode: str,
        manager_approved_by: int | None,
        created_by: int | None,
    ) -> tuple[int, str]:
        return_no = self._allocate_doc_no(conn, "RET", "RET-")
        cur = conn.execute(
            """
            INSERT INTO sale_returns (return_no, sale_id, return_date, settlement_mode, manager_approved_by, created_by)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (return_no, sale_id, return_date, settlement_mode, manager_approved_by, created_by),
        )
        return int(cur.lastrowid), return_no

    def insert_return_line(
        self,
        conn: sqlite3.Connection,
        *,
        return_id: int,
        sale_line_id: int,
        qty_milli: int,
        disposition: str,
        measured_length_milli: int | None = None,
        restock_roll_id: int | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO return_lines (return_id, sale_line_id, qty_milli, disposition, measured_length_milli, restock_roll_id)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (return_id, sale_line_id, int(qty_milli), disposition, measured_length_milli, restock_roll_id),
        )
        return int(cur.lastrowid)

    def create_store_credit(
        self,
        conn: sqlite3.Connection,
        *,
        return_id: int | None,
        customer_id: int,
        amount_paisa: int,
        expires_at: str | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO store_credits (return_id, customer_id, amount_paisa, redeemed_paisa, status, expires_at)
            VALUES (?, ?, ?, 0, 'ACTIVE', ?);
            """,
            (return_id, customer_id, int(amount_paisa), expires_at),
        )
        return int(cur.lastrowid)

    def list_sale_returns(self, conn: sqlite3.Connection, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT sr.*, s.invoice_no, c.name AS customer_name
            FROM sale_returns sr
            JOIN sales s ON s.id = sr.sale_id
            LEFT JOIN customers c ON c.id = s.customer_id
            ORDER BY sr.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Quotations (T55, T56) ---
    def create_quotation(
        self,
        conn: sqlite3.Connection,
        *,
        customer_id: int | None,
        valid_until: str,
        terms_note: str,
        lines: list[dict[str, Any]],
        created_by: int | None,
        prefix: str = "QT-",
    ) -> tuple[int, str]:
        quote_no = self._allocate_doc_no(conn, "QUOTE", prefix)
        cur = conn.execute(
            """
            INSERT INTO quotations (quote_no, customer_id, valid_until, status, terms_note, created_by)
            VALUES (?, ?, ?, 'DRAFT', ?, ?);
            """,
            (quote_no, customer_id, valid_until, terms_note.strip(), created_by),
        )
        qid = int(cur.lastrowid)
        for ln in lines:
            conn.execute(
                """
                INSERT INTO quotation_lines (quotation_id, variant_id, qty_milli, unit_id, proposed_rate_paisa, discount_paisa)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    qid,
                    int(ln["variant_id"]),
                    int(ln["qty_milli"]),
                    int(ln["unit_id"]),
                    int(ln["proposed_rate_paisa"]),
                    int(ln.get("discount_paisa") or 0),
                ),
            )
        return qid, quote_no

    def get_quotation(self, conn: sqlite3.Connection, quotation_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT q.*, c.name AS customer_name
            FROM quotations q LEFT JOIN customers c ON c.id = q.customer_id
            WHERE q.id = ?;
            """,
            (quotation_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        lines = conn.execute(
            """
            SELECT ql.*, v.sku, p.name_en, v.min_price_paisa,
                   u.code AS unit_code, u.is_continuous, tp.tax_rate_bps AS rate_bps, tp.mode AS tax_mode
            FROM quotation_lines ql
            JOIN variants v ON v.id = ql.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = ql.unit_id
            LEFT JOIN tax_profiles tp ON tp.id = p.tax_profile_id
            WHERE ql.quotation_id = ?
            ORDER BY ql.id ASC;
            """,
            (quotation_id,),
        ).fetchall()
        d["lines"] = [dict(r) for r in lines]
        return d

    def list_quotations(self, conn: sqlite3.Connection, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT q.*, c.name AS customer_name
            FROM quotations q LEFT JOIN customers c ON c.id = q.customer_id
            ORDER BY q.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Advance Sales Orders (T57, T58) ---
    def create_sales_order(
        self,
        conn: sqlite3.Connection,
        *,
        customer_id: int,
        promised_date: str | None,
        reserve_stock: bool,
        deposit_paisa: int,
        lines: list[dict[str, Any]],
        created_by: int | None,
    ) -> tuple[int, str]:
        order_no = self._allocate_doc_no(conn, "ORDER", "SO-")
        cur = conn.execute(
            """
            INSERT INTO sales_orders (order_no, customer_id, promised_date, reserve_stock, deposit_paisa, status, created_by)
            VALUES (?, ?, ?, ?, ?, 'BOOKED', ?);
            """,
            (order_no, customer_id, promised_date, 1 if reserve_stock else 0, int(deposit_paisa), created_by),
        )
        oid = int(cur.lastrowid)
        for ln in lines:
            conn.execute(
                "INSERT INTO sales_order_lines (order_id, variant_id, qty_milli, agreed_rate_paisa) VALUES (?, ?, ?, ?);",
                (oid, int(ln["variant_id"]), int(ln["qty_milli"]), int(ln["agreed_rate_paisa"])),
            )
        return oid, order_no

    def get_sales_order(self, conn: sqlite3.Connection, order_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT so.*, c.name AS customer_name, c.phone AS customer_phone
            FROM sales_orders so JOIN customers c ON c.id = so.customer_id
            WHERE so.id = ?;
            """,
            (order_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        lines = conn.execute(
            """
            SELECT sol.*, v.sku, p.name_en, p.base_unit_id, p.track_stock, u.code AS unit_code, u.is_continuous
            FROM sales_order_lines sol
            JOIN variants v ON v.id = sol.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = p.base_unit_id
            WHERE sol.order_id = ?
            ORDER BY sol.id ASC;
            """,
            (order_id,),
        ).fetchall()
        d["lines"] = [dict(r) for r in lines]
        return d

    def list_sales_orders(self, conn: sqlite3.Connection, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT so.*, c.name AS customer_name
            FROM sales_orders so JOIN customers c ON c.id = so.customer_id
            ORDER BY so.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Stitching / Tailoring Work Orders (T59, T60) ---
    def create_stitching_order(
        self,
        conn: sqlite3.Connection,
        *,
        customer_id: int,
        measurement_profile_id: int | None,
        tailor_user_id: int | None,
        due_date: str | None,
        status: str,
        labour_charge_paisa: int,
        advance_paid_paisa: int,
        lines: list[dict[str, Any]],
    ) -> tuple[int, str]:
        job_no = self._allocate_doc_no(conn, "STCH", "STCH-")
        cur = conn.execute(
            """
            INSERT INTO stitching_orders (
                job_no, customer_id, measurement_profile_id, tailor_user_id,
                due_date, status, labour_charge_paisa, advance_paid_paisa
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                job_no,
                customer_id,
                measurement_profile_id,
                tailor_user_id,
                due_date,
                status,
                int(labour_charge_paisa),
                int(advance_paid_paisa),
            ),
        )
        sid = int(cur.lastrowid)
        for ln in lines:
            conn.execute(
                """
                INSERT INTO stitching_order_lines (order_id, line_kind, variant_id, qty_milli, rate_paisa)
                VALUES (?, ?, ?, ?, ?);
                """,
                (
                    sid,
                    ln["line_kind"],
                    ln.get("variant_id"),
                    int(ln.get("qty_milli") or 0),
                    int(ln.get("rate_paisa") or 0),
                ),
            )
        return sid, job_no

    def get_stitching_order(self, conn: sqlite3.Connection, order_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT st.*, c.name AS customer_name, u.full_name AS tailor_name
            FROM stitching_orders st
            JOIN customers c ON c.id = st.customer_id
            LEFT JOIN users u ON u.id = st.tailor_user_id
            WHERE st.id = ?;
            """,
            (order_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        lines = conn.execute(
            """
            SELECT stl.*, v.sku, p.name_en, u.code AS unit_code
            FROM stitching_order_lines stl
            LEFT JOIN variants v ON v.id = stl.variant_id
            LEFT JOIN products p ON p.id = v.product_id
            LEFT JOIN units u ON u.id = p.base_unit_id
            WHERE stl.order_id = ?
            ORDER BY stl.id ASC;
            """,
            (order_id,),
        ).fetchall()
        d["lines"] = [dict(r) for r in lines]
        return d

    def list_stitching_orders(self, conn: sqlite3.Connection, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT st.*, c.name AS customer_name, u.full_name AS tailor_name
            FROM stitching_orders st
            JOIN customers c ON c.id = st.customer_id
            LEFT JOIN users u ON u.id = st.tailor_user_id
            ORDER BY st.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Deliveries & COD Dispatch (T61, T62) ---
    def create_delivery(
        self,
        conn: sqlite3.Connection,
        *,
        sale_id: int,
        recipient_name: str,
        recipient_phone: str,
        address: str,
        courier: str,
        tracking_ref: str,
        cod_amount_paisa: int,
        actor_id: int | None,
    ) -> tuple[int, str]:
        delivery_no = self._allocate_doc_no(conn, "DELIV", "DEL-")
        cur = conn.execute(
            """
            INSERT INTO deliveries (
                delivery_no, sale_id, recipient_name, recipient_phone, address,
                courier, tracking_ref, cod_amount_paisa, cod_reconciled, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'PENDING');
            """,
            (
                delivery_no,
                sale_id,
                recipient_name.strip(),
                recipient_phone.strip(),
                address.strip(),
                courier.strip(),
                tracking_ref.strip(),
                int(cod_amount_paisa),
            ),
        )
        did = int(cur.lastrowid)
        self.append_delivery_event(conn, delivery_id=did, event_type="PENDING", note="Dispatch created", actor_id=actor_id)
        return did, delivery_no

    def append_delivery_event(
        self, conn: sqlite3.Connection, *, delivery_id: int, event_type: str, note: str, actor_id: int | None
    ) -> int:
        cur = conn.execute(
            "INSERT INTO delivery_events (delivery_id, event_type, note, actor_id) VALUES (?, ?, ?, ?);",
            (delivery_id, event_type, note.strip(), actor_id),
        )
        return int(cur.lastrowid)

    def get_delivery(self, conn: sqlite3.Connection, delivery_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT d.*, s.invoice_no
            FROM deliveries d JOIN sales s ON s.id = d.sale_id
            WHERE d.id = ?;
            """,
            (delivery_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        events = conn.execute(
            "SELECT * FROM delivery_events WHERE delivery_id = ? ORDER BY id ASC;",
            (delivery_id,),
        ).fetchall()
        d["events"] = [dict(e) for e in events]
        return d

    def list_deliveries(self, conn: sqlite3.Connection, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT d.*, s.invoice_no
            FROM deliveries d JOIN sales s ON s.id = d.sale_id
            ORDER BY d.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
