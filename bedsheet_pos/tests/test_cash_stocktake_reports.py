"""Cash Shifts, Expenses, Blind Stocktake & 24 SQL Reports + RBAC Masking Tests (Part 10)."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config.errors import PaymentError, PermissionDeniedError, ValidationError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.domain.cart import CartLine, CartState
from app.domain.money import pkr_to_paisa
from app.services.auth_service import AuthService
from app.services.cash_service import CashAndStocktakeService, compute_denomination_total_paisa
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.services.report_service import REPORT_CATALOG, ReportService
from app.services.sales_service import SalesService, TenderInput
from app.services.settings_service import SettingsService


def _bootstrap_part10(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Al-Noor Fabrics",
        owner_username="owner",
        owner_full_name="Haji Tariq",
        owner_password="OwnerPass#123",
        owner_pin="5678",
    )
    prod = ProductService(db, auth, settings)
    inv = InventoryService(db, auth, settings)
    sales = SalesService(db, auth, settings, inv, ws)
    cash = CashAndStocktakeService(db, auth, settings, ws)
    reports = ReportService(db, auth, settings, paths=paths)

    auth.create_user(
        owner_ctx,
        username="cashier1",
        full_name="Bilal Cashier",
        password="CashierPass#123",
        pin="1111",
        role_codes=["CASHIER"],
    )
    cashier_ctx = auth.login_with_password("cashier1", "CashierPass#123")

    auth.create_user(
        owner_ctx,
        username="inv1",
        full_name="Usman StockOp",
        password="InvPass#123",
        pin="2222",
        role_codes=["INVENTORY_OP"],
    )
    inv_ctx = auth.login_with_password("inv1", "InvPass#123")

    return paths, db, ws, auth, settings, prod, inv, sales, cash, reports, owner_ctx, cashier_ctx, inv_ctx


def _cat_id(prod: ProductService, name: str) -> int:
    for c in prod.list_categories():
        if c["name"] == name:
            return int(c["id"])
    raise AssertionError(f"Category {name!r} not found")


def test_cash_shift_denomination_variance_pin_and_expense_guards(tmp_path: Path) -> None:
    """CASH-01, EXP-01: Open shift, pay-in/drop, negative-drawer expense block, & manager PIN close variance."""
    _paths, db, _ws, _auth, settings, _prod, _inv, _sales, cash, _reports, owner_ctx, cashier_ctx, _inv_ctx = _bootstrap_part10(tmp_path)

    # Open shift with Rs. 2,000 opening float
    opened = cash.open_shift(cashier_ctx, opening_float_paisa=pkr_to_paisa("2000"))
    shift_id = int(opened["shift"]["id"])
    assert opened["expected_cash_paisa"] == pkr_to_paisa("2000")

    # Pay in Rs. 500 -> Expected Rs. 2,500
    cash.record_cash_drawer_adjustment(
        cashier_ctx, direction="IN", amount_paisa=pkr_to_paisa("500"), reason="Petty top-up"
    )

    cats = cash.list_expense_categories(cashier_ctx)
    tea_cat = next(c["id"] for c in cats if "Tea" in c["name"])

    # EXP-01: Negative drawer blocked by default (trying Rs. 3,000 when drawer has Rs. 2,500)
    with pytest.raises(PaymentError):
        cash.record_expense(
            cashier_ctx, category_id=tea_cat, amount_paisa=pkr_to_paisa("3000"), source="CASH", description="Too big"
        )

    # Record valid Rs. 300 CASH expense -> Expected drawer now Rs. 2,200
    exp = cash.record_expense(
        cashier_ctx, category_id=tea_cat, amount_paisa=pkr_to_paisa("300"), source="CASH", description="Guest tea"
    )
    assert exp["expense_no"].startswith("EXP-")
    summary = cash.get_shift_summary(cashier_ctx, shift_id)
    assert summary["expected_cash_paisa"] == pkr_to_paisa("2200")

    # Verify manager approval threshold on expense
    settings.set(owner_ctx, "exp.manager_approval_above_paisa", pkr_to_paisa("500"))
    with pytest.raises(PermissionDeniedError):
        cash.record_expense(
            cashier_ctx, category_id=tea_cat, amount_paisa=pkr_to_paisa("1000"), source="BANK", description="Needs PIN"
        )
    bank_exp = cash.record_expense(
        cashier_ctx,
        category_id=tea_cat,
        amount_paisa=pkr_to_paisa("1000"),
        source="BANK",
        reference_no="CHQ-99",
        description="Approved",
        approver_ctx=owner_ctx,
    )
    assert bank_exp["source"] == "BANK"

    # Attempt close with out-of-tolerance denomination count (2x1000 = 2,000 vs expected 2,200 -> -200 variance > 100 tol)
    denoms = {1000: 2}
    assert compute_denomination_total_paisa(denoms) == pkr_to_paisa("2000")

    # Cashier without reason -> ValidationError
    with pytest.raises(ValidationError):
        cash.close_shift(cashier_ctx, shift_id=shift_id, denominations=denoms, variance_reason="")

    # Cashier with reason but no Manager PIN -> PermissionDeniedError
    with pytest.raises(PermissionDeniedError):
        cash.close_shift(cashier_ctx, shift_id=shift_id, denominations=denoms, variance_reason="Miscounted note")

    # Manager PIN approves variance close
    closed = cash.close_shift(
        cashier_ctx,
        shift_id=shift_id,
        denominations=denoms,
        variance_reason="Miscounted 200 note",
        approver_ctx=owner_ctx,
    )
    assert closed["shift"]["status"] == "CLOSED"
    assert closed["shift"]["variance_paisa"] == -pkr_to_paisa("200")
    assert closed["shift"]["approved_by"] == owner_ctx.user_id
    db.close_thread_connection()


def test_stk_01_blind_stocktake_submit_and_manager_variance_post(tmp_path: Path) -> None:
    """STK-01: Blind mode hides expected quantities from counter; posting reconciles stock_balances to ledger."""
    _paths, db, _ws, _auth, _settings, prod, inv, _sales, cash, _reports, owner_ctx, _cashier_ctx, inv_ctx = _bootstrap_part10(tmp_path)

    cat_sheet = _cat_id(prod, "Cotton Printed")
    _, v_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Percale Queen Sheet",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("2500"),
    )
    inv.adjust_stock(
        owner_ctx, variant_id=v_id, delta_qty="10", reason="Opening load", unit_cost_paisa=pkr_to_paisa("1500")
    )

    # Inventory Op creates blind count
    count_doc = cash.create_stock_count(inv_ctx, location_code="SELLABLE", blind=True, variant_ids=[v_id])
    cid = int(count_doc["id"])
    assert count_doc["count_no"].startswith("ST-")
    assert count_doc["lines"][0]["expected_base_milli"] is None
    assert count_doc["lines"][0]["variance_base_milli"] is None

    # Inventory Op records physical count = 8 (deficit of -2)
    after_rec = cash.record_counted_qty(inv_ctx, count_id=cid, variant_id=v_id, counted_qty="8")
    assert after_rec["status"] == "COUNTING"
    assert after_rec["lines"][0]["expected_base_milli"] is None

    submitted = cash.submit_stock_count(inv_ctx, cid)
    assert submitted["status"] == "PENDING_APPROVAL"

    # Inventory Op lacks inventory.approve_count -> blocked without manager approver
    with pytest.raises(PermissionDeniedError):
        cash.approve_and_post_stock_count(inv_ctx, cid)

    posted = cash.approve_and_post_stock_count(inv_ctx, cid, approver_ctx=owner_ctx)
    assert posted["status"] == "POSTED"
    assert posted["lines"][0]["variance_base_milli"] == -2000

    assert inv.get_stock_balance(v_id)["on_hand_milli"] == 8000
    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()


def test_all_24_reports_rbac_profit_masking_and_exports(tmp_path: Path) -> None:
    """RPT-01, SEC-05, E2E-16: Execute all 24 SQL reports, enforce profit RBAC masking, and export CSV/PDF."""
    paths, db, _ws, _auth, _settings, prod, inv, sales, cash, reports, owner_ctx, cashier_ctx, _inv_ctx = _bootstrap_part10(tmp_path)

    cash.open_shift(cashier_ctx, opening_float_paisa=pkr_to_paisa("1000"))

    cat_sheet = _cat_id(prod, "Cotton Printed")
    _, v_id, sku = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="King Bedsheet Pack",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("4000"),
    )
    inv.adjust_stock(
        owner_ctx, variant_id=v_id, delta_qty="10", reason="Opening stock", unit_cost_paisa=pkr_to_paisa("2200")
    )

    cart = CartState(
        lines=[
            CartLine(
                variant_id=v_id,
                sku=sku,
                product_name="King Bedsheet Pack",
                unit_id=2,
                unit_code="SET",
                is_continuous=False,
                qty_milli=2000,
                unit_rate_paisa=pkr_to_paisa("4000"),
                catalog_unit_rate_paisa=pkr_to_paisa("4000"),
                min_price_paisa=0,
            )
        ]
    )
    sales.checkout(
        cashier_ctx,
        cart=cart,
        tenders=[TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("8000"))],
    )

    # SEC-05: Cashier Dashboard hides gross profit; Owner sees gross profit
    cashier_kpi = reports.get_dashboard_kpis(cashier_ctx)
    assert cashier_kpi["profit_visible"] is False
    assert cashier_kpi["gross_profit_today_paisa"] is None

    owner_kpi = reports.get_dashboard_kpis(owner_ctx)
    assert owner_kpi["profit_visible"] is True
    assert owner_kpi["gross_profit_today_paisa"] == pkr_to_paisa("3600")  # (4000 - 2200) * 2

    # SEC-05: Cashier blocked on R04 Margin & Profit and gets masked cost on R11 Stock Valuation
    with pytest.raises(PermissionDeniedError):
        reports.run_report(cashier_ctx, "R04")

    r11_cashier = reports.run_report(cashier_ctx, "R11")
    assert r11_cashier.profit_masked is True
    assert r11_cashier.rows[0]["wac_cost_paisa"] is None

    # Owner executes all 24 SQL reports cleanly
    for defn in REPORT_CATALOG:
        res = reports.run_report(owner_ctx, defn.code)
        assert res.code == defn.code
        assert list(res.columns) == list(defn.columns)

    r04_owner = reports.run_report(owner_ctx, "R04")
    assert r04_owner.summary["gross_profit_paisa"] == pkr_to_paisa("3600")

    # Export CSV (UTF-8-SIG BOM) & Vector PDF (%PDF-1.4)
    csv_path = reports.export_report_csv(owner_ctx, r04_owner, output_path=paths.exports_dir / "r04.csv")
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
    pdf_path = reports.export_report_pdf(owner_ctx, r04_owner, output_path=paths.exports_dir / "r04.pdf")
    assert pdf_path.read_bytes().startswith(b"%PDF-1.4")
    db.close_thread_connection()
