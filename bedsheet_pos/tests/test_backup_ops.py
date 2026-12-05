"""Backup, Restore, Maintenance, Support Bundle, Fault-Tolerance & Path Isolation Tests (Part 11)."""
from __future__ import annotations

import time
import zipfile
from pathlib import Path

import pytest

from app.config.errors import BackupError
from app.domain.money import pkr_to_paisa
from app.main import bootstrap_application


def _cat_id(prod, name: str) -> int:
    for c in prod.list_categories():
        if c["name"] == name:
            return int(c["id"])
    raise AssertionError(f"Category {name!r} not found")


def test_at_11_bak_01_02_fail_01_backup_usb_corrupt_and_restore(tmp_path: Path) -> None:
    """AT-11, BAK-01, BAK-02, FAIL-01: WAL backup, USB mirror, retention pruning, corrupt rejection & restore."""
    root = tmp_path / "local_appdata"
    usb_dir = tmp_path / "usb_drive"
    usb_dir.mkdir(parents=True, exist_ok=True)

    c = bootstrap_application(override_root=root)
    try:
        owner_ctx = c.settings_service.complete_first_run_setup(
            shop_name="Al-Noor Fabrics",
            owner_username="owner",
            owner_full_name="Haji Tariq",
            owner_password="OwnerPass#123",
            owner_pin="5678",
        )
        c.settings_service.set(owner_ctx, "bak.usb_mirror_drive", str(usb_dir))
        c.settings_service.set(owner_ctx, "bak.retention_count", 2)

        cat_sheet = _cat_id(c.product_service, "Cotton Printed")
        _, v1, sku1 = c.product_service.create_product_with_variant(
            owner_ctx,
            category_id=cat_sheet,
            name_en="Backup Baseline Sheet",
            base_unit_code="SET",
            retail_price_paisa=pkr_to_paisa("3000"),
        )
        c.inventory_service.adjust_stock(
            owner_ctx, variant_id=v1, delta_qty="15", reason="Pre-backup stock", unit_cost_paisa=pkr_to_paisa("1800")
        )

        # Create verified backup + USB mirror
        b1 = c.backup_service.create_backup(owner_ctx, label="SNAP1")
        assert b1["integrity_status"] == "VERIFIED"
        assert b1["usb_mirror"] is True
        assert Path(b1["usb_path"]).exists()

        # Mutate database AFTER backup
        _, v2, _ = c.product_service.create_product_with_variant(
            owner_ctx,
            category_id=cat_sheet,
            name_en="Post-Backup Ephemeral Item",
            base_unit_code="SET",
            retail_price_paisa=pkr_to_paisa("1200"),
        )
        assert v2 != v1
        assert len(c.product_service.search_variants(owner_ctx, query="Ephemeral")) == 1

        # FAIL-01 / BAK-02: Corrupted backup file rejected cleanly without harming live DB
        bad_file = tmp_path / "corrupt.db"
        bad_file.write_bytes(b"NOT A VALID SQLITE DATABASE AT ALL")
        with pytest.raises(BackupError):
            c.backup_service.verify_backup_file(owner_ctx, bad_file)
        with pytest.raises(BackupError):
            c.backup_service.restore_backup(owner_ctx, backup_path=bad_file)

        # AT-11: Restore verified backup -> Ephemeral post-backup variant disappears, Baseline Sheet intact
        res = c.backup_service.restore_backup(owner_ctx, backup_path=Path(b1["file_path"]))
        assert res["status"] == "RESTORED"
        assert Path(res["safety_backup"]).exists()
        assert c.product_service.search_variants(owner_ctx, query="Ephemeral") == []
        assert len(c.product_service.search_variants(owner_ctx, query=sku1)) == 1
        assert c.inventory_service.get_stock_balance(v1)["on_hand_milli"] == 15000

        # Retention pruning keeps max 2 local BedsheetPOS_*.db files
        c.backup_service.create_backup(owner_ctx, label="SNAP2", mirror_to_usb=False)
        c.backup_service.create_backup(owner_ctx, label="SNAP3", mirror_to_usb=False)
        kept = list(c.paths.backups_dir.glob("BedsheetPOS_*.db"))
        assert len(kept) <= 2
    finally:
        c.shutdown()


def test_fail_02_ins_01_02_maintenance_diagnostics_and_perf_01(tmp_path: Path) -> None:
    """INS-01, INS-02, FAIL-02, PERF-01: Path isolation, drift rebuild, VACUUM, sanitized bundle & 1000-SKU lookup."""
    root = tmp_path / "isolated_root"
    c = bootstrap_application(override_root=root)
    try:
        # INS-01 / INS-02: Writable paths strictly inside isolated root, never install/source tree
        assert c.paths.db_path.parent == root / "data"
        assert c.paths.backups_dir == root / "backups"
        assert c.paths.logs_dir == root / "logs"

        owner_ctx = c.settings_service.complete_first_run_setup(
            shop_name="Al-Noor Fabrics",
            owner_username="owner",
            owner_full_name="Haji Tariq",
            owner_password="OwnerPass#123",
            owner_pin="5678",
        )
        cat_sheet = _cat_id(c.product_service, "Cotton Printed")
        _, v1, _ = c.product_service.create_product_with_variant(
            owner_ctx,
            category_id=cat_sheet,
            name_en="Reconcile Test Sheet",
            base_unit_code="SET",
            retail_price_paisa=pkr_to_paisa("2500"),
        )
        c.inventory_service.adjust_stock(
            owner_ctx, variant_id=v1, delta_qty="12", reason="Seed", unit_cost_paisa=pkr_to_paisa("1400")
        )

        # FAIL-02: Introduce artificial drift in cached stock_balances -> detect -> rebuild cleanly
        with c.db.transaction(immediate=True) as conn:
            conn.execute("UPDATE stock_balances SET on_hand_milli = 999000 WHERE variant_id = ?;", (v1,))

        chk = c.backup_service.reconcile_stock_and_rolls(owner_ctx, rebuild=False)
        assert chk["stock_mismatches"] == 1
        assert chk["healthy"] is False

        fixed = c.backup_service.reconcile_stock_and_rolls(owner_ctx, rebuild=True)
        assert fixed["rebuilt_count"] == 1
        assert c.inventory_service.get_stock_balance(v1)["on_hand_milli"] == 12000

        # Integrity check & VACUUM
        ic = c.backup_service.run_integrity_check(owner_ctx)
        assert ic["integrity_status"].lower() == "ok"
        vac = c.backup_service.vacuum_and_optimize(owner_ctx)
        assert vac["after_bytes"] > 0

        # Write a synthetic secret-looking line to log and verify sanitized ZIP support bundle redacts it
        log_file = c.paths.logs_dir / "bedsheet_pos.log"
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write("2026-01-01 INFO test: password_hash=$argon2id$v=19$m=65536$secretleak pin=9999\n")

        bundle_path = c.diagnostics_service.export_support_bundle(owner_ctx)
        assert bundle_path.exists()
        with zipfile.ZipFile(bundle_path, "r") as zf:
            names = set(zf.namelist())
            assert {"manifest.json", "settings_resolved.json", "recent_audit_log.json"}.issubset(names)
            log_content = zf.read("logs/bedsheet_pos.log").decode("utf-8")
            assert "$argon2id$" not in log_content
            assert "pin=9999" not in log_content

        # PERF-01: 1,000 variant SKU lookup latency (< 1.5s)
        with c.db.transaction(immediate=True) as conn:
            prod_id = int(conn.execute("SELECT product_id FROM variants WHERE id = ?;", (v1,)).fetchone()[0])
            for i in range(1, 1001):
                sku = str(90000 + i)
                cur = conn.execute(
                    """
                    INSERT INTO variants (product_id, sku, attribute_signature, retail_price_paisa, wac_cost_paisa, is_active)
                    VALUES (?, ?, ?, 250000, 140000, 1);
                    """,
                    (prod_id, sku, f"PERF-{i}"),
                )
                vid = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO variant_barcodes (variant_id, barcode, is_primary, source) VALUES (?, ?, 1, 'INTERNAL');",
                    (vid, sku),
                )

        t0 = time.perf_counter()
        hit = c.product_service.resolve_barcode_or_sku(owner_ctx, "90999")
        elapsed = time.perf_counter() - t0
        assert hit is not None
        assert hit["sku"] == "90999"
        assert elapsed < 1.5
    finally:
        c.shutdown()
