"""Inventory, Milli-Unit Conversion, Thaan Rolls, and Bundle BOM tests (AT-01, AT-03, UT-02, E2E-05, E2E-06)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.config.errors import StockUnavailableError, ValidationError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.domain.money import pkr_to_paisa
from app.services.auth_service import AuthService
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService


def _bootstrap_inventory(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Silk Route Textiles",
        owner_username="owner",
        owner_full_name="Owner",
        owner_password="OwnerPass#123",
        owner_pin="5678",
    )
    prod = ProductService(db, auth, settings)
    inv = InventoryService(db, auth, settings)
    return db, auth, settings, prod, inv, owner_ctx


def _cat_id(prod: ProductService, name: str) -> int:
    for c in prod.list_categories():
        if c["name"] == name:
            return int(c["id"])
    raise AssertionError(f"Category {name!r} not found")


def test_ut_02_explicit_gaz_to_meter_conversion_only(tmp_path: Path) -> None:
    """UT-02: Implicit GAZ <-> MTR conversion is blocked until explicit unit_conversions row exists."""
    db, _, _, prod, inv, owner_ctx = _bootstrap_inventory(tmp_path)

    # Identical unit passes directly
    assert inv.convert_qty(owner_ctx, qty=Decimal("5.250"), from_unit_code="MTR", to_unit_code="MTR") == Decimal("5.250")

    # Implicit GAZ -> MTR must fail cleanly
    with pytest.raises(ValidationError, match="No explicit unit conversion"):
        inv.convert_qty(owner_ctx, qty=Decimal("10"), from_unit_code="GAZ", to_unit_code="MTR")

    # Configure explicit conversion: 1 GAZ = 0.9144 MTR
    inv.register_unit_conversion(owner_ctx, from_unit_code="GAZ", to_unit_code="MTR", factor=Decimal("0.9144"))
    meters = inv.convert_qty(owner_ctx, qty=Decimal("10"), from_unit_code="GAZ", to_unit_code="MTR")
    assert meters == Decimal("9.144")
    db.close_thread_connection()


def test_at_01_stock_balance_invariants_transfers_and_reconciliation(tmp_path: Path) -> None:
    """AT-01: Stock movements & balances stay 100% reconciled; transfers and negative-stock toggle behave deterministically."""
    db, _, settings, prod, inv, owner_ctx = _bootstrap_inventory(tmp_path)
    cat_sheet = _cat_id(prod, "Cotton Printed")

    _, v_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Standard Sheet",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("3500"),
    )

    # Cannot deduct from zero balance when allow_negative_stock = False
    with pytest.raises(StockUnavailableError):
        inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="-2", reason="Attempt bad deduction")

    # Positive adjustment + transfer SELLABLE -> QUARANTINE
    inv.adjust_stock(
        owner_ctx,
        variant_id=v_id,
        delta_qty="10",
        reason="Opening count",
        unit_cost_paisa=pkr_to_paisa("2000"),
    )
    inv.transfer_location(
        owner_ctx,
        variant_id=v_id,
        qty="2",
        from_location_code="SELLABLE",
        to_location_code="QUARANTINE",
        reason="Damaged box",
    )

    sell_bal = inv.get_stock_balances(owner_ctx, location_code="SELLABLE")
    quar_bal = inv.get_stock_balances(owner_ctx, location_code="QUARANTINE")
    assert sell_bal[0]["on_hand_milli"] == 8000
    assert quar_bal[0]["on_hand_milli"] == 2000
    assert inv.reconcile_balances(owner_ctx) == []

    # Toggle allow_negative_stock ON and deduct 10 sets from 8 remaining -> on_hand = -2000, still 0 drift!
    settings.save_settings(owner_ctx, {"pos.allow_negative_stock": True})
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="-10", reason="Negative-stock dispatch")
    assert inv.get_stock_balances(owner_ctx, location_code="SELLABLE")[0]["on_hand_milli"] == -2000
    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()


def test_at_03_e2e_05_thaan_roll_cut_remnant_and_waste_lifecycle(tmp_path: Path) -> None:
    """AT-03 & E2E-05: 40m thaan roll -> 38.750m cut transitions to REMNANT -> 1.250m waste transitions to EXHAUSTED."""
    db, _, _, prod, inv, owner_ctx = _bootstrap_inventory(tmp_path)
    cat_fabric = _cat_id(prod, "Cotton Poplin")

    _, roll_var_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_fabric,
        name_en="Egyptian Poplin Width 90",
        item_type="ROLL_FABRIC",
        base_unit_code="MTR",
        retail_price_paisa=pkr_to_paisa("850"),
    )

    roll_id, roll_code = inv.register_roll(
        owner_ctx,
        variant_id=roll_var_id,
        original_length="40.000",
        unit_code="MTR",
        unit_cost_paisa=pkr_to_paisa("500"),
        mill_lot="LOT-77A",
    )
    assert roll_code == "RL-1001"
    assert inv.get_stock_balances(owner_ctx, location_code="SELLABLE")[0]["on_hand_milli"] == 40000

    # Cut 38.750m -> remaining 1.250m (< 1.500m threshold) -> auto REMNANT
    status1 = inv.cut_roll(owner_ctx, roll_id=roll_id, cut_length="38.750", reason="Customer curtain order")
    assert status1 == "REMNANT"
    rolls = inv.list_rolls(owner_ctx, variant_id=roll_var_id, include_exhausted=True)
    assert rolls[0]["remaining_length_milli"] == 1250
    assert rolls[0]["status"] == "REMNANT"
    assert inv.get_stock_balances(owner_ctx, location_code="SELLABLE")[0]["on_hand_milli"] == 1250

    # Attempt over-cut must fail safely
    with pytest.raises(StockUnavailableError):
        inv.cut_roll(owner_ctx, roll_id=roll_id, cut_length="2.000", reason="Too long")

    # Log remaining 1.250m as end-piece waste -> auto EXHAUSTED
    status2 = inv.log_roll_waste(owner_ctx, roll_id=roll_id, waste_length="1.250", reason="End-of-thaan scrap")
    assert status2 == "EXHAUSTED"
    assert inv.list_rolls(owner_ctx, variant_id=roll_var_id, include_exhausted=False) == []
    assert len(inv.get_roll_movements(owner_ctx, roll_id)) == 3
    assert inv.get_stock_balances(owner_ctx, location_code="SELLABLE")[0]["on_hand_milli"] == 0
    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()


def test_e2e_06_virtual_and_preassembled_bundle_bom(tmp_path: Path) -> None:
    """E2E-06: Bundle BOM validation, virtual availability calculation, and atomic preassembled packing."""
    db, _, _, prod, inv, owner_ctx = _bootstrap_inventory(tmp_path)
    cat_sheet = _cat_id(prod, "Cotton Solid")
    cat_pillow = _cat_id(prod, "Standard Pillow Pair")

    _, sheet_vid, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Flat King Sheet",
        base_unit_code="PCS",
        retail_price_paisa=pkr_to_paisa("2500"),
    )
    _, pillow_vid, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_pillow,
        name_en="Matching Pillow Pair",
        base_unit_code="PAIR",
        retail_price_paisa=pkr_to_paisa("800"),
    )
    _, virtual_vid, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Virtual 3Pc Set",
        item_type="VIRTUAL_BUNDLE",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("3200"),
    )
    _, preasm_vid, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Gift Box 3Pc Set",
        item_type="PREASSEMBLED_BUNDLE",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("3500"),
    )

    with db.transaction(immediate=True) as conn:
        conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (pkr_to_paisa("1500"), sheet_vid))
        conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (pkr_to_paisa("400"), pillow_vid))

    inv.adjust_stock(owner_ctx, variant_id=sheet_vid, delta_qty="10", reason="Stock in", unit_cost_paisa=pkr_to_paisa("1500"))
    inv.adjust_stock(owner_ctx, variant_id=pillow_vid, delta_qty="5", reason="Stock in", unit_cost_paisa=pkr_to_paisa("400"))

    # 1 sheet + 1 pillow pair per set => bottleneck is 5 pillow pairs => max 5 bundles available
    inv.set_bundle_recipe(owner_ctx, bundle_variant_id=virtual_vid, components=[(sheet_vid, "1"), (pillow_vid, "1")])
    inv.set_bundle_recipe(owner_ctx, bundle_variant_id=preasm_vid, components=[(sheet_vid, "1"), (pillow_vid, "1")])

    with db.read_only() as conn:
        assert inv.get_virtual_bundle_available_milli(conn, virtual_vid) == 5000

    # Attempting to assemble 6 sets must fail atomically (pillow_vid only has 5) leaving sheet_vid untouched at 10
    with pytest.raises(StockUnavailableError):
        inv.assemble_bundle(owner_ctx, bundle_variant_id=preasm_vid, qty="6")
    assert prod.get_variant(owner_ctx, sheet_vid)["available_milli"] == 10000

    # Assemble 3 preassembled gift boxes -> sheet=7, pillow=2, preasm=3 with WAC = 1500+400 = Rs.1900
    inv.assemble_bundle(owner_ctx, bundle_variant_id=preasm_vid, qty="3")
    assert prod.get_variant(owner_ctx, sheet_vid)["available_milli"] == 7000
    assert prod.get_variant(owner_ctx, pillow_vid)["available_milli"] == 2000
    bundle_v = prod.get_variant(owner_ctx, preasm_vid)
    assert bundle_v["available_milli"] == 3000
    assert bundle_v["wac_cost_paisa"] == pkr_to_paisa("1900")
    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()
