"""Returns, Store Credits, Quotations, Advance Bookings, Stitching, Deliveries & Khata Tests (Part 9)."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from app.config.errors import StockUnavailableError, ValidationError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.domain.cart import CartLine, CartState
from app.domain.money import pkr_to_paisa
from app.domain.quantity import to_milli
from app.services.auth_service import AuthService
from app.services.inventory_service import InventoryService
from app.services.order_service import (
    OrderService,
    QuoteLineInput,
    SalesOrderLineInput,
    StitchingLineInput,
)
from app.services.product_service import ProductService
from app.services.return_service import ReturnService, SaleReturnLineInput
from app.services.sales_service import SalesService, TenderInput
from app.services.settings_service import SettingsService


def _bootstrap_part9(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Gulberg Textiles",
        owner_username="owner",
        owner_full_name="Owner",
        owner_password="OwnerPass#123",
        owner_pin="5678",
    )
    prod = ProductService(db, auth, settings)
    inv = InventoryService(db, auth, settings)
    sales = SalesService(db, auth, settings, inv, ws)
    ret = ReturnService(db, auth, settings, inv, ws)
    orders = OrderService(db, auth, settings, inv, sales, ws)

    cashier_id = auth.create_user(
        owner_ctx,
        username="cashier1",
        full_name="Cashier",
        password="CashierPass#123",
        pin="1111",
        role_codes=["CASHIER"],
    )
    cashier_ctx = auth.login_with_password("cashier1", "CashierPass#123")

    with db.transaction(immediate=True) as conn:
        cur = conn.execute(
            "INSERT INTO cash_sessions (workstation_id, opened_by, opening_float_paisa, status) VALUES (?, ?, 0, 'OPEN');",
            (ws.workstation_id, cashier_id),
        )
        shift_id = int(cur.lastrowid)
        set_uid = int(conn.execute("SELECT id FROM units WHERE code = 'SET';").fetchone()[0])
        mtr_uid = int(conn.execute("SELECT id FROM units WHERE code = 'MTR';").fetchone()[0])

    return db, auth, settings, prod, inv, sales, ret, orders, owner_ctx, cashier_ctx, shift_id, set_uid, mtr_uid


def _cat_id(prod: ProductService, name: str) -> int:
    for c in prod.list_categories():
        if c["name"] == name:
            return int(c["id"])
    raise AssertionError(f"Category {name!r} not found")


def test_at_10_e2e_03_cumulative_over_return_quarantine_cut_fabric_and_store_credit(tmp_path: Path) -> None:
    """AT-10 & E2E-03: Over-return prevention, DAMAGED->QUARANTINE, cut-fabric PIN+remnant roll, Store Credit flow."""
    db, _, _, prod, inv, sales, ret, orders, owner_ctx, cashier_ctx, _, set_uid, mtr_uid = _bootstrap_part9(tmp_path)

    cust_id = orders.create_customer(owner_ctx, name="Mrs. Qureshi", phone="03211112233", credit_limit_paisa=pkr_to_paisa("10000"))

    _, v_sheet, code_sheet = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Cotton Printed"),
        name_en="Embossed Sheet",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("3000"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_sheet, delta_qty="10", reason="Init", unit_cost_paisa=pkr_to_paisa("1800"))

    _, v_roll, code_roll = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Unstitched / Thaan Fabric"),
        name_en="Linen Roll",
        base_unit_code="MTR",
        item_type="ROLL_FABRIC",
        retail_price_paisa=pkr_to_paisa("400"),
    )
    roll_id, _ = inv.register_roll(owner_ctx, variant_id=v_roll, unit_code="MTR", original_length="20.000", unit_cost_paisa=pkr_to_paisa("250"))

    cart = CartState(
        customer_id=cust_id,
        lines=[
            CartLine(
                variant_id=v_sheet, sku=code_sheet, product_name="Embossed Sheet",
                unit_id=set_uid, unit_code="SET", is_continuous=False,
                qty_milli=to_milli("3"), unit_rate_paisa=pkr_to_paisa("3000"),
                catalog_unit_rate_paisa=pkr_to_paisa("3000"), min_price_paisa=0,
            ),
            CartLine(
                variant_id=v_roll, sku=code_roll, product_name="Linen Roll",
                unit_id=mtr_uid, unit_code="MTR", is_continuous=True,
                qty_milli=to_milli("5.000"), unit_rate_paisa=pkr_to_paisa("400"),
                catalog_unit_rate_paisa=pkr_to_paisa("400"), min_price_paisa=0,
                roll_id=roll_id,
            ),
        ],
    )
    sale_res = sales.checkout(
        cashier_ctx,
        cart,
        [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("11000"))],
        idempotency_key="ret-sale-1",
    )
    details = sales.get_sale_details(cashier_ctx, sale_res.sale_id)
    sl_sheet_id = int(details["lines"][0]["id"])
    sl_roll_id = int(details["lines"][1]["id"])

    # Return 2 sheets -> 1st return passes as STORE_CREDIT (Rs. 6,000)
    r1 = ret.create_sale_return(
        cashier_ctx,
        sale_id=sale_res.sale_id,
        lines=[SaleReturnLineInput(sale_line_id=sl_sheet_id, qty="2", disposition="DAMAGED")],
        settlement_mode="STORE_CREDIT",
        reason="1 damaged pack",
    )
    assert r1.refund_total_paisa == pkr_to_paisa("6000")
    assert r1.store_credit_id is not None

    # Attempt to return 2 more sheets (cumulative 4 > sold 3) -> MUST fail (AT-10)
    with pytest.raises(ValidationError, match="Over-return"):
        ret.create_sale_return(
            cashier_ctx,
            sale_id=sale_res.sale_id,
            lines=[SaleReturnLineInput(sale_line_id=sl_sheet_id, qty="2", disposition="RESTOCK")],
            settlement_mode="CASH_REFUND",
        )

    # Cut fabric return blocked for cashier without Manager PIN (ret.allow_cut_fabric_return=False)
    with pytest.raises(ValidationError, match="Manager PIN"):
        ret.create_sale_return(
            cashier_ctx,
            sale_id=sale_res.sale_id,
            lines=[SaleReturnLineInput(sale_line_id=sl_roll_id, qty="2.000", disposition="RESTOCK", measured_length="1.200")],
            settlement_mode="CASH_REFUND",
        )

    # Approve cut fabric return with Manager PIN -> spawns new REMNANT fabric_roll of 1.200 MTR
    r2 = ret.create_sale_return(
        cashier_ctx,
        sale_id=sale_res.sale_id,
        lines=[SaleReturnLineInput(sale_line_id=sl_roll_id, qty="2.000", disposition="RESTOCK", measured_length="1.200")],
        settlement_mode="CASH_REFUND",
        approver_pin_creds=("owner", "5678"),
    )
    assert r2.refund_total_paisa == pkr_to_paisa("800")

    # Verify DAMAGED sheet entered QUARANTINE, not SELLABLE; and Store Credit Rs. 6,000 is redeemable
    quar_bals = inv.get_stock_balances(owner_ctx, location_code="QUARANTINE")
    assert any(b["variant_id"] == v_sheet and b["on_hand_milli"] == to_milli("2") for b in quar_bals)
    rolls = inv.list_rolls(owner_ctx, variant_id=v_roll)
    assert any(r["status"] == "REMNANT" and r["remaining_length_milli"] == to_milli("1.200") for r in rolls)

    # Redeem Store Credit Rs. 3,000 on a new sheet purchase
    cart2 = CartState(
        customer_id=cust_id,
        lines=[
            CartLine(
                variant_id=v_sheet, sku=code_sheet, product_name="Embossed Sheet",
                unit_id=set_uid, unit_code="SET", is_continuous=False,
                qty_milli=to_milli("1"), unit_rate_paisa=pkr_to_paisa("3000"),
                catalog_unit_rate_paisa=pkr_to_paisa("3000"), min_price_paisa=0,
            )
        ],
    )
    sales.checkout(
        cashier_ctx,
        cart2,
        [TenderInput(method_code="STORE_CREDIT", amount_paisa=pkr_to_paisa("3000"))],
        idempotency_key="redeem-sc-1",
    )
    with db.read_only() as conn:
        avail = sales.repo.get_available_store_credit_paisa(conn, cust_id)
        assert avail == pkr_to_paisa("3000")
    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()


def test_e2e_07_08_quotations_and_advance_orders_reservation(tmp_path: Path) -> None:
    """E2E-07 & E2E-08: Quotation expiry/conversion + Advance Order stock reservation/release/completion."""
    db, _, _, prod, inv, _, _, orders, owner_ctx, cashier_ctx, _, _, _ = _bootstrap_part9(tmp_path)
    cust_id = orders.create_customer(owner_ctx, name="Bridal Boutique Client", phone="03005556677")

    _, v_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Bridal / Velvet"),
        name_en="Royal Velvet Bridal 10Pc",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("18000"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="2", reason="Opening", unit_cost_paisa=pkr_to_paisa("12000"))

    # Expired quote blocked & transitioned to EXPIRED
    q_exp_id, _ = orders.create_quotation(
        cashier_ctx,
        customer_id=cust_id,
        valid_until=(date.today() - timedelta(days=1)).isoformat(),
        lines=[QuoteLineInput(variant_id=v_id, qty="1", proposed_rate_paisa=pkr_to_paisa("18000"))],
    )
    with pytest.raises(ValidationError, match="expired"):
        orders.convert_quotation_to_sale(
            cashier_ctx,
            quotation_id=q_exp_id,
            tenders=[TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("18000"))],
        )

    # Valid quote -> converts to Sale (stock 2 -> 1)
    q_id, q_no = orders.create_quotation(
        cashier_ctx,
        customer_id=cust_id,
        lines=[QuoteLineInput(variant_id=v_id, qty="1", proposed_rate_paisa=pkr_to_paisa("18000"))],
    )
    assert q_no == "QT-1002"
    res_q = orders.convert_quotation_to_sale(
        cashier_ctx,
        quotation_id=q_id,
        tenders=[TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("18000"))],
        idempotency_key="q-conv-1",
    )
    assert res_q.invoice_no == "INV-1001"

    # Now only 1 left in stock. Advance order reserves 1 -> attempting second reservation fails cleanly!
    so_id, so_no = orders.create_sales_order(
        cashier_ctx,
        customer_id=cust_id,
        lines=[SalesOrderLineInput(variant_id=v_id, qty="1", agreed_rate_paisa=pkr_to_paisa("18000"))],
        reserve_stock=True,
        deposit_paisa=pkr_to_paisa("5000"),
    )
    assert so_no == "SO-1001"
    with pytest.raises(StockUnavailableError):
        orders.create_sales_order(
            cashier_ctx,
            customer_id=cust_id,
            lines=[SalesOrderLineInput(variant_id=v_id, qty="1", agreed_rate_paisa=pkr_to_paisa("18000"))],
            reserve_stock=True,
        )

    # Complete SO -> releases reservation & posts final invoice (stock 1 -> 0, reserved -> 0)
    orders.complete_sales_order(
        cashier_ctx,
        order_id=so_id,
        tenders=[TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("18000"))],
        idempotency_key="so-comp-1",
    )
    bals = inv.get_stock_balances(owner_ctx, location_code="SELLABLE")
    assert bals[0]["on_hand_milli"] == 0 and bals[0]["reserved_milli"] == 0
    db.close_thread_connection()


def test_e2e_09_10_11_12_stitching_measurements_cod_delivery_and_khata_receipt(tmp_path: Path) -> None:
    """E2E-09..12: Versioned measurements, Stitching job fabric cut, Delivery COD reconciliation, and Khata RCP payment."""
    db, auth, settings, prod, inv, sales, _, orders, owner_ctx, cashier_ctx, shift_id, set_uid, _ = _bootstrap_part9(tmp_path)
    settings.set(owner_ctx, "stch.require_measurement_profile", True)

    cust_id = orders.create_customer(
        owner_ctx,
        name="Tariq Builders",
        phone="03009876543",
        credit_limit_paisa=pkr_to_paisa("20000"),
        payment_terms_days=15,
    )
    m_id1, ver1 = orders.add_measurement_profile(
        owner_ctx, customer_id=cust_id, template_type="CURTAIN", measurements={"width_in": 60, "drop_in": 96}
    )
    _, ver2 = orders.add_measurement_profile(
        owner_ctx, customer_id=cust_id, template_type="CURTAIN", measurements={"width_in": 64, "drop_in": 98}
    )
    assert (ver1, ver2) == (1, 2)

    _, v_fabric, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Curtains & Home Drapes"),
        name_en="Blackout Curtain Cloth",
        base_unit_code="MTR",
        item_type="ROLL_FABRIC",
        retail_price_paisa=pkr_to_paisa("900"),
    )
    fabric_roll_id, _ = inv.register_roll(owner_ctx, variant_id=v_fabric, unit_code="MTR", original_length="30.000", unit_cost_paisa=pkr_to_paisa("550"))

    # Missing measurement blocked when stch.require_measurement_profile=True
    with pytest.raises(ValidationError, match="measurement"):
        orders.create_stitching_order(
            owner_ctx,
            customer_id=cust_id,
            lines=[StitchingLineInput(line_kind="LABOUR", rate_paisa=pkr_to_paisa("1500"))],
            measurement_profile_id=None,
        )

    # Create stitching job cutting 8.000 MTR directly from thaan roll
    stch_id, stch_no = orders.create_stitching_order(
        owner_ctx,
        customer_id=cust_id,
        measurement_profile_id=m_id1,
        lines=[
            StitchingLineInput(line_kind="FABRIC_ISSUED", variant_id=v_fabric, qty="8.000", rate_paisa=pkr_to_paisa("900"), roll_id=fabric_roll_id),
            StitchingLineInput(line_kind="LABOUR", rate_paisa=pkr_to_paisa("1200")),
        ],
        labour_charge_paisa=pkr_to_paisa("1200"),
        advance_paid_paisa=pkr_to_paisa("2000"),
    )
    assert stch_no == "STCH-1001"
    orders.update_stitching_status(owner_ctx, stch_id, "IN_PROGRESS")
    orders.update_stitching_status(owner_ctx, stch_id, "READY")
    orders.update_stitching_status(owner_ctx, stch_id, "DELIVERED")
    assert inv.list_rolls(owner_ctx, variant_id=v_fabric)[0]["remaining_length_milli"] == to_milli("22.000")

    # Credit Sale + COD Delivery Dispatch + COD Cash Reconciliation + Khata Receipt (E2E-11 & E2E-12)
    _, v_sheet, c_sheet = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Cotton Printed"),
        name_en="Hotel White Sheet",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("5000"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_sheet, delta_qty="10", reason="Init", unit_cost_paisa=pkr_to_paisa("3000"))

    khata_cart = CartState(
        customer_id=cust_id,
        lines=[
            CartLine(
                variant_id=v_sheet, sku=c_sheet, product_name="Hotel White Sheet",
                unit_id=set_uid, unit_code="SET", is_continuous=False,
                qty_milli=to_milli("2"), unit_rate_paisa=pkr_to_paisa("5000"),
                catalog_unit_rate_paisa=pkr_to_paisa("5000"), min_price_paisa=0,
            )
        ],
    )
    s_res = sales.checkout(
        cashier_ctx,
        khata_cart,
        [TenderInput(method_code="CUSTOMER_CREDIT", amount_paisa=pkr_to_paisa("10000"))],
        idempotency_key="khata-deliv-1",
    )
    assert orders.get_customer(cashier_ctx, cust_id)["receivable_paisa"] == pkr_to_paisa("10000")

    # Delivery COD dispatch (Rs. 2,500 COD fee or partial COD)
    del_id, del_no = orders.create_delivery(
        owner_ctx,
        sale_id=s_res.sale_id,
        recipient_name="Site Office",
        recipient_phone="03009876543",
        address="Plot 12 Gulberg",
        courier="TCS",
        cod_amount_paisa=pkr_to_paisa("2500"),
    )
    assert del_no == "DEL-1001"
    orders.update_delivery_status(owner_ctx, del_id, status="DISPATCHED", note="Rider departed")
    orders.update_delivery_status(owner_ctx, del_id, status="DELIVERED", note="Signed by guard")
    orders.reconcile_cod_delivery(owner_ctx, del_id)

    # Khata payment receipt clears Rs. 10,000 balance cleanly
    _, rcp_no = orders.receive_customer_payment(
        cashier_ctx,
        customer_id=cust_id,
        amount_paisa=pkr_to_paisa("10000"),
        source="CASH",
    )
    assert rcp_no == "RCP-1001"
    assert orders.get_customer(cashier_ctx, cust_id)["receivable_paisa"] == 0

    with db.read_only() as conn:
        drawer_sum = conn.execute(
            "SELECT COALESCE(SUM(amount_paisa), 0) FROM cash_movements WHERE session_id = ? AND direction = 'IN';",
            (shift_id,),
        ).fetchone()[0]
        assert int(drawer_sum) == pkr_to_paisa("12500")  # 2,500 COD + 10,000 Khata RCP

    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()
