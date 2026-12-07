"""Catalogue taxonomy, Global 1001+ sequence, attribute signatures, pricing, and 2-phase import tests (Part 3)."""
from __future__ import annotations

import csv
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.config.errors import DuplicateCodeError, ImportRowError, PermissionDeniedError, ValidationError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.database.seed_loader import PRODUCT_FAMILIES
from app.domain.money import pkr_to_paisa
from app.services.auth_service import AuthService
from app.services.import_export_service import ImportExportService
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService


def _bootstrap_catalogue(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Pak Textile Co",
        owner_username="owner",
        owner_full_name="Owner",
        owner_password="OwnerPass#123",
        owner_pin="5678",
    )
    prod = ProductService(db, auth, settings)
    imp = ImportExportService(db, auth, settings, prod)
    return paths, db, auth, settings, prod, imp, owner_ctx


def _category_id(prod: ProductService, name: str, parent_name: str | None = None) -> int:
    cats = prod.list_categories(active_only=False)
    by_id = {c["id"]: c for c in cats}
    for c in cats:
        if c["name"] == name:
            if parent_name is None:
                return int(c["id"])
            pid = c["parent_id"]
            if pid and by_id[pid]["name"] == parent_name:
                return int(c["id"])
    raise AssertionError(f"Category {name!r} not found")


def test_cat_01_zero_fake_shop_data_on_clean_seed(tmp_path: Path) -> None:
    """CAT-01: Seeded DB contains 12 textile families + 9 attribute axes and ZERO products/brands/prices/stock."""
    _, db, _, _, prod, _, _ = _bootstrap_catalogue(tmp_path)
    cats = prod.list_categories(active_only=True)
    roots = [c for c in cats if c["parent_id"] is None]
    assert len(roots) == len(PRODUCT_FAMILIES) == 12
    assert len(prod.list_attributes()) == 9
    assert len(prod.list_brands()) == 0

    with db.read_only() as conn:
        for table in ("brands", "products", "variants", "stock_balances", "fabric_rolls", "price_history"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone()[0] == 0
    db.close_thread_connection()


def test_seq_01_to_seq_03_global_continuous_product_codes_and_barcode_sync(tmp_path: Path) -> None:
    """SEQ-01..03: Single continuous 1001+ code sequence across categories & sibling variants + barcode sync."""
    _, db, _, _, prod, _, owner_ctx = _bootstrap_catalogue(tmp_path)

    cat_sheet = _category_id(prod, "Cotton Printed", "Bedsheet Sets")
    cat_towel = _category_id(prod, "Bath Towel", "Bath Linen & Towels")
    cat_fabric = _category_id(prod, "Cotton Poplin", "Unstitched / Thaan Fabric")

    p1, v1, sku1 = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Export Cotton Bedsheet",
        base_unit_code="SET",
        attributes={"Size": "King", "Color": "White"},
        retail_price_paisa=pkr_to_paisa("4500"),
        min_price_paisa=pkr_to_paisa("3800"),
    )
    _, v2, sku2 = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_towel,
        name_en="Combed Bath Towel",
        base_unit_code="PCS",
        retail_price_paisa=pkr_to_paisa("1200"),
    )
    _, v3, sku3 = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_fabric,
        name_en="Percale 300TC Fabric",
        item_type="ROLL_FABRIC",
        base_unit_code="MTR",
        retail_price_paisa=pkr_to_paisa("950"),
    )
    # Sibling variant on p1 shares product_id but receives next global numeric SKU 1004
    v4, sku4 = prod.create_variant(
        owner_ctx,
        product_id=p1,
        attributes={"Size": "Queen", "Color": "White"},
        retail_price_paisa=pkr_to_paisa("4000"),
    )

    assert [sku1, sku2, sku3, sku4] == ["1001", "1002", "1003", "1004"]
    assert prod.find_by_scan(owner_ctx, "1001")["id"] == v1
    # Zero-padded Code-128 scan resolves cleanly to 1001
    assert prod.find_by_scan(owner_ctx, "00001001")["id"] == v1
    assert prod.find_by_scan(owner_ctx, "1004")["id"] == v4
    assert prod.find_by_scan(owner_ctx, "1003")["item_type"] == "ROLL_FABRIC"
    db.close_thread_connection()


def test_seq_04_concurrent_code_allocation_no_duplicates(tmp_path: Path) -> None:
    """SEQ-04: Concurrent threads creating variants allocate distinct sequential numeric SKUs."""
    _, db, _, _, prod, _, owner_ctx = _bootstrap_catalogue(tmp_path)
    cat_sheet = _category_id(prod, "Cotton Solid", "Bedsheet Sets")

    issued: list[str] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def _worker(idx: int) -> None:
        try:
            _, _, sku = prod.create_product_with_variant(
                owner_ctx,
                category_id=cat_sheet,
                name_en=f"Concurrent Sheet {idx}",
                retail_price_paisa=pkr_to_paisa("2500"),
            )
            with lock:
                issued.append(sku)
        except Exception as exc:
            with lock:
                errors.append(exc)
        finally:
            db.close_thread_connection()

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(issued) == 12
    assert len(set(issued)) == 12
    assert sorted(int(s) for s in issued) == list(range(1001, 1013))
    db.close_thread_connection()


def test_seq_05_owner_only_code_override_requires_pin_and_audits(tmp_path: Path) -> None:
    """SEQ-05: Owner code override requires PIN + permission, rejects Cashier, updates barcode, and bumps sequence."""
    _, db, auth, _, prod, _, owner_ctx = _bootstrap_catalogue(tmp_path)
    auth.create_user(
        owner_ctx,
        username="cashier",
        full_name="Counter Cashier",
        password="CashierPass#1",
        role_codes=["CASHIER"],
    )
    cashier_ctx = auth.authenticate("cashier", "CashierPass#1")

    cat_id = _category_id(prod, "Sateen", "Bedsheet Sets")
    _, v1, sku1 = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_id,
        name_en="Sateen Royal",
        retail_price_paisa=pkr_to_paisa("6000"),
    )
    assert sku1 == "1001"

    with pytest.raises(PermissionDeniedError):
        prod.override_variant_code(
            cashier_ctx,
            variant_id=v1,
            new_code="2500",
            approver_username="owner",
            approver_pin="5678",
            reason="Unauthorized attempt",
        )

    prod.override_variant_code(
        owner_ctx,
        variant_id=v1,
        new_code="2500",
        approver_username="owner",
        approver_pin="5678",
        reason="Match pre-printed label batch",
    )
    assert prod.find_by_scan(owner_ctx, "2500")["id"] == v1
    assert prod.get_next_product_code_preview() == 2501
    with db.read_only() as conn:
        logs = conn.execute("SELECT * FROM audit_log WHERE action='PRODUCT_CODE_OVERRIDDEN';").fetchall()
        assert len(logs) == 1
    db.close_thread_connection()


def test_cat_02_cat_03_cat_05_cat_06_variants_barcodes_and_hierarchy(tmp_path: Path) -> None:
    """CAT-02, CAT-03, CAT-05, CAT-06: Order-independent attribute signatures, barcode collision, 5-level limit, category promo inheritance."""
    _, db, _, _, prod, _, owner_ctx = _bootstrap_catalogue(tmp_path)
    root_bedsheet = _category_id(prod, "Bedsheet Sets")
    l2 = _category_id(prod, "Bridal / Velvet", "Bedsheet Sets")
    l3 = prod.create_category(owner_ctx, name="8-Piece Bridal", parent_id=l2)
    l4 = prod.create_category(owner_ctx, name="Gold Embroidery", parent_id=l3)
    l5 = prod.create_category(owner_ctx, name="Premium Box", parent_id=l4)

    with pytest.raises(ValidationError, match="5 levels"):
        prod.create_category(owner_ctx, name="Too Deep", parent_id=l5)

    p_id, v_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=l5,
        name_en="Bridal Velvet Set",
        attributes={"Color": "Maroon", "Size": "King"},
        retail_price_paisa=pkr_to_paisa("18000"),
    )

    # Order-independent duplicate signature must fail cleanly
    with pytest.raises(DuplicateCodeError, match="identical attributes"):
        prod.create_variant(
            owner_ctx,
            product_id=p_id,
            attributes={"size": "King", "color": "Maroon"},
            retail_price_paisa=pkr_to_paisa("18000"),
        )

    # Barcode collision across variants
    v2_id, _ = prod.create_variant(
        owner_ctx,
        product_id=p_id,
        attributes={"Size": "Queen", "Color": "Maroon"},
        retail_price_paisa=pkr_to_paisa("16000"),
        manufacturer_barcode="8964000112233",
    )
    with pytest.raises(DuplicateCodeError):
        prod.add_barcode_alias(owner_ctx, variant_id=v_id, barcode="8964000112233")

    # Root category search returns descendant l5 variants (CAT-05)
    found = prod.search_variants(owner_ctx, category_id=root_bedsheet)
    assert {int(r["id"]) for r in found} == {v_id, v2_id}

    # Category-level promotion on parent l2 propagates to l5 descendant (CAT-06)
    now = datetime.now(timezone.utc)
    prod.create_promotion(
        owner_ctx,
        name="Bridal 10% Off",
        scope="CATEGORY",
        target_id=l2,
        discount_type="PCT",
        discount_value=1000,  # 10.00% in bps
        start_at=(now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        end_at=(now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    price_res = prod.resolve_variant_price(owner_ctx, variant_id=v_id, now_utc=now)
    assert price_res.effective_price_paisa == pkr_to_paisa("16200")
    db.close_thread_connection()


def test_ut_01_it_02_to_it_05_it_10_pricing_rbac_masking_and_archive(tmp_path: Path) -> None:
    """UT-01, IT-02..05, IT-10: Price lists, price history ledger, min price validation, RBAC cost masking, soft archive."""
    _, db, auth, _, prod, _, owner_ctx = _bootstrap_catalogue(tmp_path)
    auth.create_user(
        owner_ctx,
        username="cashier_view",
        full_name="View Cashier",
        password="CashierPass#1",
        role_codes=["CASHIER"],
    )
    cashier_ctx = auth.authenticate("cashier_view", "CashierPass#1")

    cat_id = _category_id(prod, "Percale", "Bedsheet Sets")
    with pytest.raises(ValidationError, match="Minimum selling price"):
        prod.create_product_with_variant(
            owner_ctx,
            category_id=cat_id,
            name_en="Bad Min Price",
            retail_price_paisa=pkr_to_paisa("1000"),
            min_price_paisa=pkr_to_paisa("1500"),
        )

    _, v_id, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_id,
        name_en="Percale Classic",
        retail_price_paisa=pkr_to_paisa("3000"),
        wholesale_price_paisa=pkr_to_paisa("2500"),
        min_price_paisa=pkr_to_paisa("2200"),
    )
    with db.transaction(immediate=True) as conn:
        conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (pkr_to_paisa("1800"), v_id))

    # RBAC cost masking (products.view_cost)
    assert prod.get_variant(owner_ctx, v_id)["wac_cost_paisa"] == pkr_to_paisa("1800")
    assert prod.get_variant(cashier_ctx, v_id)["wac_cost_paisa"] is None

    # Price list + bulk update + price_history audit
    pl_id = prod.create_price_list(owner_ctx, name="Hotel Bulk", priority=5)
    prod.set_price_list_item(owner_ctx, price_list_id=pl_id, variant_id=v_id, mode="FIXED", value=pkr_to_paisa("2400"))
    resolved = prod.resolve_variant_price(owner_ctx, variant_id=v_id, price_list_id=pl_id)
    assert resolved.effective_price_paisa == pkr_to_paisa("2400")

    updated_cnt = prod.bulk_adjust_prices(owner_ctx, pct_change=Decimal("10"), category_id=cat_id, field="retail")
    assert updated_cnt == 1
    assert prod.get_variant(owner_ctx, v_id)["retail_price_paisa"] == pkr_to_paisa("3300")
    hist = prod.get_price_history(owner_ctx, variant_id=v_id)
    assert any(h["old_paisa"] == pkr_to_paisa("3000") and h["new_paisa"] == pkr_to_paisa("3300") for h in hist)

    # Archive & restore
    prod.archive_variant(owner_ctx, variant_id=v_id, active=False)
    assert prod.search_variants(owner_ctx, query="Percale Classic") == []
    assert len(prod.search_variants(owner_ctx, query="Percale Classic", include_inactive=True)) == 1
    prod.archive_variant(owner_ctx, variant_id=v_id, active=True)
    assert len(prod.search_variants(owner_ctx, query="Percale Classic")) == 1
    db.close_thread_connection()


def test_seq_06_it_09_e2e_15_18_two_phase_import_and_atomic_rollback(tmp_path: Path) -> None:
    """SEQ-06, IT-09, E2E-15, E2E-18: Dry-run validation, atomic rollback on error, UTF-8-SIG export, and blank SKU auto-issue."""
    _, db, _, _, prod, imp, owner_ctx = _bootstrap_catalogue(tmp_path)

    # Blank template generation (no fake rows)
    tpl_csv = tmp_path / "blank_template.csv"
    imp.generate_blank_template(tpl_csv)
    with tpl_csv.open("r", encoding="utf-8-sig") as fh:
        lines = list(csv.reader(fh))
        assert len(lines) == 1  # headers only

    # Bad file dry-run must leave DB untouched
    bad_csv = tmp_path / "bad_import.csv"
    bad_csv.write_text(
        "Product Name,Category,Unit,Retail Price,Min Price\n"
        "Sheet A,Bedsheet Sets,SET,1000,1500\n",
        encoding="utf-8-sig",
    )
    dry_bad = imp.dry_run_import(owner_ctx, bad_csv)
    assert dry_bad.has_errors
    with pytest.raises(ImportRowError):
        imp.commit_import(owner_ctx, bad_csv)
    assert prod.search_variants(owner_ctx) == []

    # Valid multi-row CSV with mixed blank and Urdu names
    good_csv = tmp_path / "good_import.csv"
    good_csv.write_text(
        "Product Name,Urdu Name,Category,Subcategory,Brand,Unit,Size,Color,Retail Price,Wholesale Price,Min Price,Opening Qty,Opening Cost\n"
        "Classic Floral Set,کلاسک پھولدار سیٹ,Bedsheet Sets,Cotton Printed,LoomWorks,SET,King,White,4200,3600,3400,10,2500\n"
        "Classic Floral Set,کلاسک پھولدار سیٹ,Bedsheet Sets,Cotton Printed,LoomWorks,SET,Queen,White,3800,3200,3000,5,2200\n",
        encoding="utf-8-sig",
    )

    # IT-09: Injected mid-commit error rolls back row 1 completely
    with pytest.raises(ImportRowError, match="Injected failure"):
        imp.commit_import(owner_ctx, good_csv, _inject_error_at_row=2)
    assert prod.search_variants(owner_ctx) == []
    assert prod.get_next_product_code_preview() == 1001

    # Normal commit succeeds atomically
    res = imp.commit_import(owner_ctx, good_csv)
    assert res.created_products == 1
    assert res.created_variants == 2
    assert res.allocated_skus == ["1001", "1002"]
    variants = prod.search_variants(owner_ctx)
    assert len(variants) == 2
    assert variants[0]["available_milli"] == 5000 or variants[1]["available_milli"] == 5000

    # UTF-8-SIG export preserves Urdu cleanly
    export_csv = tmp_path / "exported_cat.csv"
    imp.export_catalogue(owner_ctx, export_csv)
    raw_bytes = export_csv.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    assert "کلاسک پھولدار سیٹ" in raw_bytes.decode("utf-8-sig")
    db.close_thread_connection()


def test_cat_360_reorder_duplicate_attributes_barcodes_and_safe_delete(tmp_path: Path) -> None:
    """Verify persisted sort_order, attribute matrix edit, barcode primary/remove, duplicate, and safe delete vs archive."""
    _, db, _, _, prod, _, owner_ctx = _bootstrap_catalogue(tmp_path)
    cat_sheet = _category_id(prod, "Cotton Printed", "Bedsheet Sets")

    p1, v1, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Alpha Zero-History Draft",
        attributes={"SIZE": "Queen", "COLOR": "White"},
        retail_price_paisa=0,
        wholesale_price_paisa=0,
        min_price_paisa=0,
    )
    p2, v2, sku2 = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Zebra Percale Master",
        attributes={"SIZE": "King", "COLOR": "Navy"},
        retail_price_paisa=pkr_to_paisa("4500"),
        wholesale_price_paisa=pkr_to_paisa("3800"),
        min_price_paisa=pkr_to_paisa("3200"),
    )
    prod.create_variant(
        owner_ctx,
        product_id=p2,
        attributes={"SIZE": "Single", "COLOR": "Navy"},
        retail_price_paisa=pkr_to_paisa("2500"),
    )

    # Attribute edit + sibling duplicate signature guard
    new_sig = prod.update_variant_attributes(
        owner_ctx,
        variant_id=v2,
        attributes={"SIZE": "King", "COLOR": "Maroon", "THREAD_COUNT": "300 TC"},
    )
    assert "COLOR=Maroon" in new_sig
    assert prod.get_variant_attributes(owner_ctx, v2)["THREAD_COUNT"] == "300 TC"
    with pytest.raises(DuplicateCodeError):
        prod.update_variant_attributes(owner_ctx, variant_id=v2, attributes={"SIZE": "Single", "COLOR": "Navy"})

    # Barcode primary switch + alias removal
    bc_id = prod.add_barcode_alias(owner_ctx, variant_id=v2, barcode="8964000999888")
    prod.set_primary_barcode(owner_ctx, variant_id=v2, barcode_id=bc_id)
    assert prod.list_variant_barcodes(owner_ctx, v2)[0]["id"] == bc_id
    prod.remove_barcode_alias(owner_ctx, variant_id=v2, barcode_id=bc_id)
    assert len(prod.list_variant_barcodes(owner_ctx, v2)) == 1

    # Persisted product sort_order overrides alphabetical ordering
    prod.reorder_products(owner_ctx, ordered_product_ids=[p2, p1])
    listed = prod.search_variants(owner_ctx)
    assert listed[0]["product_id"] == p2
    assert listed[-1]["product_id"] == p1

    # Duplicate product creates fresh SKUs and 0 stock
    _, dup_vars = prod.duplicate_product(owner_ctx, source_product_id=p2, new_name_en="Zebra Percale Deluxe")
    assert len(dup_vars) == 2
    assert all(sku != sku2 for _, sku in dup_vars)

    # Safe delete removes zero-history draft permanently while archiving price-history-backed SKU
    assert prod.inspect_variant_deletion(owner_ctx, variant_id=v1) == {}
    res_del = prod.safe_delete_or_archive_variant(owner_ctx, variant_id=v1, allow_archive_fallback=False)
    assert res_del["outcome"] == "DELETED" and res_del["product_deleted"] is True

    assert "price_history" in prod.inspect_variant_deletion(owner_ctx, variant_id=v2)
    res_arch = prod.safe_delete_or_archive_variant(owner_ctx, variant_id=v2, allow_archive_fallback=True)
    assert res_arch["outcome"] == "ARCHIVED"
    db.close_thread_connection()

