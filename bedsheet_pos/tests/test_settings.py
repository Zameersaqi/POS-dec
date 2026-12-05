"""Comprehensive Settings Registry & Service tests (ST-01..ST-14, SET-01..SET-04)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config.errors import PermissionDeniedError, SettingsConcurrencyError, ValidationError
from app.config.paths import resolve_app_paths
from app.config.settings_registry import CATEGORIES, PARENT_GROUPS, SettingsRegistry
from app.config.workstation import WorkstationIdentity, load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.services.auth_service import AuthService
from app.services.settings_service import SettingsService


def _setup_env(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Royal Loom Textiles",
        urdu_name="رائل لوم ٹیکسٹائلز",
        owner_username="admin",
        owner_full_name="Owner Admin",
        owner_password="AdminPassword#1",
        owner_pin="1234",
    )
    return paths, db, ws, auth, settings, owner_ctx


def test_registry_has_all_36_categories_and_9_groups() -> None:
    """Verify full Section 18.1-18.3 registry coverage across 9 parent groups and 36 categories."""
    reg = SettingsRegistry()
    assert len(PARENT_GROUPS) == 9
    assert len(CATEGORIES) == 36
    for cat_id in range(1, 37):
        assert len(reg.by_category(cat_id)) >= 1
    assert reg.get("pos.enter_chain_mode").default_value == "PRICE_DISC_BILL"
    assert reg.get("reg.currency_decimals").default_value == 0


def test_st_01_shop_profile_persisted_and_synced_across_restart(tmp_path: Path) -> None:
    """ST-01: Shop name, Urdu heading, and tagline persist in shop_profile and survive service reload."""
    paths, db, ws, auth, settings, owner_ctx = _setup_env(tmp_path)
    settings.save_settings(
        owner_ctx,
        {
            "shop.name": "Lahore Linen House",
            "shop.urdu_name": "لاہور لینن ہاؤس",
            "shop.tagline": "Fine Egyptian Cotton",
        },
        reason="Update branding",
    )

    reloaded = SettingsService(db, auth, ws, paths=paths)
    assert reloaded.get("shop.name") == "Lahore Linen House"
    assert reloaded.get("shop.urdu_name") == "لاہور لینن ہاؤس"
    with db.read_only() as conn:
        prof = reloaded.repo.get_shop_profile(conn)
        assert prof["shop_name"] == "Lahore Linen House"
        assert prof["urdu_name"] == "لاہور لینن ہاؤس"
        assert prof["tagline"] == "Fine Egyptian Cotton"
    db.close_thread_connection()


def test_st_02_invoice_sequence_cannot_regress_below_existing_sales(tmp_path: Path) -> None:
    """ST-02: Saving inv.next_number <= max existing invoice number raises ValidationError."""
    _, db, _, _, settings, owner_ctx = _setup_env(tmp_path)

    with db.transaction(immediate=True) as conn:
        conn.execute(
            """
            INSERT INTO sales (invoice_no, idempotency_key, subtotal_paisa, grand_total_paisa, status, cashier_id)
            VALUES ('INV-1050', 'st02-key-1050', 100000, 100000, 'POSTED', ?);
            """,
            (owner_ctx.user_id,),
        )

    with pytest.raises(ValidationError, match="greater than existing max invoice sequence"):
        settings.save_settings(owner_ctx, {"inv.next_number": 1050})

    settings.save_settings(owner_ctx, {"inv.next_number": 1051})
    assert settings.get("inv.next_number") == 1051
    with db.read_only() as conn:
        seq_val = conn.execute(
            "SELECT next_val FROM document_sequences WHERE doc_type='INVOICE';"
        ).fetchone()[0]
        assert seq_val == 1051
    db.close_thread_connection()


def test_st_03_to_st_06_business_settings_validation_and_persistence(tmp_path: Path) -> None:
    """ST-03..ST-06: Negative stock toggle, cashier discount hierarchy, tax profile, remnant threshold."""
    _, db, _, _, settings, owner_ctx = _setup_env(tmp_path)

    # ST-03 Negative stock toggle
    settings.save_settings(owner_ctx, {"pos.allow_negative_stock": True})
    assert settings.get("pos.allow_negative_stock") is True

    # ST-04 Discount cap & hierarchy validation (cashier_max_pct cannot exceed max_total_discount_pct)
    with pytest.raises(ValidationError, match="cannot exceed absolute max total discount"):
        settings.save_settings(
            owner_ctx,
            {"disc.cashier_max_pct": "30.0", "disc.max_total_discount_pct": "25.0"},
        )
    settings.save_settings(owner_ctx, {"disc.cashier_max_pct": "8.5"})
    assert settings.get("disc.cashier_max_pct") == "8.5"

    # ST-05 Tax settings update notifies listeners cleanly
    events: list[list[str]] = []
    settings.subscribe(events.append)
    settings.save_settings(owner_ctx, {"tax.inclusive_display": True})
    assert settings.get("tax.inclusive_display") is True
    assert events[-1] == ["tax.inclusive_display"]

    # ST-06 Roll remnant threshold decimal
    settings.save_settings(owner_ctx, {"roll.remnant_threshold_mtr": "2.000"})
    assert settings.get("roll.remnant_threshold_mtr") == "2.000"
    db.close_thread_connection()


def test_st_07_and_st_08_workstation_and_user_scope_isolation(tmp_path: Path) -> None:
    """ST-07 & ST-08: WORKSTATION settings isolate per counter; USER settings isolate per user."""
    paths, db, ws1, auth, settings_ws1, owner_ctx = _setup_env(tmp_path)
    ws2 = WorkstationIdentity(
        workstation_id="WS-COUNTER-2",
        machine_uuid="uuid-counter-2",
        hostname="COUNTER2-PC",
        counter_name="Counter-2",
    )
    settings_ws2 = SettingsService(db, auth, ws2, paths=paths)
    settings_ws2.set_active_user(owner_ctx.user_id)

    settings_ws1.save_settings(owner_ctx, {"tpl.receipt_footer": "Counter 1 Footer"})
    settings_ws2.save_settings(owner_ctx, {"tpl.receipt_footer": "Counter 2 Footer"})
    settings_ws1.refresh_cache()

    assert settings_ws1.get("tpl.receipt_footer") == "Counter 1 Footer"
    assert settings_ws2.get("tpl.receipt_footer") == "Counter 2 Footer"

    # ST-08 USER isolation
    cashier_id = auth.create_user(
        owner_ctx,
        username="cashier_ui",
        full_name="UI Cashier",
        password="CashierPass#1",
        role_codes=["CASHIER"],
    )
    cashier_ctx = auth.authenticate("cashier_ui", "CashierPass#1")

    settings_ws1.set_active_user(owner_ctx.user_id)
    settings_ws1.save_settings(owner_ctx, {"ui.theme": "LIGHT"})

    settings_ws1.set_active_user(cashier_id)
    settings_ws1.save_settings(cashier_ctx, {"ui.theme": "DARK", "ui.font_scale_pct": 115})

    assert settings_ws1.get("ui.theme", user_id=owner_ctx.user_id) == "LIGHT"
    assert settings_ws1.get("ui.theme", user_id=cashier_id) == "DARK"
    assert settings_ws1.get("ui.font_scale_pct", user_id=cashier_id) == 115
    db.close_thread_connection()


def test_st_09_duplicate_shortcut_conflict_blocked(tmp_path: Path) -> None:
    """ST-09 / KB-08: Assigning two shortcuts to the same key combo raises ValidationError."""
    _, db, _, _, settings, owner_ctx = _setup_env(tmp_path)
    with pytest.raises(ValidationError, match="Shortcut conflict"):
        settings.save_settings(owner_ctx, {"keys.hold_sale": "F8"})  # F8 already bound to Checkout
    assert settings.get("keys.hold_sale") == "F6"
    db.close_thread_connection()


def test_st_10_to_st_14_rbac_reset_concurrency_audit_and_json_portability(tmp_path: Path) -> None:
    """ST-10..ST-14 + SET-01..SET-04: RBAC check, category reset, optimistic concurrency, audit trail, JSON export/import."""
    _, db, _, auth, settings, owner_ctx = _setup_env(tmp_path)

    # ST-10 Permission enforcement
    auth.create_user(
        owner_ctx,
        username="inv_op",
        full_name="Inventory Op",
        password="InvPassword#1",
        role_codes=["INVENTORY_OP"],
    )
    inv_ctx = auth.authenticate("inv_op", "InvPassword#1")
    with pytest.raises(PermissionDeniedError):
        settings.save_settings(inv_ctx, {"inv.prefix": "HACK-"})

    # ST-12 Optimistic Concurrency Check (version_int)
    resolved = settings.resolve("inv.prefix")
    settings.save_settings(owner_ctx, {"inv.prefix": "BL-"}, expected_versions={"inv.prefix": resolved.version_int})
    with pytest.raises(SettingsConcurrencyError):
        settings.save_settings(owner_ctx, {"inv.prefix": "OLD-"}, expected_versions={"inv.prefix": resolved.version_int})

    # ST-11 Category Reset restores defaults cleanly
    settings.save_settings(owner_ctx, {"quote.prefix": "EST-", "quote.validity_days": 45})
    settings.reset_category(owner_ctx, 3)  # #03 Invoices & Quotations
    assert settings.get("quote.prefix") == "QT-"
    assert settings.get("quote.validity_days") == 15

    # ST-13 Audit Trail records changes in settings_history & audit_log
    with db.read_only() as conn:
        hist = settings.audit_repo.query_settings_history(conn, setting_key="inv.prefix")
        assert len(hist) >= 2
        audits = settings.audit_repo.query_audit_logs(conn, entity="settings_values")
        assert len(audits) >= 1

    # ST-14 JSON Settings Export & Import portability
    settings.save_settings(owner_ctx, {"inv.low_stock_threshold_default": 12}, reason="Custom threshold")
    exported_json = settings.export_settings_json(owner_ctx)
    payload = json.loads(exported_json)
    assert any(item["setting_key"] == "inv.low_stock_threshold_default" and item["value"] == 12 for item in payload["settings"])

    settings.save_settings(owner_ctx, {"inv.low_stock_threshold_default": 5})
    assert settings.get("inv.low_stock_threshold_default") == 5
    settings.import_settings_json(owner_ctx, exported_json)
    assert settings.get("inv.low_stock_threshold_default") == 12

    # Locked/read-only settings cannot be mutated even by OWNER_ADMIN
    with pytest.raises(ValidationError, match="locked or read-only"):
        settings.save_settings(owner_ctx, {"audit.log_price_overrides": False})

    db.close_thread_connection()
