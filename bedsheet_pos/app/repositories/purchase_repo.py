"""Parameterized repository for T40-T47, T68, T69 Suppliers, POs, GRNs, Bills, Payments & Purchase Returns."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.config.errors import ValidationError


class PurchaseRepository:
    """Data access layer for procurement, supplier accounts, GRNs, bills, and purchase returns."""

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

    # --- Suppliers (T40) ---
    def create_supplier(
        self,
        conn: sqlite3.Connection,
        *,
        name: str,
        contact_person: str = "",
        phone: str = "",
        address: str = "",
        ntn_number: str = "",
        strn_number: str = "",
        payment_terms_days: int = 0,
        opening_payable_paisa: int = 0,
        notes: str = "",
    ) -> int:
        if not name.strip():
            raise ValidationError("Supplier name is required.")
        cur = conn.execute(
            """
            INSERT INTO suppliers (
                name, contact_person, phone, address, ntn_number, strn_number,
                payment_terms_days, opening_payable_paisa, notes, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1);
            """,
            (
                name.strip(),
                contact_person.strip(),
                phone.strip(),
                address.strip(),
                ntn_number.strip(),
                strn_number.strip(),
                int(payment_terms_days),
                int(opening_payable_paisa),
                notes.strip(),
            ),
        )
        return int(cur.lastrowid)

    def update_supplier(
        self,
        conn: sqlite3.Connection,
        supplier_id: int,
        *,
        name: str,
        contact_person: str = "",
        phone: str = "",
        address: str = "",
        ntn_number: str = "",
        strn_number: str = "",
        payment_terms_days: int = 0,
        notes: str = "",
        is_active: bool = True,
    ) -> None:
        conn.execute(
            """
            UPDATE suppliers
            SET name = ?, contact_person = ?, phone = ?, address = ?,
                ntn_number = ?, strn_number = ?, payment_terms_days = ?, notes = ?, is_active = ?
            WHERE id = ?;
            """,
            (
                name.strip(),
                contact_person.strip(),
                phone.strip(),
                address.strip(),
                ntn_number.strip(),
                strn_number.strip(),
                int(payment_terms_days),
                notes.strip(),
                1 if is_active else 0,
                supplier_id,
            ),
        )

    def get_supplier(self, conn: sqlite3.Connection, supplier_id: int) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM suppliers WHERE id = ?;", (supplier_id,)).fetchone()
        if row is None:
            raise ValidationError(f"Supplier #{supplier_id} not found.")
        return dict(row)

    def list_suppliers(
        self, conn: sqlite3.Connection, *, query: str = "", active_only: bool = True
    ) -> list[dict[str, Any]]:
        clauses = ["is_active = 1"] if active_only else []
        params: list[Any] = []
        if query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(name LIKE ? OR phone LIKE ? OR contact_person LIKE ?)")
            params.extend([like, like, like])
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = conn.execute(f"SELECT * FROM suppliers {where_sql} ORDER BY name ASC;", params).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["payable_paisa"] = self.get_supplier_payable_paisa(conn, int(d["id"]))
            result.append(d)
        return result

    def get_supplier_payable_paisa(self, conn: sqlite3.Connection, supplier_id: int) -> int:
        sup = self.get_supplier(conn, supplier_id)
        opening = int(sup["opening_payable_paisa"])
        billed = int(
            conn.execute(
                "SELECT COALESCE(SUM(total_paisa), 0) FROM purchase_invoices WHERE supplier_id = ? AND status = 'POSTED';",
                (supplier_id,),
            ).fetchone()[0]
        )
        paid = int(
            conn.execute(
                "SELECT COALESCE(SUM(amount_paisa), 0) FROM supplier_payments WHERE supplier_id = ?;",
                (supplier_id,),
            ).fetchone()[0]
        )
        debit_notes = int(
            conn.execute(
                """
                SELECT COALESCE(SUM((prl.qty_milli * prl.unit_cost_paisa) / 1000), 0)
                FROM purchase_returns pr
                JOIN purchase_return_lines prl ON prl.return_id = pr.id
                WHERE pr.supplier_id = ? AND pr.settlement_mode = 'DEBIT_NOTE';
                """,
                (supplier_id,),
            ).fetchone()[0]
        )
        return max(0, opening + billed - paid - debit_notes)

    # --- Purchase Orders (T41, T42) ---
    def create_purchase_order(
        self,
        conn: sqlite3.Connection,
        *,
        supplier_id: int,
        order_date: str,
        expected_date: str | None,
        lines: list[dict[str, Any]],
        status: str = "DRAFT",
        created_by: int | None = None,
    ) -> tuple[int, str]:
        po_no = self._allocate_doc_no(conn, "PO", "PO-")
        cur = conn.execute(
            """
            INSERT INTO purchases (po_no, supplier_id, order_date, expected_date, status, created_by)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (po_no, supplier_id, order_date, expected_date, status, created_by),
        )
        po_id = int(cur.lastrowid)
        for ln in lines:
            conn.execute(
                """
                INSERT INTO purchase_lines (purchase_id, variant_id, ordered_qty_milli, received_qty_milli, expected_unit_cost_paisa, tax_profile_id)
                VALUES (?, ?, ?, 0, ?, ?);
                """,
                (
                    po_id,
                    int(ln["variant_id"]),
                    int(ln["ordered_qty_milli"]),
                    int(ln.get("expected_unit_cost_paisa") or 0),
                    ln.get("tax_profile_id"),
                ),
            )
        return po_id, po_no

    def get_purchase_order(self, conn: sqlite3.Connection, purchase_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT po.*, s.name AS supplier_name
            FROM purchases po JOIN suppliers s ON s.id = po.supplier_id
            WHERE po.id = ?;
            """,
            (purchase_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["lines"] = self.get_purchase_lines(conn, purchase_id)
        return d

    def get_purchase_lines(self, conn: sqlite3.Connection, purchase_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT pl.*, v.sku, p.name_en, p.item_type, u.code AS unit_code
            FROM purchase_lines pl
            JOIN variants v ON v.id = pl.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = p.base_unit_id
            WHERE pl.purchase_id = ?
            ORDER BY pl.id ASC;
            """,
            (purchase_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_purchase_orders(self, conn: sqlite3.Connection, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT po.*, s.name AS supplier_name
            FROM purchases po JOIN suppliers s ON s.id = po.supplier_id
            ORDER BY po.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Goods Receipts (T43, T44) ---
    def create_grn_header(
        self,
        conn: sqlite3.Connection,
        *,
        purchase_id: int | None,
        supplier_id: int,
        received_date: str,
        created_by: int | None,
    ) -> tuple[int, str]:
        grn_no = self._allocate_doc_no(conn, "GRN", "GRN-")
        cur = conn.execute(
            """
            INSERT INTO goods_receipts (grn_no, purchase_id, supplier_id, received_date, created_by)
            VALUES (?, ?, ?, ?, ?);
            """,
            (grn_no, purchase_id, supplier_id, received_date, created_by),
        )
        return int(cur.lastrowid), grn_no

    def insert_grn_line(
        self,
        conn: sqlite3.Connection,
        *,
        grn_id: int,
        purchase_line_id: int | None,
        variant_id: int,
        accepted_qty_milli: int,
        rejected_qty_milli: int,
        unit_cost_paisa: int,
        landed_extra_paisa: int,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO goods_receipt_lines (
                grn_id, purchase_line_id, variant_id, accepted_qty_milli,
                rejected_qty_milli, unit_cost_paisa, landed_extra_paisa
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (
                grn_id,
                purchase_line_id,
                variant_id,
                int(accepted_qty_milli),
                int(rejected_qty_milli),
                int(unit_cost_paisa),
                int(landed_extra_paisa),
            ),
        )
        return int(cur.lastrowid)

    def get_total_on_hand_across_locations(self, conn: sqlite3.Connection, variant_id: int) -> int:
        row = conn.execute(
            "SELECT COALESCE(SUM(on_hand_milli), 0) FROM stock_balances WHERE variant_id = ?;",
            (variant_id,),
        ).fetchone()
        return int(row[0]) if row else 0

    def list_grns(self, conn: sqlite3.Connection, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT g.*, s.name AS supplier_name, po.po_no
            FROM goods_receipts g
            JOIN suppliers s ON s.id = g.supplier_id
            LEFT JOIN purchases po ON po.id = g.purchase_id
            ORDER BY g.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_grn(self, conn: sqlite3.Connection, grn_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT g.*, s.name AS supplier_name, po.po_no
            FROM goods_receipts g
            JOIN suppliers s ON s.id = g.supplier_id
            LEFT JOIN purchases po ON po.id = g.purchase_id
            WHERE g.id = ?;
            """,
            (grn_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        lines = conn.execute(
            """
            SELECT gl.*, v.sku, p.name_en, p.item_type, u.code AS unit_code
            FROM goods_receipt_lines gl
            JOIN variants v ON v.id = gl.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = p.base_unit_id
            WHERE gl.grn_id = ?
            ORDER BY gl.id ASC;
            """,
            (grn_id,),
        ).fetchall()
        d["lines"] = [dict(r) for r in lines]
        return d

    # --- Supplier Bills (T45) & Payments (T46, T68) ---
    def insert_purchase_invoice(
        self,
        conn: sqlite3.Connection,
        *,
        supplier_id: int,
        supplier_bill_no: str,
        grn_id: int | None,
        bill_date: str,
        subtotal_paisa: int,
        tax_paisa: int,
        freight_paisa: int,
        loading_paisa: int,
        total_paisa: int,
    ) -> tuple[int, str]:
        pinv_no = self._allocate_doc_no(conn, "PINV", "PINV-")
        cur = conn.execute(
            """
            INSERT INTO purchase_invoices (
                pinv_no, supplier_id, supplier_bill_no, grn_id, bill_date,
                subtotal_paisa, tax_paisa, freight_paisa, loading_paisa, total_paisa, paid_paisa, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'POSTED');
            """,
            (
                pinv_no,
                supplier_id,
                supplier_bill_no.strip(),
                grn_id,
                bill_date,
                int(subtotal_paisa),
                int(tax_paisa),
                int(freight_paisa),
                int(loading_paisa),
                int(total_paisa),
            ),
        )
        return int(cur.lastrowid), pinv_no

    def list_purchase_invoices(
        self, conn: sqlite3.Connection, *, supplier_id: int | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        if supplier_id is not None:
            rows = conn.execute(
                """
                SELECT pi.*, s.name AS supplier_name
                FROM purchase_invoices pi JOIN suppliers s ON s.id = pi.supplier_id
                WHERE pi.supplier_id = ?
                ORDER BY pi.id DESC LIMIT ?;
                """,
                (supplier_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT pi.*, s.name AS supplier_name
                FROM purchase_invoices pi JOIN suppliers s ON s.id = pi.supplier_id
                ORDER BY pi.id DESC LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def insert_supplier_payment(
        self,
        conn: sqlite3.Connection,
        *,
        supplier_id: int,
        pay_date: str,
        amount_paisa: int,
        source: str,
        reference_no: str,
        created_by: int | None,
    ) -> tuple[int, str]:
        pay_no = self._allocate_doc_no(conn, "SPAY", "SPAY-")
        cur = conn.execute(
            """
            INSERT INTO supplier_payments (pay_no, supplier_id, pay_date, amount_paisa, source, reference_no, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (pay_no, supplier_id, pay_date, int(amount_paisa), source, reference_no.strip(), created_by),
        )
        return int(cur.lastrowid), pay_no

    def allocate_supplier_payment(
        self, conn: sqlite3.Connection, *, supplier_payment_id: int, supplier_id: int, amount_paisa: int
    ) -> None:
        remaining = int(amount_paisa)
        open_bills = conn.execute(
            """
            SELECT id, total_paisa, paid_paisa
            FROM purchase_invoices
            WHERE supplier_id = ? AND status = 'POSTED' AND paid_paisa < total_paisa
            ORDER BY id ASC;
            """,
            (supplier_id,),
        ).fetchall()
        for b in open_bills:
            if remaining <= 0:
                break
            due = int(b["total_paisa"]) - int(b["paid_paisa"])
            take = min(remaining, due)
            conn.execute(
                """
                INSERT INTO supplier_payment_allocations (supplier_payment_id, purchase_invoice_id, amount_paisa)
                VALUES (?, ?, ?);
                """,
                (supplier_payment_id, int(b["id"]), take),
            )
            conn.execute(
                "UPDATE purchase_invoices SET paid_paisa = paid_paisa + ? WHERE id = ?;",
                (take, int(b["id"])),
            )
            remaining -= take

    # --- Purchase Returns (T47, T69) ---
    def insert_purchase_return(
        self,
        conn: sqlite3.Connection,
        *,
        original_grn_id: int | None,
        original_pinv_id: int | None,
        supplier_id: int,
        return_date: str,
        settlement_mode: str,
        reason: str,
        created_by: int | None,
    ) -> tuple[int, str]:
        pr_no = self._allocate_doc_no(conn, "PR", "PR-")
        cur = conn.execute(
            """
            INSERT INTO purchase_returns (
                pr_no, original_grn_id, original_pinv_id, supplier_id,
                return_date, settlement_mode, reason, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                pr_no,
                original_grn_id,
                original_pinv_id,
                supplier_id,
                return_date,
                settlement_mode,
                reason.strip(),
                created_by,
            ),
        )
        return int(cur.lastrowid), pr_no

    def insert_purchase_return_line(
        self,
        conn: sqlite3.Connection,
        *,
        return_id: int,
        grn_line_id: int | None,
        variant_id: int,
        qty_milli: int,
        unit_cost_paisa: int,
        roll_id: int | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO purchase_return_lines (return_id, grn_line_id, variant_id, qty_milli, unit_cost_paisa, roll_id)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (return_id, grn_line_id, variant_id, int(qty_milli), int(unit_cost_paisa), roll_id),
        )
        return int(cur.lastrowid)
