"""POS Cart Calculation, Tax Engine, Keyboard Enter-Chain, and Hold/Resume tests (Part 5)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.config.errors import ValidationError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.domain.cart import CartCalculator, CartLine, CartState
from app.domain.money import format_money_pkr, pkr_to_paisa
from app.domain.pos_workflow import CartFocusStateMachine, WorkflowStage
from app.domain.tax import compute_line_tax
from app.services.auth_service import AuthService
from app.services.hold_service import HoldService
from app.services.settings_service import SettingsService


def _line(
    vid: int,
    sku: str,
    *,
    qty_milli: int = 1000,
    rate_pkr: str = "1000",
    min_pkr: str = "500",
    line_disc_mode: str = "FIXED",
    line_disc_value: int = 0,
    tax_bps: int = 0,
    tax_mode: str = "EXCLUSIVE",
    unit_code: str = "SET",
    is_continuous: bool = False,
) -> CartLine:
    rate = pkr_to_paisa(rate_pkr)
    return CartLine(
        variant_id=vid,
        sku=sku,
        product_name=f"Item {sku}",
        unit_id=2 if unit_code == "SET" else 6,
        unit_code=unit_code,
        is_continuous=is_continuous,
        qty_milli=qty_milli,
        unit_rate_paisa=rate,
        catalog_unit_rate_paisa=rate,
        min_price_paisa=pkr_to_paisa(min_pkr),
        line_disc_mode=line_disc_mode,
        line_disc_value=line_disc_value,
        tax_rate_bps=tax_bps,
        tax_mode=tax_mode,
    )


def test_ut_03_tax_engine_exclusive_and_inclusive_penny_exact() -> None:
    """UT-03: EXCLUSIVE and INCLUSIVE tax math uses Decimal ROUND_HALF_UP with zero paisa discrepancy."""
    exc = compute_line_tax(pkr_to_paisa("1000"), tax_rate_bps=1800, tax_mode="EXCLUSIVE")
    assert exc.taxable_net_paisa == pkr_to_paisa("1000")
    assert exc.tax_paisa == pkr_to_paisa("180")
    assert exc.gross_total_paisa == pkr_to_paisa("1180")

    inc = compute_line_tax(pkr_to_paisa("1180"), tax_rate_bps=1800, tax_mode="INCLUSIVE")
    assert inc.taxable_net_paisa == pkr_to_paisa("1000")
    assert inc.tax_paisa == pkr_to_paisa("180")
    assert inc.gross_total_paisa == pkr_to_paisa("1180")

    # Arbitrary prime paisa amount retains exact sum invariant net + tax == gross
    odd_inc = compute_line_tax(123457, tax_rate_bps=1800, tax_mode="INCLUSIVE")
    assert odd_inc.taxable_net_paisa + odd_inc.tax_paisa == odd_inc.gross_total_paisa == 123457

    assert format_money_pkr(pkr_to_paisa("4599.60"), decimals=0) == "Rs. 4,600"


def test_at_02_ut_04_penny_exact_largest_remainder_proration() -> None:
    """AT-02 & UT-04: Order discount prorates across lines with exact paisa conservation."""
    cart = CartState()
    cart.add_or_increment_line(_line(1, "1001", qty_milli=1000, rate_pkr="100.00"))
    cart.add_or_increment_line(_line(2, "1002", qty_milli=1000, rate_pkr="100.00"))
    cart.add_or_increment_line(_line(3, "1003", qty_milli=1000, rate_pkr="100.00"))
    cart.order_disc_mode = "FIXED"
    cart.order_disc_value = 100  # Rs. 1.00 = 100 paisa split across 3 equal lines -> 34 + 33 + 33

    calc = CartCalculator.compute(cart)
    allocs = [ln.order_disc_alloc_paisa for ln in calc.lines]
    assert sum(allocs) == 100
    assert sorted(allocs) == [33, 33, 34]
    assert calc.subtotal_paisa - calc.line_disc_paisa - calc.order_disc_paisa + calc.tax_paisa == calc.grand_total_paisa
    assert calc.grand_total_paisa == 29900


def test_cart_01_to_cart_06_rules_policies_and_thresholds() -> None:
    """CART-01..06: Duplicate scan policies, discrete unit validation, min price pin, cashier discount cap, max cap."""
    cart = CartState()
    # CART-02: INCREMENT_QTY merges matching variants; NEW_LINE appends separate row
    cart.add_or_increment_line(_line(1, "1001", qty_milli=1000, rate_pkr="2000"), duplicate_policy="INCREMENT_QTY")
    cart.add_or_increment_line(_line(1, "1001", qty_milli=2000, rate_pkr="2000"), duplicate_policy="INCREMENT_QTY")
    assert len(cart.lines) == 1
    assert cart.lines[0].qty_milli == 3000

    cart.add_or_increment_line(_line(1, "1001", qty_milli=1000, rate_pkr="2000"), duplicate_policy="NEW_LINE")
    assert len(cart.lines) == 2

    # CART-01: Fractional qty disallowed on discrete SET unit
    bad_cart = CartState(lines=[_line(2, "1002", qty_milli=1500, unit_code="SET", is_continuous=False)])
    with pytest.raises(ValidationError, match="discrete"):
        CartCalculator.compute(bad_cart)

    # CART-04: Min price breach requires override PIN
    cart_min = CartState(lines=[_line(3, "1003", rate_pkr="1200", min_pkr="1500")])
    calc_min = CartCalculator.compute(cart_min, enforce_min_price_global=True)
    assert calc_min.requires_min_price_pin is True

    # CART-05 & CART-06: Cashier max discount cap (5%) and store hard ceiling (25%)
    cart_disc = CartState(lines=[_line(4, "1004", rate_pkr="10000")])
    cart_disc.order_disc_mode = "PCT"
    cart_disc.order_disc_value = 1000  # 10% -> exceeds 5% cashier cap, within 25% ceiling, disc = Rs.1000
    calc_disc = CartCalculator.compute(
        cart_disc,
        cashier_max_disc_pct=Decimal("5.0"),
        max_total_disc_pct=Decimal("25.0"),
        require_reason_above_paisa=pkr_to_paisa("500"),
    )
    assert calc_disc.requires_discount_pin is True
    assert calc_disc.requires_discount_reason is True
    assert calc_disc.exceeds_max_discount_cap is False

    cart_disc.order_disc_value = 3000  # 30% -> exceeds 25% hard ceiling
    assert CartCalculator.compute(cart_disc, max_total_disc_pct=Decimal("25.0")).exceeds_max_discount_cap is True


def test_kb_01_to_kb_07_enter_chain_and_escape_ladder() -> None:
    """KB-01..KB-07: v3.3 default PRICE_DISC_BILL vs legacy QTY_PRICE_DISC_BILL and Esc ladder."""
    # Default PRICE_DISC_BILL
    sm = CartFocusStateMachine(enter_chain_mode="PRICE_DISC_BILL", include_qty_disc=False)
    assert sm.stage == WorkflowStage.IDLE_SEARCH
    assert sm.on_item_added(0, is_roll_fabric=False) == WorkflowStage.UNIT_PRICE  # KB-01 -> S2
    assert sm.on_stage_enter_commit() == WorkflowStage.ORDER_DISCOUNT  # KB-03 -> S3
    assert sm.on_stage_enter_commit() == WorkflowStage.CHECKOUT_DIALOG  # S3 -> S11
    assert sm.on_stage_enter_commit() == WorkflowStage.IDLE_SEARCH  # KB-06 -> S0

    # KB-04: Enter on empty search with items jumps straight to S3
    assert sm.on_enter_from_empty_search(has_cart_items=True) == WorkflowStage.ORDER_DISCOUNT

    # KB-07: Esc ladder S11 -> S3, edit stage -> S0
    sm.open_checkout(has_cart_items=True)
    assert sm.stage == WorkflowStage.CHECKOUT_DIALOG
    assert sm.on_escape() == WorkflowStage.ORDER_DISCOUNT
    assert sm.on_escape() == WorkflowStage.IDLE_SEARCH

    # KB-05: Legacy QTY_PRICE_DISC_BILL pauses at Qty first
    legacy = CartFocusStateMachine(enter_chain_mode="QTY_PRICE_DISC_BILL", include_qty_disc=False)
    assert legacy.on_item_added(0) == WorkflowStage.QTY  # S1
    assert legacy.on_stage_enter_commit() == WorkflowStage.UNIT_PRICE  # S2
    assert legacy.on_stage_enter_commit() == WorkflowStage.ORDER_DISCOUNT  # S3


def test_e2e_14_17_hold_and_resume_cart_persistence(tmp_path: Path) -> None:
    """E2E-14 & E2E-17: Hold cart allocates HLD-1001+, serializes state, resumes identically, and removes held row."""
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Moon Bedding",
        owner_username="owner",
        owner_full_name="Owner",
        owner_password="OwnerPass#123",
        owner_pin="4321",
    )
    holds = HoldService(db, auth, settings, ws)

    cart = CartState(customer_id=1, customer_name="Walk-In Customer", price_tier="WHOLESALE")
    cart.add_or_increment_line(_line(10, "1001", qty_milli=2000, rate_pkr="3500"))
    cart.order_disc_mode = "FIXED"
    cart.order_disc_value = pkr_to_paisa("200")

    parked = holds.hold_cart(owner_ctx, cart, label="Mrs. Tariq Phone 0300")
    assert parked["hold_no"] == "HLD-1001"
    active_holds = holds.list_held_carts(owner_ctx)
    assert len(active_holds) == 1

    resumed = holds.resume_held_cart(owner_ctx, hold_id=parked["id"])
    assert resumed.price_tier == "WHOLESALE"
    assert resumed.order_disc_value == pkr_to_paisa("200")
    assert len(resumed.lines) == 1
    assert resumed.lines[0].qty_milli == 2000
    assert holds.list_held_carts(owner_ctx) == []
    db.close_thread_connection()
