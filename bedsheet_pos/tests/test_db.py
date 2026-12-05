"""Database integrity, trigger, and migration tests (DB-02, DB-03, MIG-01, MIG-02)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.config.errors import MigrationError
from app.config.paths import resolve_app_paths
from app.database.connection import DatabaseManager
from app.database.migrator import MIGRATIONS_DIR, run_migrations

EXPECTED_74_TABLES = {
    "shop_profile", "settings_values", "settings_history", "workstation_profiles",
    "document_sequences", "schema_migrations", "backup_history", "audit_log",
    "users", "roles", "permissions", "user_roles", "role_permissions",
    "categories", "brands", "attributes", "attribute_values", "units",
    "unit_conversions", "tax_profiles", "products", "variants",
    "variant_attributes", "variant_barcodes", "price_history", "price_lists",
    "price_list_items", "promotions", "bundle_components", "stock_locations",
    "fabric_rolls", "roll_movements", "stock_movements", "stock_balances",
    "stock_counts", "stock_count_lines", "customers", "customer_measurements",
    "loyalty_ledger", "suppliers", "purchases", "purchase_lines",
    "goods_receipts", "goods_receipt_lines", "purchase_invoices",
    "supplier_payments", "purchase_returns", "sales", "sale_lines",
    "sale_payments", "cash_sessions", "cash_movements", "payment_methods",
    "held_sales", "quotations", "quotation_lines", "sales_orders",
    "sales_order_lines", "stitching_orders", "stitching_order_lines",
    "deliveries", "delivery_events", "sale_returns", "return_lines",
    "store_credits", "customer_payments", "payment_allocations",
    "supplier_payment_allocations", "purchase_return_lines", "expenses",
    "expense_categories", "printer_profiles", "document_printer_map",
    "print_jobs",
}


def test_all_74_tables_and_wal_pragmas_created(tmp_path: Path) -> None:
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)

    conn = db.get_connection()
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
    ).fetchall()
    table_names = {r["name"] for r in rows}
    assert table_names == EXPECTED_74_TABLES
    assert len(table_names) == 74

    fk_on = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
    journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert fk_on == 1
    assert str(journal_mode).lower() == "wal"
    db.close_thread_connection()


def test_db_02_append_only_ledger_triggers(tmp_path: Path) -> None:
    """DB-02: Append-only triggers block UPDATE and DELETE on audit_log and stock_movements."""
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)

    with db.transaction(immediate=True) as conn:
        conn.execute(
            "INSERT INTO audit_log (entity, entity_id, action) VALUES ('TEST', '1', 'CREATE');"
        )
        cat_id = conn.execute(
            "INSERT INTO categories (name, level) VALUES ('Bedsheet', 1);"
        ).lastrowid
        unit_id = conn.execute("SELECT id FROM units WHERE code='PCS';").fetchone()[0]
        prod_id = conn.execute(
            "INSERT INTO products (category_id, name_en, base_unit_id) VALUES (?, 'Test Sheet', ?);",
            (cat_id, unit_id),
        ).lastrowid
        var_id = conn.execute(
            "INSERT INTO variants (product_id, sku) VALUES (?, '1001');",
            (prod_id,),
        ).lastrowid
        loc_id = conn.execute("SELECT id FROM stock_locations WHERE code='SELLABLE';").fetchone()[0]
        conn.execute(
            """
            INSERT INTO stock_movements (variant_id, location_id, base_qty_in_milli, source_type)
            VALUES (?, ?, 5000, 'OPENING');
            """,
            (var_id, loc_id),
        )

    conn = db.get_connection()
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE audit_log SET action='TAMPER';")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM audit_log;")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE stock_movements SET base_qty_in_milli=9999;")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM stock_movements;")
    db.close_thread_connection()


def test_db_03_single_open_shift_per_workstation(tmp_path: Path) -> None:
    """DB-03: Partial unique index idx_one_open_shift_per_ws rejects a second OPEN shift."""
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)

    with db.transaction(immediate=True) as conn:
        conn.execute(
            "INSERT INTO workstation_profiles (workstation_id, machine_uuid, hostname) VALUES ('WS-1', 'uuid-1', 'HOST1');"
        )
        conn.execute(
            "INSERT INTO cash_sessions (workstation_id, status) VALUES ('WS-1', 'OPEN');"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO cash_sessions (workstation_id, status) VALUES ('WS-1', 'OPEN');"
            )
    db.close_thread_connection()


def test_mig_01_failed_migration_rollback_and_pre_backup(tmp_path: Path) -> None:
    """MIG-01: Pre-migration backup created; broken 099_bad.sql rolls back atomically."""
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)

    mig_dir = tmp_path / "custom_migrations"
    mig_dir.mkdir(parents=True)
    for src in sorted(MIGRATIONS_DIR.iterdir()):
        if src.is_file() and src.suffix in {".sql", ".py"} and not src.name.startswith("__"):
            (mig_dir / src.name).write_bytes(src.read_bytes())

    (mig_dir / "099_bad.sql").write_text(
        "CREATE TABLE temp_mig_test (id INTEGER PRIMARY KEY);\nINVALID SQL SYNTAX HERE;\n",
        encoding="utf-8",
    )

    with pytest.raises(MigrationError):
        run_migrations(db, backups_dir=paths.backups_dir, migrations_dir=mig_dir)

    conn = db.get_connection()
    temp_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='temp_mig_test';"
    ).fetchone()
    assert temp_exists is None
    backups = list(paths.backups_dir.glob("BedsheetPOS_PRE_MIGRATION_*.db"))
    assert len(backups) >= 1
    db.close_thread_connection()


def test_mig_02_preserves_existing_numeric_codes(tmp_path: Path) -> None:
    """MIG-02: Existing issued codes 1001..1050 remain untouched and next_val becomes 1051."""
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    # Apply only 001..003 first
    mig_dir = tmp_path / "migs_003"
    mig_dir.mkdir()
    for name in ("001_initial_schema.sql", "002_seed_units_roles.sql", "003_settings_and_orders.sql"):
        (mig_dir / name).write_bytes((MIGRATIONS_DIR / name).read_bytes())
    run_migrations(db, backups_dir=paths.backups_dir, migrations_dir=mig_dir)

    with db.transaction(immediate=True) as conn:
        cat_id = conn.execute("INSERT INTO categories (name, level) VALUES ('Bedsheet', 1);").lastrowid
        unit_id = conn.execute("SELECT id FROM units WHERE code='PCS';").fetchone()[0]
        prod_id = conn.execute(
            "INSERT INTO products (category_id, name_en, base_unit_id) VALUES (?, 'Legacy Sheet', ?);",
            (cat_id, unit_id),
        ).lastrowid
        for code in range(1001, 1051):
            conn.execute(
                "INSERT INTO variants (product_id, sku, attribute_signature) VALUES (?, ?, ?);",
                (prod_id, str(code), f"size:{code}"),
            )

    # Now apply 004
    run_migrations(db, backups_dir=paths.backups_dir, migrations_dir=MIGRATIONS_DIR)
    conn = db.get_connection()
    skus = [r[0] for r in conn.execute("SELECT sku FROM variants ORDER BY id;").fetchall()]
    assert skus == [str(c) for c in range(1001, 1051)]
    next_val = conn.execute(
        "SELECT next_val FROM document_sequences WHERE doc_type='PRODUCT_CODE';"
    ).fetchone()[0]
    assert next_val == 1051
    db.close_thread_connection()
