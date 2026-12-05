"""Procurement, Moving WAC, Over-Receipt Tolerance, Supplier Khata & Purchase Return Tests (Part 8)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.config.errors import StockUnavailableError, ValidationError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.domain.money import pkr_to_paisa
from app.domain.quantity import to_milli
from app.services.auth_service import AuthService
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.services.purchase_service import (
    GrnLineInput,
    PurchaseOrderLineInput,
    PurchaseReturnLineInput,
    PurchaseService,
)
from app.services.settings_service import SettingsService


def _bootstrap_purchasing(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Faisalabad Looms",
        owner_username="owner",
        owner_full_name="Owner",
        owner_password="OwnerPass#123",
        owner_pin="5678",
    )
    prod = ProductService(db, auth, settings)
    inv = InventoryService(db, auth, settings)
    ps = PurchaseService(db, auth, settings, inv, ws)

    with db.transaction(immediate=True) as conn:
        cur = conn.execute(
            "INSERT INTO cash_sessions (workstation_id, opened_by, opening_float_paisa, status) VALUES (?, ?, ?, 'OPEN');",
            (ws.workstation_id, owner_ctx.user_id, pkr_to_paisa("50000")),
        )
        shift_id = int(cur.lastrowid)

    return db, auth, settings, prod, inv, ps, owner_ctx, shift_id


def _cat_id(prod: ProductService, name: str) -> int:
    for c in prod.list_categories():
        if c["name"] == name:
            return int(c["id"])
    raise AssertionError(f"Category {name!r} not found")


def test_at_07_moving_wac_landed_cost_and_po_tolerance(tmp_path: Path) -> None:
    """AT-07: Moving WAC incorporates landed_extra_paisa; PO tracks PARTIALLY_RECEIVED -> RECEIVED & blocks over-receipt."""
    db, _, settings, prod, inv, ps, owner_ctx, _ = _bootstrap_purchasing(tmp_path)
    sup_id = ps.create_supplier(owner_ctx, name="Nishat Textile Mills", payment_terms_days=30)

    _, v_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Cotton Printed"),
        name_en="Percale King 4Pc",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("3500"),
    )
    # Initial stock: 10 units @ WAC Rs. 1,000
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="10", reason="Opening stock", unit_cost_paisa=pkr_to_paisa("1000"))
    with db.transaction(immediate=True) as conn:
        conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (pkr_to_paisa("1000"), v_id))

    # PO for 10 units
    po_id, po_no = ps.create_purchase_order(
        owner_ctx,
        supplier_id=sup_id,
        lines=[PurchaseOrderLineInput(variant_id=v_id, ordered_qty="10", expected_unit_cost_paisa=pkr_to_paisa("1400"))],
        auto_approve=True,
    )
    assert po_no == "PO-1001"
    po = ps.get_purchase_order(owner_ctx, po_id)
    po_line_id = int(po["lines"][0]["id"])

    # Attempt over-receipt (11 > 10 when tolerance=0.0%) -> blocked!
    with pytest.raises(ValidationError, match="tolerance"):
        ps.receive_grn(
            owner_ctx,
            supplier_id=sup_id,
            purchase_id=po_id,
            lines=[
                GrnLineInput(
                    variant_id=v_id,
                    accepted_qty="11",
                    unit_cost_paisa=pkr_to_paisa("1400"),
                    purchase_line_id=po_line_id,
                )
            ],
        )

    # Partial receipt of 4 units @ Rs. 1,400 + Rs. 0 landed -> status PARTIALLY_RECEIVED
    ps.receive_grn(
        owner_ctx,
        supplier_id=sup_id,
        purchase_id=po_id,
        lines=[
            GrnLineInput(
                variant_id=v_id,
                accepted_qty="4",
                unit_cost_paisa=pkr_to_paisa("1400"),
                purchase_line_id=po_line_id,
            )
        ],
    )
    assert ps.get_purchase_order(owner_ctx, po_id)["status"] == "PARTIALLY_RECEIVED"

    # Remaining 6 units @ Rs. 1,400 + Rs. 200 freight landed -> Total value = 10*1000 + 10*1400 + 200 = 24,200 / 20 = Rs. 1,210!
    ps.receive_grn(
        owner_ctx,
        supplier_id=sup_id,
        purchase_id=po_id,
        lines=[
            GrnLineInput(
                variant_id=v_id,
                accepted_qty="6",
                rejected_qty="1",
                unit_cost_paisa=pkr_to_paisa("1400"),
                landed_extra_paisa=pkr_to_paisa("200"),
                purchase_line_id=po_line_id,
            )
        ],
    )
    assert ps.get_purchase_order(owner_ctx, po_id)["status"] == "RECEIVED"

    v_after = prod.get_variant(owner_ctx, v_id)
    assert v_after["wac_cost_paisa"] == pkr_to_paisa("1210")

    # On-hand sellable = 20 (1 rejected unit did NOT enter SELLABLE)
    bals = inv.get_stock_balances(owner_ctx, location_code="SELLABLE")
    assert bals[0]["on_hand_milli"] == to_milli("20")
    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()


def test_it_08_supplier_bills_grn_guard_payments_and_purchase_return(tmp_path: Path) -> None:
    """IT-08: pur.require_grn_for_bill gating, unique bill number, FIFO payment allocation & DEBIT_NOTE return."""
    db, _, _, prod, inv, ps, owner_ctx, shift_id = _bootstrap_purchasing(tmp_path)
    sup_id = ps.create_supplier(owner_ctx, name="Sitara Fabrics", opening_payable_paisa=pkr_to_paisa("1000"))

    _, v_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Cotton Printed"),
        name_en="Floral Double",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("2800"),
    )

    # Cannot post supplier bill without GRN when pur.require_grn_for_bill=True
    with pytest.raises(ValidationError, match="GRN"):
        ps.post_purchase_invoice(
            owner_ctx,
            supplier_id=sup_id,
            supplier_bill_no="BILL-99",
            grn_id=None,
            subtotal_paisa=pkr_to_paisa("10000"),
        )

    grn_id, _ = ps.receive_grn(
        owner_ctx,
        supplier_id=sup_id,
        lines=[GrnLineInput(variant_id=v_id, accepted_qty="10", unit_cost_paisa=pkr_to_paisa("1000"))],
    )
    pinv_id, pinv_no = ps.post_purchase_invoice(
        owner_ctx,
        supplier_id=sup_id,
        supplier_bill_no="SF-7701",
        grn_id=grn_id,
        subtotal_paisa=pkr_to_paisa("10000"),
        freight_paisa=pkr_to_paisa("500"),
    )
    assert pinv_no == "PINV-1001"

    # Duplicate supplier_bill_no per supplier blocked by UNIQUE constraint
    with pytest.raises(sqlite3.IntegrityError):
        ps.post_purchase_invoice(
            owner_ctx,
            supplier_id=sup_id,
            supplier_bill_no="SF-7701",
            grn_id=grn_id,
            subtotal_paisa=pkr_to_paisa("10000"),
        )

    # Total payable = 1,000 opening + 10,500 bill = Rs. 11,500
    assert ps.get_supplier_payable(owner_ctx, sup_id) == pkr_to_paisa("11500")

    # Pay Rs. 4,500 via CASH -> drawer OUT logged, invoice paid_paisa=4,500, payable=7,000
    ps.pay_supplier(owner_ctx, supplier_id=sup_id, amount_paisa=pkr_to_paisa("4500"), source="CASH")
    assert ps.get_supplier_payable(owner_ctx, sup_id) == pkr_to_paisa("7000")

    # Return 2 defective units via DEBIT_NOTE @ Rs. 1,000 -> stock=8, payable reduced by Rs. 2,000 -> Rs. 5,000
    _, pr_no = ps.create_purchase_return(
        owner_ctx,
        supplier_id=sup_id,
        original_grn_id=grn_id,
        original_pinv_id=pinv_id,
        lines=[PurchaseReturnLineInput(variant_id=v_id, qty="2", unit_cost_paisa=pkr_to_paisa("1000"))],
        settlement_mode="DEBIT_NOTE",
        reason="Stained dye batch",
    )
    assert pr_no == "PR-1001"
    assert ps.get_supplier_payable(owner_ctx, sup_id) == pkr_to_paisa("5000")
    assert inv.get_stock_balances(owner_ctx, location_code="SELLABLE")[0]["on_hand_milli"] == to_milli("8")

    with db.read_only() as conn:
        cash_out = conn.execute(
            "SELECT direction, amount_paisa FROM cash_movements WHERE session_id = ?;", (shift_id,)
        ).fetchall()
        assert [(r["direction"], int(r["amount_paisa"])) for r in cash_out] == [("OUT", pkr_to_paisa("4500"))]

    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()


def test_e2e_04_thaan_roll_grn_receiving_and_landed_cost_wac(tmp_path: Path) -> None:
    """E2E-04: Receiving ROLL_FABRIC via GRN spawns physical thaan rolls with exact landed cost & zero double-count."""
    db, _, _, prod, inv, ps, owner_ctx, _ = _bootstrap_purchasing(tmp_path)
    sup_id = ps.create_supplier(owner_ctx, name="Chenab Mills")

    _, v_roll, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=_cat_id(prod, "Unstitched / Thaan Fabric"),
        name_en="Cotton Satin 60in",
        base_unit_code="MTR",
        item_type="ROLL_FABRIC",
        retail_price_paisa=pkr_to_paisa("650"),
    )

    # Receive 50 MTR across 2 physical thaan rolls (25.000 + 25.000) @ Rs. 400 + Rs. 1,000 freight = Rs. 420/MTR effective cost
    ps.receive_grn(
        owner_ctx,
        supplier_id=sup_id,
        lines=[
            GrnLineInput(
                variant_id=v_roll,
                accepted_qty="50.000",
                unit_cost_paisa=pkr_to_paisa("400"),
                landed_extra_paisa=pkr_to_paisa("1000"),
                roll_lengths=("25.000", "25.000"),
                roll_unit_code="MTR",
                mill_lot="LOT-882",
            )
        ],
    )

    rolls = inv.list_rolls(owner_ctx, variant_id=v_roll)
    assert len(rolls) == 2
    assert [r["roll_code"] for r in rolls] == ["RL-1001", "RL-1002"]
    assert all(r["unit_cost_paisa"] == pkr_to_paisa("420") for r in rolls)
    assert prod.get_variant(owner_ctx, v_roll)["wac_cost_paisa"] == pkr_to_paisa("420")

    # Stock balance equals exactly 50.000 MTR (zero double counting!)
    sell_bal = inv.get_stock_balances(owner_ctx, location_code="SELLABLE")
    assert sell_bal[0]["on_hand_milli"] == to_milli("50.000")
    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()
