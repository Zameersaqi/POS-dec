"""Reporting Hub (24 SQL Reports R01-R24), Dashboard KPIs (SCR-01), Profit RBAC Masking, & CSV/PDF/XLSX Export."""
from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable

from app.config.errors import PermissionDeniedError, ValidationError
from app.config.paths import AppPaths
from app.database.connection import DatabaseManager
from app.domain.money import format_money_pkr
from app.printing.dot_geometry import compute_dot_geometry
from app.printing.pdf_layer import write_pdf_file
from app.printing.templates import PrintBlock, PrintDocument
from app.services.auth_service import AuthService, SecurityContext
from app.services.settings_service import SettingsService


@dataclass(frozen=True)
class ReportDefinition:
    code: str
    title: str
    category: str
    columns: tuple[str, ...]
    money_columns: tuple[str, ...] = ()
    requires_profit_perm: bool = False


@dataclass
class ReportResult:
    code: str
    title: str
    category: str
    columns: list[str]
    rows: list[dict[str, Any]]
    money_columns: set[str]
    summary: dict[str, Any] = field(default_factory=dict)
    profit_masked: bool = False
    generated_at: str = ""
    date_from: str = ""
    date_to: str = ""


REPORT_CATALOG: tuple[ReportDefinition, ...] = (
    ReportDefinition("R01", "Daily Sales Summary", "Sales", ("sale_date", "invoice_count", "subtotal_paisa", "discount_paisa", "tax_paisa", "grand_total_paisa", "paid_paisa", "balance_paisa"), ("subtotal_paisa", "discount_paisa", "tax_paisa", "grand_total_paisa", "paid_paisa", "balance_paisa")),
    ReportDefinition("R02", "Itemized Sales", "Sales", ("posted_at", "invoice_no", "sku", "name_en", "qty", "unit_code", "unit_rate_paisa", "line_disc_paisa", "tax_paisa", "line_total_paisa"), ("unit_rate_paisa", "line_disc_paisa", "tax_paisa", "line_total_paisa")),
    ReportDefinition("R03", "Category Sales", "Sales", ("category_name", "invoice_count", "total_qty", "gross_paisa", "discount_paisa", "net_sales_paisa"), ("gross_paisa", "discount_paisa", "net_sales_paisa")),
    ReportDefinition("R04", "Margin & Profit Report", "Finance", ("sku", "name_en", "qty", "net_sales_paisa", "cogs_paisa", "gross_profit_paisa", "margin_pct"), ("net_sales_paisa", "cogs_paisa", "gross_profit_paisa"), requires_profit_perm=True),
    ReportDefinition("R05", "Tax Summary", "Finance", ("tax_rate_pct", "line_count", "tax_paisa", "sales_total_paisa"), ("tax_paisa", "sales_total_paisa")),
    ReportDefinition("R06", "Discount & Override Audit", "Audit", ("created_at", "action", "actor_name", "approver_name", "entity", "entity_id", "after_json")),
    ReportDefinition("R07", "Payment Tender Breakdown", "Finance", ("method_code", "method_name", "affects_drawer", "tx_count", "total_paisa"), ("total_paisa",)),
    ReportDefinition("R08", "Cash Shift Variance", "Cash", ("shift_id", "workstation_id", "opened_by_name", "opened_at", "closed_at", "opening_float_paisa", "expected_cash_paisa", "counted_paisa", "variance_paisa", "status", "approved_by_name"), ("opening_float_paisa", "expected_cash_paisa", "counted_paisa", "variance_paisa")),
    ReportDefinition("R09", "Expense Summary", "Cash", ("expense_no", "expense_date", "category_name", "source", "amount_paisa", "reference_no", "description", "created_by_name"), ("amount_paisa",)),
    ReportDefinition("R10", "Low Stock Alert", "Inventory", ("sku", "name_en", "location_code", "on_hand", "reserved", "available", "reorder_level", "deficit")),
    ReportDefinition("R11", "Stock Valuation @ WAC", "Inventory", ("sku", "name_en", "item_type", "on_hand", "unit_code", "wac_cost_paisa", "valuation_paisa"), ("wac_cost_paisa", "valuation_paisa")),
    ReportDefinition("R12", "Stock Movement Ledger", "Inventory", ("created_at", "sku", "name_en", "location_code", "qty_in", "qty_out", "source_type", "source_id", "unit_cost_snapshot_paisa", "actor_name"), ("unit_cost_snapshot_paisa",)),
    ReportDefinition("R13", "Fabric Rolls & Remnants Register", "Rolls & Bundles", ("roll_code", "sku", "name_en", "mill_lot", "unit_code", "original_length", "remaining_length", "status", "unit_cost_paisa"), ("unit_cost_paisa",)),
    ReportDefinition("R14", "Roll Waste Analysis", "Rolls & Bundles", ("created_at", "roll_code", "sku", "name_en", "waste_length", "reason", "actor_name")),
    ReportDefinition("R15", "Bundle Component Consumption", "Rolls & Bundles", ("component_sku", "component_name", "qty_consumed", "movement_count")),
    ReportDefinition("R16", "Supplier Purchase Summary", "Purchasing", ("supplier_name", "po_count", "grn_count", "billed_total_paisa", "paid_total_paisa", "payable_balance_paisa"), ("billed_total_paisa", "paid_total_paisa", "payable_balance_paisa")),
    ReportDefinition("R17", "Supplier Payables Aging", "Purchasing", ("supplier_name", "pinv_no", "supplier_bill_no", "bill_date", "total_paisa", "paid_paisa", "balance_paisa", "age_days", "aging_bucket"), ("total_paisa", "paid_paisa", "balance_paisa")),
    ReportDefinition("R18", "Customer Khata Receivables Aging", "Customers", ("customer_name", "phone", "opening_receivable_paisa", "credit_sales_balance_paisa", "total_paid_paisa", "net_receivable_paisa", "oldest_unpaid_date", "age_days", "aging_bucket"), ("opening_receivable_paisa", "credit_sales_balance_paisa", "total_paid_paisa", "net_receivable_paisa")),
    ReportDefinition("R19", "Returns & Quarantine Report", "Returns", ("return_no", "return_date", "invoice_no", "settlement_mode", "sku", "name_en", "qty", "disposition")),
    ReportDefinition("R20", "Store Credit Liability", "Returns", ("credit_id", "customer_name", "return_no", "amount_paisa", "redeemed_paisa", "remaining_paisa", "status", "expires_at"), ("amount_paisa", "redeemed_paisa", "remaining_paisa")),
    ReportDefinition("R21", "Quotation Conversion Funnel", "Orders", ("status", "quote_count", "estimated_value_paisa"), ("estimated_value_paisa",)),
    ReportDefinition("R22", "Advance Orders Backlog", "Orders", ("order_no", "customer_name", "promised_date", "reserve_stock", "order_total_paisa", "deposit_paisa", "balance_paisa", "status"), ("order_total_paisa", "deposit_paisa", "balance_paisa")),
    ReportDefinition("R23", "Stitching WIP & Tailor Workload", "Orders", ("job_no", "customer_name", "tailor_name", "due_date", "status", "labour_charge_paisa", "advance_paid_paisa", "balance_paisa"), ("labour_charge_paisa", "advance_paid_paisa", "balance_paisa")),
    ReportDefinition("R24", "COD Dispatch & Reconciliation", "Orders", ("delivery_no", "invoice_no", "recipient_name", "courier", "tracking_ref", "cod_amount_paisa", "cod_reconciled", "status"), ("cod_amount_paisa",)),
)

REPORT_DEF_BY_CODE: dict[str, ReportDefinition] = {d.code: d for d in REPORT_CATALOG}


def _fmt_qty(milli: int | None) -> str:
    if milli is None:
        return "0"
    d = (Decimal(int(milli)) / Decimal("1000")).normalize()
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


class ReportService:
    """Executes Dashboard KPIs and all 24 parameterized SQL reports with RBAC profit masking & multi-format export."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        *,
        paths: AppPaths | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.paths = paths

    def list_report_definitions(self, ctx: SecurityContext) -> list[ReportDefinition]:
        self.auth_service.require_permission(ctx, "reports.view")
        return list(REPORT_CATALOG)

    def _can_view_profit(self, ctx: SecurityContext) -> bool:
        if ctx.has_permission("reports.view_profit"):
            return True
        return not bool(self.settings_service.get("reports.hide_profit_by_default"))

    # =========================================================================
    # Dashboard Executive KPIs (SCR-01)
    # =========================================================================
    def get_dashboard_kpis(self, ctx: SecurityContext, *, workstation_id: str | None = None) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "dashboard.view")
        today_str = date.today().isoformat()
        profit_visible = self._can_view_profit(ctx)

        with self.db.read_only() as conn:
            sales_today = conn.execute(
                """
                SELECT COUNT(*) AS cnt,
                       COALESCE(SUM(grand_total_paisa), 0) AS total_paisa,
                       COALESCE(SUM(paid_paisa), 0) AS collected_paisa
                FROM sales
                WHERE status = 'POSTED' AND substr(posted_at, 1, 10) = ?;
                """,
                (today_str,),
            ).fetchone()

            cogs_row = conn.execute(
                """
                SELECT COALESCE(SUM(
                    CAST(ROUND((CAST(sl.cost_snapshot_paisa AS REAL) * sl.qty_milli) / 1000.0) AS INTEGER)
                ), 0) AS cogs_paisa,
                COALESCE(SUM(sl.line_total_paisa - sl.tax_paisa), 0) AS net_rev_ex_tax
                FROM sale_lines sl
                JOIN sales s ON s.id = sl.sale_id
                WHERE s.status = 'POSTED' AND substr(s.posted_at, 1, 10) = ?;
                """,
                (today_str,),
            ).fetchone()

            exp_today = conn.execute(
                "SELECT COALESCE(SUM(amount_paisa), 0) AS total_paisa FROM expenses WHERE expense_date = ?;",
                (today_str,),
            ).fetchone()

            low_stock_cnt = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM variants v
                    JOIN products p ON p.id = v.product_id
                    JOIN stock_locations sl ON sl.code = 'SELLABLE'
                    LEFT JOIN stock_balances sb ON sb.variant_id = v.id AND sb.location_id = sl.id
                    WHERE v.is_active = 1 AND p.is_active = 1 AND p.track_stock = 1
                      AND v.reorder_level_milli > 0
                      AND COALESCE(sb.on_hand_milli, 0) - COALESCE(sb.reserved_milli, 0) <= v.reorder_level_milli;
                    """
                ).fetchone()[0]
            )

            recv_row = conn.execute(
                """
                SELECT COALESCE(SUM(opening_receivable_paisa), 0)
                     + (SELECT COALESCE(SUM(balance_paisa), 0) FROM sales WHERE status = 'POSTED')
                     - (SELECT COALESCE(SUM(amount_paisa), 0) FROM customer_payments) AS net_recv
                FROM customers;
                """
            ).fetchone()

            pending_orders = int(
                conn.execute("SELECT COUNT(*) FROM sales_orders WHERE status = 'BOOKED';").fetchone()[0]
            )
            stitching_wip = int(
                conn.execute("SELECT COUNT(*) FROM stitching_orders WHERE status IN ('CONFIRMED','IN_PROGRESS','READY');").fetchone()[0]
            )
            cod_pending = int(
                conn.execute("SELECT COALESCE(SUM(cod_amount_paisa), 0) FROM deliveries WHERE status IN ('PENDING','DISPATCHED','DELIVERED') AND cod_reconciled = 0;").fetchone()[0]
            )

            open_shift_cash = 0
            open_shift_id = None
            if workstation_id:
                s_row = conn.execute(
                    "SELECT id, opening_float_paisa FROM cash_sessions WHERE workstation_id = ? AND status = 'OPEN';",
                    (workstation_id,),
                ).fetchone()
                if s_row is not None:
                    open_shift_id = int(s_row["id"])
                    mv = conn.execute(
                        """
                        SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount_paisa ELSE -amount_paisa END), 0)
                        FROM cash_movements WHERE session_id = ?;
                        """,
                        (open_shift_id,),
                    ).fetchone()[0]
                    open_shift_cash = int(s_row["opening_float_paisa"]) + int(mv)

            gross_profit = int(cogs_row["net_rev_ex_tax"]) - int(cogs_row["cogs_paisa"])
            return {
                "date": today_str,
                "sales_count_today": int(sales_today["cnt"]),
                "sales_total_today_paisa": int(sales_today["total_paisa"]),
                "collected_today_paisa": int(sales_today["collected_paisa"]),
                "expenses_today_paisa": int(exp_today["total_paisa"]),
                "low_stock_count": low_stock_cnt,
                "customer_receivables_paisa": max(0, int(recv_row["net_recv"])),
                "pending_advance_orders": pending_orders,
                "stitching_wip_count": stitching_wip,
                "unreconciled_cod_paisa": cod_pending,
                "open_shift_id": open_shift_id,
                "open_shift_expected_cash_paisa": open_shift_cash,
                "profit_visible": profit_visible,
                "gross_profit_today_paisa": gross_profit if profit_visible else None,
            }

    def get_dashboard_command_data(
        self,
        ctx: SecurityContext,
        *,
        date_from: str,
        date_to: str,
        workstation_id: str | None = None,
    ) -> dict[str, Any]:
        """Rich Command-Center payload for SCR-01 (period KPIs, Top-5 products, low-stock & low-meter roll alerts)."""
        self.auth_service.require_permission(ctx, "dashboard.view")
        d_from = date_from.strip()
        d_to = date_to.strip()
        profit_visible = self._can_view_profit(ctx)

        remnant_mtr_raw = str(self.settings_service.get("roll.remnant_threshold_mtr") or "1.500")
        try:
            remnant_thresh_milli = int((Decimal(remnant_mtr_raw) * Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        except Exception:
            remnant_thresh_milli = 1500

        with self.db.read_only() as conn:
            sales_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt,
                       COALESCE(SUM(grand_total_paisa), 0) AS total_paisa,
                       COALESCE(SUM(paid_paisa), 0) AS collected_paisa
                FROM sales
                WHERE status = 'POSTED' AND substr(posted_at, 1, 10) BETWEEN ? AND ?;
                """,
                (d_from, d_to),
            ).fetchone()

            sale_line_rows = conn.execute(
                """
                SELECT sl.cost_snapshot_paisa, sl.qty_milli, sl.line_total_paisa, sl.tax_paisa
                FROM sale_lines sl
                JOIN sales s ON s.id = sl.sale_id
                WHERE s.status = 'POSTED' AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?;
                """,
                (d_from, d_to),
            ).fetchall()

            net_rev_ex_tax = 0
            cogs_paisa = 0
            for slr in sale_line_rows:
                net_rev_ex_tax += int(slr["line_total_paisa"]) - int(slr["tax_paisa"])
                cogs_paisa += int(
                    ((Decimal(int(slr["cost_snapshot_paisa"])) * Decimal(int(slr["qty_milli"]))) / Decimal("1000")).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )

            exp_row = conn.execute(
                "SELECT COALESCE(SUM(amount_paisa), 0) AS total_paisa FROM expenses WHERE expense_date BETWEEN ? AND ?;",
                (d_from, d_to),
            ).fetchone()
            expenses_paisa = int(exp_row["total_paisa"])

            # Top-5 Selling Variants in period
            top_raw = conn.execute(
                """
                SELECT v.id AS variant_id,
                       v.sku,
                       p.name_en,
                       u.code AS unit_code,
                       COALESCE(SUM(sl.qty_milli), 0) AS qty_milli,
                       COALESCE(SUM(sl.line_total_paisa), 0) AS revenue_paisa,
                       COALESCE(SUM(sl.line_total_paisa - sl.tax_paisa), 0) AS net_rev_ex_tax
                FROM sale_lines sl
                JOIN sales s ON s.id = sl.sale_id
                JOIN variants v ON v.id = sl.variant_id
                JOIN products p ON p.id = v.product_id
                JOIN units u ON u.id = p.base_unit_id
                WHERE s.status = 'POSTED' AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?
                GROUP BY v.id, v.sku, p.name_en, u.code
                ORDER BY revenue_paisa DESC, qty_milli DESC
                LIMIT 5;
                """,
                (d_from, d_to),
            ).fetchall()

            top_products: list[dict[str, Any]] = []
            for r in top_raw:
                vid = int(r["variant_id"])
                item_profit: int | None = None
                if profit_visible:
                    item_lines = conn.execute(
                        """
                        SELECT sl.cost_snapshot_paisa, sl.qty_milli
                        FROM sale_lines sl
                        JOIN sales s ON s.id = sl.sale_id
                        WHERE s.status = 'POSTED'
                          AND sl.variant_id = ?
                          AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?;
                        """,
                        (vid, d_from, d_to),
                    ).fetchall()
                    item_cogs = sum(
                        int(
                            (
                                (Decimal(int(x["cost_snapshot_paisa"])) * Decimal(int(x["qty_milli"])))
                                / Decimal("1000")
                            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                        )
                        for x in item_lines
                    )
                    item_profit = int(r["net_rev_ex_tax"]) - item_cogs
                top_products.append(
                    {
                        "variant_id": vid,
                        "sku": str(r["sku"]),
                        "name_en": str(r["name_en"]),
                        "unit_code": str(r["unit_code"]),
                        "qty_sold": _fmt_qty(int(r["qty_milli"])),
                        "revenue_paisa": int(r["revenue_paisa"]),
                        "profit_paisa": item_profit,
                    }
                )

            # Live Low-Stock Variants
            low_stock_raw = conn.execute(
                """
                SELECT v.id AS variant_id, v.sku, p.name_en, u.code AS unit_code,
                       (COALESCE(sb.on_hand_milli, 0) - COALESCE(sb.reserved_milli, 0)) AS available_milli,
                       v.reorder_level_milli
                FROM variants v
                JOIN products p ON p.id = v.product_id
                JOIN units u ON u.id = p.base_unit_id
                JOIN stock_locations sl ON sl.code = 'SELLABLE'
                LEFT JOIN stock_balances sb ON sb.variant_id = v.id AND sb.location_id = sl.id
                WHERE v.is_active = 1 AND p.is_active = 1 AND p.track_stock = 1
                  AND v.reorder_level_milli > 0
                  AND (COALESCE(sb.on_hand_milli, 0) - COALESCE(sb.reserved_milli, 0)) <= v.reorder_level_milli
                ORDER BY (v.reorder_level_milli - (COALESCE(sb.on_hand_milli, 0) - COALESCE(sb.reserved_milli, 0))) DESC,
                         v.sku ASC
                LIMIT 20;
                """
            ).fetchall()
            low_stock_items = [
                {
                    "variant_id": int(r["variant_id"]),
                    "sku": str(r["sku"]),
                    "name_en": str(r["name_en"]),
                    "unit_code": str(r["unit_code"]),
                    "available_qty": _fmt_qty(int(r["available_milli"])),
                    "reorder_qty": _fmt_qty(int(r["reorder_level_milli"])),
                    "is_out": int(r["available_milli"]) <= 0,
                }
                for r in low_stock_raw
            ]

            # Live Low-Meter Fabric Rolls (REMNANT or <= remnant threshold)
            low_rolls_raw = conn.execute(
                """
                SELECT fr.id AS roll_id, fr.roll_code, v.sku, p.name_en,
                       fr.remaining_length_milli, fr.original_length_milli, u.code AS unit_code, fr.status
                FROM fabric_rolls fr
                JOIN variants v ON v.id = fr.variant_id
                JOIN products p ON p.id = v.product_id
                JOIN units u ON u.id = fr.unit_id
                WHERE fr.status IN ('ACTIVE', 'REMNANT')
                  AND (fr.status = 'REMNANT' OR fr.remaining_length_milli <= ?)
                ORDER BY fr.remaining_length_milli ASC, fr.id ASC
                LIMIT 20;
                """,
                (remnant_thresh_milli,),
            ).fetchall()
            low_meter_rolls = [
                {
                    "roll_id": int(r["roll_id"]),
                    "roll_code": str(r["roll_code"]),
                    "sku": str(r["sku"]),
                    "name_en": str(r["name_en"]),
                    "remaining_qty": _fmt_qty(int(r["remaining_length_milli"])),
                    "original_qty": _fmt_qty(int(r["original_length_milli"])),
                    "unit_code": str(r["unit_code"]),
                    "status": str(r["status"]),
                }
                for r in low_rolls_raw
            ]

            recv_row = conn.execute(
                """
                SELECT COALESCE(SUM(opening_receivable_paisa), 0)
                     + (SELECT COALESCE(SUM(balance_paisa), 0) FROM sales WHERE status = 'POSTED')
                     - (SELECT COALESCE(SUM(amount_paisa), 0) FROM customer_payments) AS net_recv
                FROM customers;
                """
            ).fetchone()

            pending_orders = int(
                conn.execute("SELECT COUNT(*) FROM sales_orders WHERE status = 'BOOKED';").fetchone()[0]
            )
            stitching_wip = int(
                conn.execute(
                    "SELECT COUNT(*) FROM stitching_orders WHERE status IN ('INQUIRY','CONFIRMED','IN_PROGRESS','READY');"
                ).fetchone()[0]
            )
            cod_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(cod_amount_paisa), 0) AS total_paisa
                FROM deliveries
                WHERE status IN ('PENDING','DISPATCHED','DELIVERED') AND cod_reconciled = 0;
                """
            ).fetchone()

            open_shift_cash = 0
            open_shift_id = None
            open_shift_opened_by = ""
            open_shift_opened_at = ""
            if workstation_id:
                s_row = conn.execute(
                    """
                    SELECT cs.id, cs.opening_float_paisa, cs.opened_at, COALESCE(u.full_name, u.username, '') AS opened_by_name
                    FROM cash_sessions cs
                    LEFT JOIN users u ON u.id = cs.opened_by
                    WHERE cs.workstation_id = ? AND cs.status = 'OPEN';
                    """,
                    (workstation_id,),
                ).fetchone()
                if s_row is not None:
                    open_shift_id = int(s_row["id"])
                    open_shift_opened_at = str(s_row["opened_at"] or "")
                    open_shift_opened_by = str(s_row["opened_by_name"] or "")
                    mv = conn.execute(
                        """
                        SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount_paisa ELSE -amount_paisa END), 0)
                        FROM cash_movements WHERE session_id = ?;
                        """,
                        (open_shift_id,),
                    ).fetchone()[0]
                    open_shift_cash = int(s_row["opening_float_paisa"]) + int(mv)

        gross_profit_paisa = net_rev_ex_tax - cogs_paisa
        net_after_exp_paisa = gross_profit_paisa - expenses_paisa
        if net_rev_ex_tax > 0:
            margin_dec = (
                (Decimal(gross_profit_paisa) * Decimal("100")) / Decimal(net_rev_ex_tax)
            ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            margin_str = f"{margin_dec}%"
        else:
            margin_str = "0.0%"

        return {
            "date_from": d_from,
            "date_to": d_to,
            "sales_count": int(sales_row["cnt"]),
            "gross_sales_paisa": int(sales_row["total_paisa"]),
            "collected_paisa": int(sales_row["collected_paisa"]),
            "expenses_paisa": expenses_paisa,
            "profit_visible": profit_visible,
            "gross_profit_paisa": gross_profit_paisa if profit_visible else None,
            "net_profit_paisa": net_after_exp_paisa if profit_visible else None,
            "margin_pct_str": margin_str if profit_visible else None,
            "open_shift_id": open_shift_id,
            "open_shift_expected_cash_paisa": open_shift_cash,
            "open_shift_opened_by": open_shift_opened_by,
            "open_shift_opened_at": open_shift_opened_at,
            "customer_receivables_paisa": max(0, int(recv_row["net_recv"])),
            "pending_advance_orders": pending_orders,
            "stitching_wip_count": stitching_wip,
            "unreconciled_cod_count": int(cod_row["cnt"]),
            "unreconciled_cod_paisa": int(cod_row["total_paisa"]),
            "top_products": top_products,
            "low_stock_items": low_stock_items,
            "low_meter_rolls": low_meter_rolls,
        }

    # =========================================================================
    # Report Dispatcher (R01-R24)
    # =========================================================================
    def run_report(
        self,
        ctx: SecurityContext,
        report_code: str,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int | None = None,
    ) -> ReportResult:
        self.auth_service.require_permission(ctx, "reports.view")
        code = report_code.strip().upper()
        if code not in REPORT_DEF_BY_CODE:
            raise ValidationError(f"Unknown report code '{report_code}'.")
        defn = REPORT_DEF_BY_CODE[code]

        can_profit = self._can_view_profit(ctx)
        if defn.requires_profit_perm and not can_profit:
            raise PermissionDeniedError(
                f"Report {code} ({defn.title}) contains profit/margin metrics and requires 'reports.view_profit'."
            )

        row_limit = min(
            int(limit) if limit is not None else int(self.settings_service.get("reports.export_row_limit")),
            int(self.settings_service.get("reports.export_row_limit")),
        )
        d_from = (date_from or "1970-01-01").strip()
        d_to = (date_to or "2999-12-31").strip()

        builders: dict[str, Callable[[sqlite3.Connection, str, str, int, bool], tuple[list[dict[str, Any]], dict[str, Any]]]] = {
            "R01": self._r01_daily_sales,
            "R02": self._r02_itemized_sales,
            "R03": self._r03_category_sales,
            "R04": self._r04_margin_profit,
            "R05": self._r05_tax_summary,
            "R06": self._r06_discount_override_audit,
            "R07": self._r07_payment_tenders,
            "R08": self._r08_cash_shift_variance,
            "R09": self._r09_expense_summary,
            "R10": self._r10_low_stock,
            "R11": self._r11_stock_valuation,
            "R12": self._r12_stock_ledger,
            "R13": self._r13_fabric_rolls,
            "R14": self._r14_roll_waste,
            "R15": self._r15_bundle_consumption,
            "R16": self._r16_supplier_purchase_summary,
            "R17": self._r17_supplier_payables_aging,
            "R18": self._r18_customer_khata_aging,
            "R19": self._r19_returns_quarantine,
            "R20": self._r20_store_credit_liability,
            "R21": self._r21_quotation_funnel,
            "R22": self._r22_advance_orders_backlog,
            "R23": self._r23_stitching_wip,
            "R24": self._r24_cod_dispatch,
        }

        with self.db.read_only() as conn:
            rows, summary = builders[code](conn, d_from, d_to, row_limit, can_profit)

        profit_masked = False
        if code == "R11" and not (ctx.has_permission("products.view_cost") or can_profit):
            profit_masked = True
            for r in rows:
                r["wac_cost_paisa"] = None
                r["valuation_paisa"] = None
            summary.pop("total_valuation_paisa", None)

        return ReportResult(
            code=defn.code,
            title=defn.title,
            category=defn.category,
            columns=list(defn.columns),
            rows=rows,
            money_columns=set(defn.money_columns),
            summary=summary,
            profit_masked=profit_masked,
            generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            date_from=d_from,
            date_to=d_to,
        )

    # --- Individual Report SQL Implementations ---
    def _r01_daily_sales(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT substr(posted_at, 1, 10) AS sale_date,
                       COUNT(*) AS invoice_count,
                       COALESCE(SUM(subtotal_paisa), 0) AS subtotal_paisa,
                       COALESCE(SUM(line_disc_paisa + order_disc_paisa), 0) AS discount_paisa,
                       COALESCE(SUM(tax_paisa), 0) AS tax_paisa,
                       COALESCE(SUM(grand_total_paisa), 0) AS grand_total_paisa,
                       COALESCE(SUM(paid_paisa), 0) AS paid_paisa,
                       COALESCE(SUM(balance_paisa), 0) AS balance_paisa
                FROM sales
                WHERE status = 'POSTED' AND substr(posted_at, 1, 10) BETWEEN ? AND ?
                GROUP BY substr(posted_at, 1, 10)
                ORDER BY sale_date DESC LIMIT ?;
                """,
                (d_from, d_to, limit),
            ).fetchall()
        ]
        return rows, {"grand_total_paisa": sum(r["grand_total_paisa"] for r in rows), "invoice_count": sum(r["invoice_count"] for r in rows)}

    def _r02_itemized_sales(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT s.posted_at, s.invoice_no, v.sku, p.name_en, sl.qty_milli, u.code AS unit_code,
                   sl.unit_rate_paisa, sl.line_disc_paisa, sl.tax_paisa, sl.line_total_paisa
            FROM sale_lines sl
            JOIN sales s ON s.id = sl.sale_id
            JOIN variants v ON v.id = sl.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = sl.unit_id
            WHERE s.status = 'POSTED' AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?
            ORDER BY s.id DESC, sl.line_no ASC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["qty"] = _fmt_qty(d.pop("qty_milli"))
            rows.append(d)
        return rows, {"line_count": len(rows), "line_total_paisa": sum(r["line_total_paisa"] for r in rows)}

    def _r03_category_sales(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT c.name AS category_name,
                   COUNT(DISTINCT s.id) AS invoice_count,
                   COALESCE(SUM(sl.qty_milli), 0) AS qty_milli,
                   COALESCE(SUM(sl.line_total_paisa + sl.line_disc_paisa + sl.order_disc_alloc_paisa), 0) AS gross_paisa,
                   COALESCE(SUM(sl.line_disc_paisa + sl.order_disc_alloc_paisa), 0) AS discount_paisa,
                   COALESCE(SUM(sl.line_total_paisa), 0) AS net_sales_paisa
            FROM sale_lines sl
            JOIN sales s ON s.id = sl.sale_id
            JOIN variants v ON v.id = sl.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN categories c ON c.id = p.category_id
            WHERE s.status = 'POSTED' AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?
            GROUP BY c.id, c.name
            ORDER BY net_sales_paisa DESC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["total_qty"] = _fmt_qty(d.pop("qty_milli"))
            rows.append(d)
        return rows, {"net_sales_paisa": sum(r["net_sales_paisa"] for r in rows)}

    def _r04_margin_profit(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT v.sku, p.name_en,
                   COALESCE(SUM(sl.qty_milli), 0) AS qty_milli,
                   COALESCE(SUM(sl.line_total_paisa - sl.tax_paisa), 0) AS net_sales_paisa,
                   COALESCE(SUM(CAST(ROUND((CAST(sl.cost_snapshot_paisa AS REAL) * sl.qty_milli) / 1000.0) AS INTEGER)), 0) AS cogs_paisa
            FROM sale_lines sl
            JOIN sales s ON s.id = sl.sale_id
            JOIN variants v ON v.id = sl.variant_id
            JOIN products p ON p.id = v.product_id
            WHERE s.status = 'POSTED' AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?
            GROUP BY v.id, v.sku, p.name_en
            ORDER BY net_sales_paisa DESC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["qty"] = _fmt_qty(d.pop("qty_milli"))
            net = int(d["net_sales_paisa"])
            cogs = int(d["cogs_paisa"])
            gp = net - cogs
            d["gross_profit_paisa"] = gp
            d["margin_pct"] = f"{(gp * 100 / net):.2f}%" if net > 0 else "0.00%"
            rows.append(d)
        total_net = sum(r["net_sales_paisa"] for r in rows)
        total_cogs = sum(r["cogs_paisa"] for r in rows)
        return rows, {"net_sales_paisa": total_net, "cogs_paisa": total_cogs, "gross_profit_paisa": total_net - total_cogs}

    def _r05_tax_summary(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT sl.tax_rate_snapshot_bps AS bps,
                   COUNT(*) AS line_count,
                   COALESCE(SUM(sl.tax_paisa), 0) AS tax_paisa,
                   COALESCE(SUM(sl.line_total_paisa), 0) AS sales_total_paisa
            FROM sale_lines sl
            JOIN sales s ON s.id = sl.sale_id
            WHERE s.status = 'POSTED' AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?
            GROUP BY sl.tax_rate_snapshot_bps
            ORDER BY sl.tax_rate_snapshot_bps ASC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["tax_rate_pct"] = f"{int(d.pop('bps')) / 100:.2f}%"
            rows.append(d)
        return rows, {"tax_paisa": sum(r["tax_paisa"] for r in rows)}

    def _r06_discount_override_audit(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.created_at, a.action,
                       COALESCE(u1.full_name, '') AS actor_name,
                       COALESCE(u2.full_name, '') AS approver_name,
                       a.entity, a.entity_id, a.after_json
                FROM audit_log a
                LEFT JOIN users u1 ON u1.id = a.actor_id
                LEFT JOIN users u2 ON u2.id = a.approver_id
                WHERE a.action IN ('POS_PRICE_OVERRIDE','POS_DISCOUNT_APPROVED','SALE_VOIDED','PRICE_UPDATED','CASH_OUT','SHIFT_CLOSED')
                  AND substr(a.created_at, 1, 10) BETWEEN ? AND ?
                ORDER BY a.id DESC LIMIT ?;
                """,
                (d_from, d_to, limit),
            ).fetchall()
        ]
        return rows, {"audit_count": len(rows)}

    def _r07_payment_tenders(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT pm.code AS method_code, pm.name AS method_name,
                       CASE WHEN pm.affects_cash_drawer = 1 THEN 'YES' ELSE 'NO' END AS affects_drawer,
                       COUNT(sp.id) AS tx_count,
                       COALESCE(SUM(sp.amount_paisa), 0) AS total_paisa
                FROM payment_methods pm
                LEFT JOIN sale_payments sp ON sp.payment_method_id = pm.id
                LEFT JOIN sales s ON s.id = sp.sale_id AND s.status = 'POSTED' AND substr(s.posted_at, 1, 10) BETWEEN ? AND ?
                GROUP BY pm.id, pm.code, pm.name, pm.affects_cash_drawer
                ORDER BY total_paisa DESC LIMIT ?;
                """,
                (d_from, d_to, limit),
            ).fetchall()
        ]
        return rows, {"total_paisa": sum(r["total_paisa"] for r in rows)}

    def _r08_cash_shift_variance(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT cs.id AS shift_id, cs.workstation_id,
                       COALESCE(u1.full_name, '') AS opened_by_name,
                       cs.opened_at, COALESCE(cs.closed_at, '') AS closed_at,
                       cs.opening_float_paisa, cs.expected_cash_paisa, cs.counted_paisa,
                       cs.variance_paisa, cs.status, COALESCE(u2.full_name, '') AS approved_by_name
                FROM cash_sessions cs
                LEFT JOIN users u1 ON u1.id = cs.opened_by
                LEFT JOIN users u2 ON u2.id = cs.approved_by
                WHERE substr(cs.opened_at, 1, 10) BETWEEN ? AND ?
                ORDER BY cs.id DESC LIMIT ?;
                """,
                (d_from, d_to, limit),
            ).fetchall()
        ]
        return rows, {"shift_count": len(rows)}

    def _r09_expense_summary(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT e.expense_no, e.expense_date, ec.name AS category_name,
                       e.source, e.amount_paisa, e.reference_no, e.description,
                       COALESCE(u.full_name, '') AS created_by_name
                FROM expenses e
                JOIN expense_categories ec ON ec.id = e.category_id
                LEFT JOIN users u ON u.id = e.created_by
                WHERE e.expense_date BETWEEN ? AND ?
                ORDER BY e.expense_date DESC, e.id DESC LIMIT ?;
                """,
                (d_from, d_to, limit),
            ).fetchall()
        ]
        return rows, {"amount_paisa": sum(r["amount_paisa"] for r in rows)}

    def _r10_low_stock(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT v.sku, p.name_en, sl.code AS location_code,
                   COALESCE(sb.on_hand_milli, 0) AS on_hand_milli,
                   COALESCE(sb.reserved_milli, 0) AS reserved_milli,
                   v.reorder_level_milli
            FROM variants v
            JOIN products p ON p.id = v.product_id
            JOIN stock_locations sl ON sl.code = 'SELLABLE'
            LEFT JOIN stock_balances sb ON sb.variant_id = v.id AND sb.location_id = sl.id
            WHERE v.is_active = 1 AND p.is_active = 1 AND p.track_stock = 1
              AND v.reorder_level_milli > 0
              AND (COALESCE(sb.on_hand_milli, 0) - COALESCE(sb.reserved_milli, 0)) <= v.reorder_level_milli
            ORDER BY (v.reorder_level_milli - (COALESCE(sb.on_hand_milli, 0) - COALESCE(sb.reserved_milli, 0))) DESC
            LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        rows = []
        for r in raw:
            oh = int(r["on_hand_milli"])
            res = int(r["reserved_milli"])
            avail = oh - res
            reord = int(r["reorder_level_milli"])
            rows.append({
                "sku": r["sku"],
                "name_en": r["name_en"],
                "location_code": r["location_code"],
                "on_hand": _fmt_qty(oh),
                "reserved": _fmt_qty(res),
                "available": _fmt_qty(avail),
                "reorder_level": _fmt_qty(reord),
                "deficit": _fmt_qty(max(0, reord - avail)),
            })
        return rows, {"low_stock_items": len(rows)}

    def _r11_stock_valuation(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT v.sku, p.name_en, p.item_type,
                   COALESCE(SUM(sb.on_hand_milli), 0) AS on_hand_milli,
                   u.code AS unit_code, v.wac_cost_paisa
            FROM variants v
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = p.base_unit_id
            LEFT JOIN stock_balances sb ON sb.variant_id = v.id
            LEFT JOIN stock_locations sl ON sl.id = sb.location_id AND sl.code = 'SELLABLE'
            WHERE v.is_active = 1 AND p.is_active = 1 AND p.item_type NOT IN ('VIRTUAL_BUNDLE', 'SERVICE')
            GROUP BY v.id, v.sku, p.name_en, p.item_type, u.code, v.wac_cost_paisa
            ORDER BY v.sku ASC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        rows = []
        total_val = 0
        for r in raw:
            oh = int(r["on_hand_milli"])
            wac = int(r["wac_cost_paisa"])
            val = int(round((wac * oh) / 1000.0))
            total_val += val
            rows.append({
                "sku": r["sku"],
                "name_en": r["name_en"],
                "item_type": r["item_type"],
                "on_hand": _fmt_qty(oh),
                "unit_code": r["unit_code"],
                "wac_cost_paisa": wac,
                "valuation_paisa": val,
            })
        return rows, {"total_valuation_paisa": total_val}

    def _r12_stock_ledger(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT sm.created_at, v.sku, p.name_en, sl.code AS location_code,
                   sm.base_qty_in_milli, sm.base_qty_out_milli, sm.source_type, sm.source_id,
                   sm.unit_cost_snapshot_paisa, COALESCE(u.full_name, '') AS actor_name
            FROM stock_movements sm
            JOIN variants v ON v.id = sm.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN stock_locations sl ON sl.id = sm.location_id
            LEFT JOIN users u ON u.id = sm.created_by
            WHERE substr(sm.created_at, 1, 10) BETWEEN ? AND ?
            ORDER BY sm.id DESC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["qty_in"] = _fmt_qty(d.pop("base_qty_in_milli"))
            d["qty_out"] = _fmt_qty(d.pop("base_qty_out_milli"))
            rows.append(d)
        return rows, {"movement_count": len(rows)}

    def _r13_fabric_rolls(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT fr.roll_code, v.sku, p.name_en, fr.mill_lot, u.code AS unit_code,
                   fr.original_length_milli, fr.remaining_length_milli, fr.status, fr.unit_cost_paisa
            FROM fabric_rolls fr
            JOIN variants v ON v.id = fr.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = fr.unit_id
            ORDER BY fr.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["original_length"] = _fmt_qty(d.pop("original_length_milli"))
            d["remaining_length"] = _fmt_qty(d.pop("remaining_length_milli"))
            rows.append(d)
        return rows, {"roll_count": len(rows)}

    def _r14_roll_waste(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT rm.created_at, fr.roll_code, v.sku, p.name_en, ABS(rm.delta_milli) AS waste_milli,
                   rm.reason, COALESCE(u.full_name, '') AS actor_name
            FROM roll_movements rm
            JOIN fabric_rolls fr ON fr.id = rm.roll_id
            JOIN variants v ON v.id = fr.variant_id
            JOIN products p ON p.id = v.product_id
            LEFT JOIN users u ON u.id = rm.created_by
            WHERE rm.source_type IN ('ROLL_WASTE', 'WASTE')
              AND substr(rm.created_at, 1, 10) BETWEEN ? AND ?
            ORDER BY rm.id DESC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = []
        total_waste = 0
        for r in raw:
            w = int(r["waste_milli"])
            total_waste += w
            rows.append({
                "created_at": r["created_at"],
                "roll_code": r["roll_code"],
                "sku": r["sku"],
                "name_en": r["name_en"],
                "waste_length": _fmt_qty(w),
                "reason": r["reason"],
                "actor_name": r["actor_name"],
            })
        return rows, {"total_waste_length": _fmt_qty(total_waste)}

    def _r15_bundle_consumption(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT v.sku AS component_sku, p.name_en AS component_name,
                   COALESCE(SUM(sm.base_qty_out_milli), 0) AS out_milli,
                   COUNT(*) AS movement_count
            FROM stock_movements sm
            JOIN variants v ON v.id = sm.variant_id
            JOIN products p ON p.id = v.product_id
            WHERE sm.source_type IN ('BUNDLE_ASSEMBLE_OUT', 'SALE')
              AND v.id IN (SELECT DISTINCT component_variant_id FROM bundle_components)
              AND substr(sm.created_at, 1, 10) BETWEEN ? AND ?
            GROUP BY v.id, v.sku, p.name_en
            ORDER BY out_milli DESC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = [
            {
                "component_sku": r["component_sku"],
                "component_name": r["component_name"],
                "qty_consumed": _fmt_qty(r["out_milli"]),
                "movement_count": int(r["movement_count"]),
            }
            for r in raw
        ]
        return rows, {"components_tracked": len(rows)}

    def _r16_supplier_purchase_summary(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT s.name AS supplier_name,
                       (SELECT COUNT(*) FROM purchases po WHERE po.supplier_id = s.id AND po.order_date BETWEEN ? AND ?) AS po_count,
                       (SELECT COUNT(*) FROM goods_receipts g WHERE g.supplier_id = s.id AND g.received_date BETWEEN ? AND ?) AS grn_count,
                       COALESCE((SELECT SUM(pi.total_paisa) FROM purchase_invoices pi WHERE pi.supplier_id = s.id AND pi.status = 'POSTED' AND pi.bill_date BETWEEN ? AND ?), 0) AS billed_total_paisa,
                       COALESCE((SELECT SUM(sp.amount_paisa) FROM supplier_payments sp WHERE sp.supplier_id = s.id AND sp.pay_date BETWEEN ? AND ?), 0) AS paid_total_paisa,
                       MAX(0, s.opening_payable_paisa
                           + COALESCE((SELECT SUM(pi2.total_paisa - pi2.paid_paisa) FROM purchase_invoices pi2 WHERE pi2.supplier_id = s.id AND pi2.status = 'POSTED'), 0)
                           - COALESCE((SELECT SUM(prl.qty_milli * prl.unit_cost_paisa / 1000) FROM purchase_returns pr JOIN purchase_return_lines prl ON prl.return_id = pr.id WHERE pr.supplier_id = s.id AND pr.settlement_mode = 'DEBIT_NOTE'), 0)
                       ) AS payable_balance_paisa
                FROM suppliers s
                WHERE s.is_active = 1
                ORDER BY payable_balance_paisa DESC, s.name ASC LIMIT ?;
                """,
                (d_from, d_to, d_from, d_to, d_from, d_to, d_from, d_to, limit),
            ).fetchall()
        ]
        return rows, {"billed_total_paisa": sum(r["billed_total_paisa"] for r in rows)}

    def _r17_supplier_payables_aging(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT s.name AS supplier_name, pi.pinv_no, pi.supplier_bill_no, pi.bill_date,
                       pi.total_paisa, pi.paid_paisa,
                       (pi.total_paisa - pi.paid_paisa) AS balance_paisa,
                       MAX(0, CAST(julianday('now') - julianday(pi.bill_date) AS INTEGER)) AS age_days,
                       CASE
                         WHEN julianday('now') - julianday(pi.bill_date) <= 30 THEN '0-30 Days'
                         WHEN julianday('now') - julianday(pi.bill_date) <= 60 THEN '31-60 Days'
                         WHEN julianday('now') - julianday(pi.bill_date) <= 90 THEN '61-90 Days'
                         ELSE '90+ Days'
                       END AS aging_bucket
                FROM purchase_invoices pi
                JOIN suppliers s ON s.id = pi.supplier_id
                WHERE pi.status = 'POSTED' AND (pi.total_paisa - pi.paid_paisa) > 0
                ORDER BY age_days DESC, pi.id ASC LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        ]
        return rows, {"total_open_payable_paisa": sum(r["balance_paisa"] for r in rows)}

    def _r18_customer_khata_aging(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.name AS customer_name, c.phone, c.opening_receivable_paisa,
                       COALESCE((SELECT SUM(s.balance_paisa) FROM sales s WHERE s.customer_id = c.id AND s.status = 'POSTED'), 0) AS credit_sales_balance_paisa,
                       COALESCE((SELECT SUM(cp.amount_paisa) FROM customer_payments cp WHERE cp.customer_id = c.id), 0) AS total_paid_paisa,
                       MAX(0, c.opening_receivable_paisa
                           + COALESCE((SELECT SUM(s2.balance_paisa) FROM sales s2 WHERE s2.customer_id = c.id AND s2.status = 'POSTED'), 0)
                           - COALESCE((SELECT SUM(cp2.amount_paisa) FROM customer_payments cp2 WHERE cp2.customer_id = c.id), 0)
                       ) AS net_receivable_paisa,
                       COALESCE((
                           SELECT MIN(substr(s3.posted_at, 1, 10))
                           FROM sales s3
                           LEFT JOIN (SELECT sale_id, SUM(amount_paisa) AS alloc FROM payment_allocations GROUP BY sale_id) pa ON pa.sale_id = s3.id
                           WHERE s3.customer_id = c.id AND s3.status = 'POSTED' AND (s3.balance_paisa - COALESCE(pa.alloc, 0)) > 0
                       ), '') AS oldest_unpaid_date,
                       COALESCE((
                           SELECT MAX(0, CAST(julianday('now') - julianday(MIN(s4.posted_at)) AS INTEGER))
                           FROM sales s4
                           LEFT JOIN (SELECT sale_id, SUM(amount_paisa) AS alloc FROM payment_allocations GROUP BY sale_id) pa2 ON pa2.sale_id = s4.id
                           WHERE s4.customer_id = c.id AND s4.status = 'POSTED' AND (s4.balance_paisa - COALESCE(pa2.alloc, 0)) > 0
                       ), 0) AS age_days
                FROM customers c
                WHERE c.is_active = 1
                ORDER BY net_receivable_paisa DESC, c.id ASC LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        ]
        filtered = []
        for r in rows:
            age = int(r["age_days"])
            r["aging_bucket"] = (
                "Current" if r["net_receivable_paisa"] == 0 else
                "0-30 Days" if age <= 30 else
                "31-60 Days" if age <= 60 else
                "61-90 Days" if age <= 90 else "90+ Days"
            )
            if r["net_receivable_paisa"] > 0 or not r["customer_name"].startswith("Walk-In"):
                filtered.append(r)
        return filtered, {"total_receivable_paisa": sum(r["net_receivable_paisa"] for r in filtered)}

    def _r19_returns_quarantine(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT sr.return_no, sr.return_date, s.invoice_no, sr.settlement_mode,
                   v.sku, p.name_en, rl.qty_milli, rl.disposition
            FROM return_lines rl
            JOIN sale_returns sr ON sr.id = rl.return_id
            JOIN sales s ON s.id = sr.sale_id
            JOIN sale_lines sl ON sl.id = rl.sale_line_id
            JOIN variants v ON v.id = sl.variant_id
            JOIN products p ON p.id = v.product_id
            WHERE sr.return_date BETWEEN ? AND ?
            ORDER BY sr.id DESC, rl.id ASC LIMIT ?;
            """,
            (d_from, d_to, limit),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["qty"] = _fmt_qty(d.pop("qty_milli"))
            rows.append(d)
        return rows, {"return_lines_count": len(rows)}

    def _r20_store_credit_liability(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT sc.id AS credit_id, c.name AS customer_name,
                       COALESCE(sr.return_no, '') AS return_no,
                       sc.amount_paisa, sc.redeemed_paisa,
                       (sc.amount_paisa - sc.redeemed_paisa) AS remaining_paisa,
                       sc.status, COALESCE(sc.expires_at, '') AS expires_at
                FROM store_credits sc
                JOIN customers c ON c.id = sc.customer_id
                LEFT JOIN sale_returns sr ON sr.id = sc.return_id
                ORDER BY sc.id DESC LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        ]
        active_liab = sum(r["remaining_paisa"] for r in rows if r["status"] == "ACTIVE")
        return rows, {"active_liability_paisa": active_liab}

    def _r21_quotation_funnel(self, conn: sqlite3.Connection, d_from: str, d_to: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT q.status,
                       COUNT(DISTINCT q.id) AS quote_count,
                       COALESCE(SUM(
                           CAST(ROUND((CAST(ql.proposed_rate_paisa AS REAL) * ql.qty_milli) / 1000.0) AS INTEGER) - ql.discount_paisa
                       ), 0) AS estimated_value_paisa
                FROM quotations q
                LEFT JOIN quotation_lines ql ON ql.quotation_id = q.id
                WHERE substr(q.created_at, 1, 10) BETWEEN ? AND ?
                GROUP BY q.status
                ORDER BY quote_count DESC LIMIT ?;
                """,
                (d_from, d_to, limit),
            ).fetchall()
        ]
        return rows, {"total_quotes": sum(r["quote_count"] for r in rows)}

    def _r22_advance_orders_backlog(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT so.order_no, c.name AS customer_name, COALESCE(so.promised_date, '') AS promised_date,
                   CASE WHEN so.reserve_stock = 1 THEN 'YES' ELSE 'NO' END AS reserve_stock,
                   COALESCE((SELECT SUM(CAST(ROUND((CAST(sol.agreed_rate_paisa AS REAL) * sol.qty_milli) / 1000.0) AS INTEGER)) FROM sales_order_lines sol WHERE sol.order_id = so.id), 0) AS order_total_paisa,
                   so.deposit_paisa, so.status
            FROM sales_orders so
            JOIN customers c ON c.id = so.customer_id
            ORDER BY so.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["balance_paisa"] = max(0, int(d["order_total_paisa"]) - int(d["deposit_paisa"]))
            rows.append(d)
        return rows, {"open_deposits_paisa": sum(r["deposit_paisa"] for r in rows if r["status"] == "BOOKED")}

    def _r23_stitching_wip(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        raw = conn.execute(
            """
            SELECT st.job_no, c.name AS customer_name, COALESCE(u.full_name, 'Unassigned') AS tailor_name,
                   COALESCE(st.due_date, '') AS due_date, st.status,
                   st.labour_charge_paisa, st.advance_paid_paisa
            FROM stitching_orders st
            JOIN customers c ON c.id = st.customer_id
            LEFT JOIN users u ON u.id = st.tailor_user_id
            ORDER BY st.id DESC LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        rows = []
        for r in raw:
            d = dict(r)
            d["balance_paisa"] = max(0, int(d["labour_charge_paisa"]) - int(d["advance_paid_paisa"]))
            rows.append(d)
        return rows, {"job_count": len(rows)}

    def _r24_cod_dispatch(self, conn: sqlite3.Connection, _df: str, _dt: str, limit: int, _p: bool):
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT d.delivery_no, s.invoice_no, d.recipient_name, d.courier, d.tracking_ref,
                       d.cod_amount_paisa,
                       CASE WHEN d.cod_reconciled = 1 THEN 'YES' ELSE 'NO' END AS cod_reconciled,
                       d.status
                FROM deliveries d
                JOIN sales s ON s.id = d.sale_id
                ORDER BY d.id DESC LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        ]
        return rows, {"unreconciled_cod_paisa": sum(r["cod_amount_paisa"] for r in rows if r["cod_reconciled"] == "NO")}

    # =========================================================================
    # Exports (CSV, Vector PDF, XLSX)
    # =========================================================================
    def _default_export_path(self, code: str, ext: str) -> Path:
        configured = str(self.settings_service.get("exp.export_folder") or "").strip()
        if configured:
            base = Path(configured)
        elif self.paths is not None:
            base = self.paths.exports_dir
        else:
            base = Path("exports")
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return base / f"{code}_{stamp}.{ext}"

    def _format_cell(self, col: str, val: Any, money_cols: set[str]) -> str:
        if val is None:
            return "[MASKED]"
        if col in money_cols:
            decimals = int(self.settings_service.get("reg.currency_decimals"))
            symbol = str(self.settings_service.get("reg.currency_symbol"))
            return format_money_pkr(int(val), symbol=symbol, decimals=decimals)
        return str(val)

    def export_report_csv(
        self,
        ctx: SecurityContext,
        result: ReportResult,
        *,
        output_path: Path | None = None,
    ) -> Path:
        self.auth_service.require_permission(ctx, "reports.view")
        limit = int(self.settings_service.get("reports.export_row_limit"))
        enc_setting = str(self.settings_service.get("exp.csv_encoding"))
        encoding = "utf-8-sig" if enc_setting.upper() == "UTF-8-SIG" else "utf-8"

        target = output_path or self._default_export_path(result.code, "csv")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", newline="", encoding=encoding) as fh:
            writer = csv.writer(fh)
            writer.writerow(result.columns)
            for row in result.rows[:limit]:
                writer.writerow([self._format_cell(c, row.get(c), result.money_columns) for c in result.columns])
        return target

    def export_report_pdf(
        self,
        ctx: SecurityContext,
        result: ReportResult,
        *,
        output_path: Path | None = None,
    ) -> Path:
        self.auth_service.require_permission(ctx, "reports.view")
        limit = int(self.settings_service.get("reports.export_row_limit"))
        target = output_path or self._default_export_path(result.code, "pdf")
        shop_name = str(self.settings_service.get("shop.name") or "Bedsheet POS")

        profile = {
            "paper_preset": "A4",
            "paper_width_mm": 210.0,
            "paper_height_mm": 297.0,
            "printable_width_mm": 194.0,
            "dpi": 300,
            "margin_left_mm": 8.0,
            "margin_right_mm": 8.0,
            "margin_top_mm": 8.0,
            "margin_bottom_mm": 8.0,
            "font_size": 9,
        }
        geom = compute_dot_geometry(profile)
        blocks = [
            PrintBlock("TEXT", f"{shop_name} — {result.code}: {result.title}", align="CENTER", bold=True, double_size=True),
            PrintBlock("TEXT", f"Period: {result.date_from} to {result.date_to} | Rows: {len(result.rows)}", align="CENTER"),
            PrintBlock("RULE"),
            PrintBlock("TABLE_HEADER", columns=tuple(result.columns), bold=True),
        ]
        for row in result.rows[:limit]:
            cols = tuple(self._format_cell(c, row.get(c), result.money_columns) for c in result.columns)
            blocks.append(PrintBlock("TABLE_ROW", columns=cols))
        blocks.append(PrintBlock("RULE"))
        for k, v in result.summary.items():
            blocks.append(PrintBlock("KV", text=str(k), right_text=self._format_cell(k, v, result.money_columns), bold=True))

        doc = PrintDocument(
            document_type="REPORT",
            title=f"{result.code}: {result.title}",
            workstation_id="",
            geometry=geom,
            profile=profile,
            blocks=blocks,
        )
        return write_pdf_file(doc, target)

    def export_report_xlsx(
        self,
        ctx: SecurityContext,
        result: ReportResult,
        *,
        output_path: Path | None = None,
    ) -> Path:
        self.auth_service.require_permission(ctx, "reports.view")
        try:
            import openpyxl
        except ImportError as exc:
            raise ValidationError("openpyxl is required for XLSX export.") from exc

        limit = int(self.settings_service.get("reports.export_row_limit"))
        target = output_path or self._default_export_path(result.code, "xlsx")
        target.parent.mkdir(parents=True, exist_ok=True)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = result.code
        ws.append([f"{result.code}: {result.title} ({result.date_from} .. {result.date_to})"])
        ws.append(result.columns)
        for row in result.rows[:limit]:
            ws.append([self._format_cell(c, row.get(c), result.money_columns) for c in result.columns])
        wb.save(target)
        return target
