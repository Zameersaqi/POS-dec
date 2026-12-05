"""Parameterized repository for T37 customers, T38 measurements, T65 store credits, T66-67 khata receipts."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.config.errors import PaymentError, ValidationError


class PartyRepository:
    """Data access layer for customers, Khata receivables, measurements, and store credits."""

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

    def create_customer(
        self,
        conn: sqlite3.Connection,
        *,
        name: str,
        urdu_name: str = "",
        phone: str = "",
        alternate_phone: str = "",
        address: str = "",
        city: str = "",
        price_list_id: int | None = None,
        credit_limit_paisa: int = 0,
        payment_terms_days: int = 0,
        opening_receivable_paisa: int = 0,
        block_overdue_credit: bool = True,
    ) -> int:
        if not name.strip():
            raise ValidationError("Customer name is required.")
        cur = conn.execute(
            """
            INSERT INTO customers (
                name, urdu_name, phone, alternate_phone, address, city,
                price_list_id, credit_limit_paisa, payment_terms_days,
                opening_receivable_paisa, is_walkin, block_overdue_credit, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 1);
            """,
            (
                name.strip(),
                urdu_name.strip(),
                phone.strip(),
                alternate_phone.strip(),
                address.strip(),
                city.strip(),
                price_list_id,
                int(credit_limit_paisa),
                int(payment_terms_days),
                int(opening_receivable_paisa),
                1 if block_overdue_credit else 0,
            ),
        )
        return int(cur.lastrowid)

    def update_customer(
        self,
        conn: sqlite3.Connection,
        customer_id: int,
        *,
        name: str,
        urdu_name: str = "",
        phone: str = "",
        alternate_phone: str = "",
        address: str = "",
        city: str = "",
        price_list_id: int | None = None,
        credit_limit_paisa: int = 0,
        payment_terms_days: int = 0,
        block_overdue_credit: bool = True,
        is_active: bool = True,
    ) -> None:
        row = conn.execute("SELECT is_walkin FROM customers WHERE id = ?;", (customer_id,)).fetchone()
        if row is None:
            raise ValidationError("Customer not found.")
        if int(row["is_walkin"]) == 1 and not is_active:
            raise ValidationError("Built-in Walk-In Customer cannot be deactivated.")
        conn.execute(
            """
            UPDATE customers
            SET name = ?, urdu_name = ?, phone = ?, alternate_phone = ?, address = ?, city = ?,
                price_list_id = ?, credit_limit_paisa = ?, payment_terms_days = ?,
                block_overdue_credit = ?, is_active = ?
            WHERE id = ?;
            """,
            (
                name.strip(),
                urdu_name.strip(),
                phone.strip(),
                alternate_phone.strip(),
                address.strip(),
                city.strip(),
                price_list_id,
                int(credit_limit_paisa),
                int(payment_terms_days),
                1 if block_overdue_credit else 0,
                1 if is_active else 0,
                customer_id,
            ),
        )

    def get_customer(self, conn: sqlite3.Connection, customer_id: int) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM customers WHERE id = ?;", (customer_id,)).fetchone()
        if row is None:
            raise ValidationError(f"Customer #{customer_id} not found.")
        d = dict(row)
        d["receivable_paisa"] = self.get_receivable_paisa(conn, customer_id)
        d["loyalty_points"] = self.get_loyalty_balance(conn, customer_id)
        return d

    def get_receivable_paisa(self, conn: sqlite3.Connection, customer_id: int) -> int:
        cust = conn.execute("SELECT opening_receivable_paisa FROM customers WHERE id = ?;", (customer_id,)).fetchone()
        opening = int(cust["opening_receivable_paisa"]) if cust else 0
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

    def get_loyalty_balance(self, conn: sqlite3.Connection, customer_id: int) -> int:
        row = conn.execute(
            "SELECT COALESCE(SUM(points_delta), 0) FROM loyalty_ledger WHERE customer_id = ?;",
            (customer_id,),
        ).fetchone()
        return int(row[0]) if row else 0

    def list_customers(
        self, conn: sqlite3.Connection, *, query: str = "", active_only: bool = True
    ) -> list[dict[str, Any]]:
        clauses = ["is_active = 1"] if active_only else []
        params: list[Any] = []
        if query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(name LIKE ? OR phone LIKE ? OR city LIKE ?)")
            params.extend([like, like, like])
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM customers {where_sql} ORDER BY is_walkin DESC, name ASC;",
            params,
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["receivable_paisa"] = self.get_receivable_paisa(conn, int(d["id"]))
            out.append(d)
        return out

    # --- Versioned Customer Measurements (T38) ---
    def add_measurement_profile(
        self,
        conn: sqlite3.Connection,
        *,
        customer_id: int,
        template_type: str,
        measurements: dict[str, Any],
        stitching_order_id: int | None = None,
        created_by: int | None = None,
    ) -> tuple[int, int]:
        max_ver = conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM customer_measurements WHERE customer_id = ? AND template_type = ?;",
            (customer_id, template_type),
        ).fetchone()[0]
        version = int(max_ver) + 1
        cur = conn.execute(
            """
            INSERT INTO customer_measurements (
                customer_id, template_type, profile_json, version, stitching_order_id, created_by
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            (customer_id, template_type, json.dumps(measurements), version, stitching_order_id, created_by),
        )
        return int(cur.lastrowid), version

    def list_measurements(self, conn: sqlite3.Connection, customer_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM customer_measurements WHERE customer_id = ? ORDER BY id DESC;",
            (customer_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["measurements"] = json.loads(d["profile_json"])
            out.append(d)
        return out

    # --- Khata Customer Receipts & Allocations (T66, T67) ---
    def record_customer_payment(
        self,
        conn: sqlite3.Connection,
        *,
        customer_id: int,
        pay_date: str,
        amount_paisa: int,
        source: str,
        reference_no: str = "",
        created_by: int | None = None,
    ) -> tuple[int, str]:
        if amount_paisa <= 0:
            raise PaymentError("Receipt amount must be greater than zero.")
        receipt_no = self._allocate_doc_no(conn, "RCP", "RCP-")
        cur = conn.execute(
            """
            INSERT INTO customer_payments (receipt_no, customer_id, pay_date, amount_paisa, source, reference_no, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (receipt_no, customer_id, pay_date, int(amount_paisa), source, reference_no.strip(), created_by),
        )
        pay_id = int(cur.lastrowid)

        # Allocate FIFO across unpaid POSTED invoices
        remaining = int(amount_paisa)
        open_sales = conn.execute(
            """
            SELECT s.id, s.balance_paisa, COALESCE(SUM(pa.amount_paisa), 0) AS alloc_paisa
            FROM sales s
            LEFT JOIN payment_allocations pa ON pa.sale_id = s.id
            WHERE s.customer_id = ? AND s.status = 'POSTED' AND s.balance_paisa > 0
            GROUP BY s.id
            HAVING (s.balance_paisa - alloc_paisa) > 0
            ORDER BY s.id ASC;
            """,
            (customer_id,),
        ).fetchall()
        for row in open_sales:
            if remaining <= 0:
                break
            due = int(row["balance_paisa"]) - int(row["alloc_paisa"])
            take = min(remaining, due)
            conn.execute(
                "INSERT INTO payment_allocations (customer_payment_id, sale_id, amount_paisa) VALUES (?, ?, ?);",
                (pay_id, int(row["id"]), take),
            )
            remaining -= take
        return pay_id, receipt_no

    def list_customer_payments(self, conn: sqlite3.Connection, customer_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM customer_payments WHERE customer_id = ? ORDER BY id DESC;",
            (customer_id,),
        ).fetchall()
        return [dict(r) for r in rows]
