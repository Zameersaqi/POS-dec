"""Parameterized repository for T48-T53, T65, T37, T39 sales, payments, shifts, store credits, and khata balances."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.config.errors import PaymentError, ValidationError


class SalesRepository:
    """Data access layer for posted sales, split tenders, store credits, and cash drawer entries."""

    # --- Payment Methods (T53) ---
    def list_payment_methods(self, conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict[str, Any]]:
        where = "WHERE is_active = 1" if active_only else ""
        rows = conn.execute(f"SELECT * FROM payment_methods {where} ORDER BY id ASC;").fetchall()
        return [dict(r) for r in rows]

    def get_payment_method_by_code(self, conn: sqlite3.Connection, code: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM payment_methods WHERE upper(code) = upper(?);", (code.strip(),)
        ).fetchone()
        if row is None:
            raise PaymentError(f"Unknown payment method '{code}'.")
        if int(row["is_active"]) != 1:
            raise PaymentError(f"Payment method '{code}' is inactive.")
        return dict(row)

    # --- Customers, Khata & Store Credits (T37, T65) ---
    def get_customer(self, conn: sqlite3.Connection, customer_id: int) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM customers WHERE id = ?;", (customer_id,)).fetchone()
        if row is None:
            raise ValidationError(f"Customer #{customer_id} not found.")
        return dict(row)

    def get_customer_receivable_paisa(self, conn: sqlite3.Connection, customer_id: int) -> int:
        cust = self.get_customer(conn, customer_id)
        opening = int(cust["opening_receivable_paisa"])
        sales_bal = int(
            conn.execute(
                "SELECT COALESCE(SUM(balance_paisa), 0) FROM sales WHERE customer_id = ? AND status = 'POSTED';",
                (customer_id,),
            ).fetchone()[0]
        )
        paid = int(
            conn.execute(
                "SELECT COALESCE(SUM(amount_paisa), 0) FROM customer_payments WHERE customer_id = ?;",
                (customer_id,),
            ).fetchone()[0]
        )
        return max(0, opening + sales_bal - paid)

    def get_overdue_invoice_count(
        self, conn: sqlite3.Connection, customer_id: int, *, payment_terms_days: int
    ) -> int:
        if payment_terms_days <= 0:
            # Immediate-due account: any unpaid posted balance beyond 0 days counts when terms=0?
            # Check invoices strictly older than payment_terms_days using SQLite datetime arithmetic
            row = conn.execute(
                """
                SELECT COUNT(*)
                FROM sales s
                LEFT JOIN (
                    SELECT sale_id, SUM(amount_paisa) AS alloc_paisa
                    FROM payment_allocations
                    GROUP BY sale_id
                ) pa ON pa.sale_id = s.id
                WHERE s.customer_id = ?
                  AND s.status = 'POSTED'
                  AND (s.balance_paisa - COALESCE(pa.alloc_paisa, 0)) > 0
                  AND julianday('now') - julianday(s.posted_at) > 0.0001;
                """,
                (customer_id,),
            ).fetchone()
            return int(row[0])

        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM sales s
            LEFT JOIN (
                SELECT sale_id, SUM(amount_paisa) AS alloc_paisa
                FROM payment_allocations
                GROUP BY sale_id
            ) pa ON pa.sale_id = s.id
            WHERE s.customer_id = ?
              AND s.status = 'POSTED'
              AND (s.balance_paisa - COALESCE(pa.alloc_paisa, 0)) > 0
              AND julianday('now') - julianday(s.posted_at) > ?;
            """,
            (customer_id, int(payment_terms_days)),
        ).fetchone()
        return int(row[0])

    def get_available_store_credit_paisa(self, conn: sqlite3.Connection, customer_id: int) -> int:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(amount_paisa - redeemed_paisa), 0)
            FROM store_credits
            WHERE customer_id = ?
              AND status = 'ACTIVE'
              AND (expires_at IS NULL OR expires_at >= strftime('%Y-%m-%dT%H:%M:%SZ','now'));
            """,
            (customer_id,),
        ).fetchone()
        return int(row[0])

    def redeem_store_credit_fifo(
        self, conn: sqlite3.Connection, *, customer_id: int, amount_paisa: int
    ) -> None:
        avail = self.get_available_store_credit_paisa(conn, customer_id)
        if avail < amount_paisa:
            raise PaymentError(
                f"Insufficient active store credit: available {avail / 100:.2f}, requested {amount_paisa / 100:.2f}."
            )
        remaining = int(amount_paisa)
        rows = conn.execute(
            """
            SELECT id, amount_paisa, redeemed_paisa
            FROM store_credits
            WHERE customer_id = ?
              AND status = 'ACTIVE'
              AND (expires_at IS NULL OR expires_at >= strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            ORDER BY id ASC;
            """,
            (customer_id,),
        ).fetchall()
        for r in rows:
            if remaining <= 0:
                break
            sc_id = int(r["id"])
            sc_avail = int(r["amount_paisa"]) - int(r["redeemed_paisa"])
            take = min(remaining, sc_avail)
            new_redeemed = int(r["redeemed_paisa"]) + take
            new_status = "REDEEMED" if new_redeemed >= int(r["amount_paisa"]) else "ACTIVE"
            conn.execute(
                "UPDATE store_credits SET redeemed_paisa = ?, status = ? WHERE id = ?;",
                (new_redeemed, new_status, sc_id),
            )
            remaining -= take

    # --- Cash Sessions & Movements (T51, T52) ---
    def get_open_shift_for_workstation(
        self, conn: sqlite3.Connection, workstation_id: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM cash_sessions WHERE workstation_id = ? AND status = 'OPEN';",
            (workstation_id,),
        ).fetchone()
        return dict(row) if row else None

    def append_cash_movement(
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

    # --- Sales, Lines & Payments (T48, T49, T50) ---
    def find_sale_by_idempotency_key(
        self, conn: sqlite3.Connection, idempotency_key: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM sales WHERE idempotency_key = ?;",
            (idempotency_key,),
        ).fetchone()
        return dict(row) if row else None

    def allocate_invoice_no(self, conn: sqlite3.Connection) -> str:
        row = conn.execute(
            """
            UPDATE document_sequences
            SET next_val = next_val + 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE doc_type = 'INVOICE'
            RETURNING prefix, next_val - 1;
            """
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO document_sequences (doc_type, prefix, next_val) VALUES ('INVOICE', 'INV-', 1002);"
            )
            return "INV-1001"
        return f"{row[0]}{row[1]}"

    def insert_sale(
        self,
        conn: sqlite3.Connection,
        *,
        invoice_no: str,
        idempotency_key: str,
        customer_id: int | None,
        price_tier: str,
        subtotal_paisa: int,
        line_disc_paisa: int,
        order_disc_paisa: int,
        tax_paisa: int,
        grand_total_paisa: int,
        paid_paisa: int,
        balance_paisa: int,
        shift_id: int | None,
        workstation_id: str,
        cashier_id: int,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO sales (
                invoice_no, idempotency_key, customer_id, price_tier,
                subtotal_paisa, line_disc_paisa, order_disc_paisa, tax_paisa,
                grand_total_paisa, paid_paisa, balance_paisa, status,
                shift_id, workstation_id, cashier_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'POSTED', ?, ?, ?);
            """,
            (
                invoice_no,
                idempotency_key,
                customer_id,
                price_tier,
                int(subtotal_paisa),
                int(line_disc_paisa),
                int(order_disc_paisa),
                int(tax_paisa),
                int(grand_total_paisa),
                int(paid_paisa),
                int(balance_paisa),
                shift_id,
                workstation_id,
                cashier_id,
            ),
        )
        return int(cur.lastrowid)

    def insert_sale_line(
        self,
        conn: sqlite3.Connection,
        *,
        sale_id: int,
        line_no: int,
        variant_id: int,
        roll_id: int | None,
        qty_milli: int,
        unit_id: int,
        unit_rate_paisa: int,
        line_disc_paisa: int,
        order_disc_alloc_paisa: int,
        tax_rate_snapshot_bps: int,
        tax_paisa: int,
        line_total_paisa: int,
        cost_snapshot_paisa: int,
        price_override: bool,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO sale_lines (
                sale_id, line_no, variant_id, roll_id, qty_milli, unit_id,
                unit_rate_paisa, line_disc_paisa, order_disc_alloc_paisa,
                tax_rate_snapshot_bps, tax_paisa, line_total_paisa,
                cost_snapshot_paisa, price_override
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                sale_id,
                line_no,
                variant_id,
                roll_id,
                int(qty_milli),
                unit_id,
                int(unit_rate_paisa),
                int(line_disc_paisa),
                int(order_disc_alloc_paisa),
                int(tax_rate_snapshot_bps),
                int(tax_paisa),
                int(line_total_paisa),
                int(cost_snapshot_paisa),
                1 if price_override else 0,
            ),
        )
        return int(cur.lastrowid)

    def insert_sale_payment(
        self,
        conn: sqlite3.Connection,
        *,
        sale_id: int,
        payment_method_id: int,
        amount_paisa: int,
        reference_no: str = "",
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO sale_payments (sale_id, payment_method_id, amount_paisa, reference_no)
            VALUES (?, ?, ?, ?);
            """,
            (sale_id, payment_method_id, int(amount_paisa), reference_no.strip()),
        )
        return int(cur.lastrowid)

    def get_sale(self, conn: sqlite3.Connection, sale_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT s.*, c.name AS customer_name, c.phone AS customer_phone,
                   u.username AS cashier_username, u.full_name AS cashier_name
            FROM sales s
            LEFT JOIN customers c ON c.id = s.customer_id
            LEFT JOIN users u ON u.id = s.cashier_id
            WHERE s.id = ?;
            """,
            (sale_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_sale_by_invoice_no(self, conn: sqlite3.Connection, invoice_no: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT id FROM sales WHERE invoice_no = ?;", (invoice_no.strip(),)).fetchone()
        return self.get_sale(conn, int(row["id"])) if row else None

    def get_sale_lines(self, conn: sqlite3.Connection, sale_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT sl.*, v.sku, p.name_en, p.name_urdu, p.short_name, p.item_type,
                   p.track_stock, p.base_unit_id, p.id AS product_id,
                   v.attribute_signature, u.code AS unit_code, fr.roll_code
            FROM sale_lines sl
            JOIN variants v ON v.id = sl.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = sl.unit_id
            LEFT JOIN fabric_rolls fr ON fr.id = sl.roll_id
            WHERE sl.sale_id = ?
            ORDER BY sl.line_no ASC;
            """,
            (sale_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_sale_payments(self, conn: sqlite3.Connection, sale_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT sp.*, pm.code AS method_code, pm.name AS method_name, pm.affects_cash_drawer
            FROM sale_payments sp
            JOIN payment_methods pm ON pm.id = sp.payment_method_id
            WHERE sp.sale_id = ?
            ORDER BY sp.id ASC;
            """,
            (sale_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_sales(
        self, conn: sqlite3.Connection, *, query: str = "", limit: int = 200
    ) -> list[dict[str, Any]]:
        q = query.strip()
        if q:
            like = f"%{q}%"
            rows = conn.execute(
                """
                SELECT s.*, c.name AS customer_name, u.username AS cashier_username
                FROM sales s
                LEFT JOIN customers c ON c.id = s.customer_id
                LEFT JOIN users u ON u.id = s.cashier_id
                WHERE s.invoice_no LIKE ? OR c.name LIKE ? OR c.phone LIKE ?
                ORDER BY s.id DESC
                LIMIT ?;
                """,
                (like, like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT s.*, c.name AS customer_name, u.username AS cashier_username
                FROM sales s
                LEFT JOIN customers c ON c.id = s.customer_id
                LEFT JOIN users u ON u.id = s.cashier_id
                ORDER BY s.id DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def append_loyalty_points(
        self, conn: sqlite3.Connection, *, customer_id: int, sale_id: int, points_delta: int, reason: str
    ) -> None:
        if points_delta == 0:
            return
        conn.execute(
            """
            INSERT INTO loyalty_ledger (customer_id, sale_id, points_delta, reason)
            VALUES (?, ?, ?, ?);
            """,
            (customer_id, sale_id, int(points_delta), reason),
        )
