"""Universal 3-Layer Printing, True Engine-Parity Preview & Barcode Label Tests (Part 7: AT-05, AT-06, PRT-01..12)."""
from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path

import pytest

from app.config.errors import PermissionDeniedError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.domain.cart import CartLine, CartState
from app.domain.money import pkr_to_paisa
from app.domain.quantity import to_milli
from app.printing.dot_geometry import compute_dot_geometry, mm_to_dots
from app.printing.escpos_layer import ESC_DRAWER_KICK_PIN2, GS_PARTIAL_CUT
from app.printing.label_renderer import compile_barcode_label_payload
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.repositories.printer_repo import DOCUMENT_TYPES
from app.services.auth_service import AuthService
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.services.sales_service import SalesService, TenderInput
from app.services.settings_service import SettingsService


def _bootstrap_printing(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Madina Bedsheets",
        owner_username="owner",
        owner_full_name="Owner",
        owner_password="OwnerPass#123",
        owner_pin="5678",
    )
    prod = ProductService(db, auth, settings)
    inv = InventoryService(db, auth, settings)
    sales = SalesService(db, auth, settings, inv, ws)
    pm = PrintManager(db, auth, settings, ws, paths=paths)
    pm.ensure_initialized()
    return db, paths, ws, auth, settings, prod, inv, sales, pm, owner_ctx


def _first_category_id(prod: ProductService) -> int:
    return int(prod.list_categories()[0]["id"])


def test_at_05_prt_01_to_05_true_preview_dot_geometry_and_logo_clamping(tmp_path: Path) -> None:
    """AT-05 & PRT-01..05: Exact dot geometry for 80mm/58mm/A4/Landscape/Scaling & strict logo width clamping."""
    db, paths, _, _, settings, _, _, _, pm, owner_ctx = _bootstrap_printing(tmp_path)

    # Create a dummy shop logo file and attach via settings
    logo_file = tmp_path / "logo.png"
    logo_file.write_bytes(b"FAKE_PNG_FALLBACK")
    settings.set(owner_ctx, "shop.logo_path", str(logo_file))
    settings.set(owner_ctx, "shop.urdu_name", "مدینہ بیڈ شیٹس")

    # Configure narrow 58mm thermal profile with logo_max_dots=600 -> MUST clamp cleanly <= 384 printable dots!
    pid_58 = pm.save_profile(
        owner_ctx,
        profile_name="Narrow 58mm Counter",
        connection_type="FILE_PDF",
        layer="ESCPOS",
        paper_preset="ROLL_58MM",
        paper_width_mm=58.0,
        printable_width_mm=48.0,
        dpi=203,
        logo_max_dots=600,
        urdu_raster=True,
        auto_cut=True,
        drawer_kick=True,
    )
    doc, prev = pm.preview_document(
        document_type="POS_RECEIPT",
        source_type="TEST_PRINT",
        source_id=pid_58,
        profile_id_override=pid_58,
        extra_lines=[("Width Check:", "48mm / 384 dots")],
    )
    assert doc.geometry.printable_width_dots == mm_to_dots(48.0, 203, 100) == 384
    assert doc.geometry.effective_logo_max_dots <= 384
    assert prev.logo_rendered_width_dots is not None and prev.logo_rendered_width_dots <= 384
    assert not prev.warnings
    assert "Width Check:" in prev.preview_text

    # Landscape A4 + 80% scaling geometry check
    g_land = compute_dot_geometry(
        {
            "dpi": 300,
            "paper_width_mm": 210.0,
            "paper_height_mm": 297.0,
            "printable_width_mm": 190.0,
            "margin_left_mm": 10.0,
            "margin_right_mm": 10.0,
            "orientation": "LANDSCAPE",
            "scaling_pct": 80,
            "logo_max_dots": 800,
        }
    )
    assert g_land.paper_width_mm == 297.0
    assert g_land.paper_height_mm == 210.0
    assert g_land.printable_width_dots < g_land.paper_width_dots
    db.close_thread_connection()


def test_at_06_prt_06_barcode_label_zero_padding_and_price_toggle(tmp_path: Path) -> None:
    """AT-06 & PRT-06: barcode_pad_digits=8 pads ZPL barcode display only while keeping raw numeric SKU intact."""
    db, _, _, _, settings, prod, _, _, pm, owner_ctx = _bootstrap_printing(tmp_path)
    _, v_id, raw_code = prod.create_product_with_variant(
        owner_ctx,
        category_id=_first_category_id(prod),
        name_en="King Cotton 4Pc",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("4500"),
    )
    assert raw_code == "1001"

    settings.set(owner_ctx, "print.barcode_pad_digits", 8)
    settings.set(owner_ctx, "print.label_show_price", False)

    profiles = pm.list_profiles()
    zpl_prof = next(p for p in profiles if p["layer"] == "ZPL")

    with db.read_only() as conn:
        doc_no_price, zpl_no_price = compile_barcode_label_payload(
            conn,
            variant_id=v_id,
            profile=zpl_prof,
            settings=settings.get_snapshot(),
            copies=2,
        )
    zpl_str = zpl_no_price.decode("utf-8")
    assert "^FD00001001^FS" in zpl_str
    assert "^PQ2,0,1,Y" in zpl_str
    assert "4,500" not in zpl_str

    # Enable price display on label -> whole-PKR price appears in both ZPL and True Preview
    settings.set(owner_ctx, "print.label_show_price", True)
    doc_prev, prev = pm.preview_document(document_type="BARCODE_LABEL", source_type="VARIANT", source_id=v_id)
    assert prev.barcode_payloads == ("00001001",)
    assert "Rs. 4,500" in prev.preview_text

    # Stored DB SKU remains bare numeric "1001"
    v_loaded = prod.get_variant(owner_ctx, v_id)
    assert v_loaded["sku"] == "1001"
    db.close_thread_connection()


def test_prt_07_to_10_escpos_urdu_drawer_kick_reprint_rbac_and_vector_pdf(tmp_path: Path) -> None:
    """PRT-07..10: ESC/POS GS v 0 Urdu raster, drawer kick gating on cash vs card, 13 routes, PDF archive & RBAC."""
    db, paths, ws, auth, settings, prod, inv, sales, pm, owner_ctx = _bootstrap_printing(tmp_path)
    _, v_id, code = prod.create_product_with_variant(
        owner_ctx,
        category_id=_first_category_id(prod),
        name_en="Printed Pillow",
        name_urdu="تکیہ غلاف",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("1200"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="10", reason="Init", unit_cost_paisa=pkr_to_paisa("700"))

    with db.transaction(immediate=True) as conn:
        conn.execute(
            "INSERT INTO cash_sessions (workstation_id, opened_by, opening_float_paisa, status) VALUES (?, ?, 0, 'OPEN');",
            (ws.workstation_id, owner_ctx.user_id),
        )
        set_uid = int(conn.execute("SELECT id FROM units WHERE code = 'SET';").fetchone()[0])

    # Enable drawer kick on thermal profile + workstation setting
    thermal = next(p for p in pm.list_profiles() if p["layer"] == "ESCPOS")
    pm.save_profile(
        owner_ctx,
        profile_id=int(thermal["id"]),
        profile_name=str(thermal["profile_name"]),
        connection_type="FILE_PDF",
        layer="ESCPOS",
        paper_preset="ROLL_80MM",
        paper_width_mm=80.0,
        printable_width_mm=72.0,
        dpi=203,
        urdu_raster=True,
        auto_cut=True,
        drawer_kick=True,
    )
    settings.set(owner_ctx, "print.open_drawer_on_cash_sale", True)

    cart = CartState(
        lines=[
            CartLine(
                variant_id=v_id,
                sku=code,
                product_name="Printed Pillow",
                unit_id=set_uid,
                unit_code="SET",
                is_continuous=False,
                qty_milli=to_milli("1"),
                unit_rate_paisa=pkr_to_paisa("1200"),
                catalog_unit_rate_paisa=pkr_to_paisa("1200"),
                min_price_paisa=pkr_to_paisa("1000"),
            )
        ]
    )

    # 1. Cash Sale -> ESC/POS contains GS v 0 Urdu raster + partial cut + drawer kick
    cash_sale = sales.checkout(
        owner_ctx,
        cart,
        [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("1200"))],
        idempotency_key="prt-cash-1",
    )
    res_cash = pm.print_document(owner_ctx, document_type="POS_RECEIPT", source_type="SALE", source_id=cash_sale.sale_id)
    assert isinstance(res_cash, PrintDispatchResult)
    assert res_cash.status == "PRINTED"
    assert b"\x1dv0\x00" in res_cash.payload_bytes  # GS v 0 monochrome raster packet for Urdu
    assert GS_PARTIAL_CUT in res_cash.payload_bytes
    assert ESC_DRAWER_KICK_PIN2 in res_cash.payload_bytes

    # 2. Card-only Sale -> drawer kick MUST NOT fire!
    card_sale = sales.checkout(
        owner_ctx,
        cart,
        [TenderInput(method_code="MANUAL_CARD", amount_paisa=pkr_to_paisa("1200"), reference_no="POS-55")],
        idempotency_key="prt-card-1",
    )
    res_card = pm.print_document(owner_ctx, document_type="POS_RECEIPT", source_type="SALE", source_id=card_sale.sale_id)
    assert isinstance(res_card, PrintDispatchResult)
    assert ESC_DRAWER_KICK_PIN2 not in res_card.payload_bytes

    # 3. Layer-3 Vector PDF A4 full invoice
    res_pdf = pm.print_document(owner_ctx, document_type="FULL_INVOICE_A4A5", source_type="SALE", source_id=cash_sale.sale_id)
    assert isinstance(res_pdf, PrintDispatchResult)
    assert res_pdf.output_path is not None and res_pdf.output_path.exists()
    pdf_bytes = res_pdf.output_path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-1.4") and b"%%EOF" in pdf_bytes

    # 4. All 13 document types exist in routing matrix
    routes = pm.list_document_routes()
    assert {r["document_type"] for r in routes} == set(DOCUMENT_TYPES)

    # 5. Reprint RBAC enforcement: TAILOR_SUPERVISOR lacks pos.reprint
    tailor_id = auth.create_user(
        owner_ctx,
        username="tailor1",
        full_name="Master Aslam",
        password="TailorPass#123",
        role_codes=["TAILOR_SUPERVISOR"],
    )
    assert tailor_id > 0
    tailor_ctx = auth.login_with_password("tailor1", "TailorPass#123")
    with pytest.raises(PermissionDeniedError):
        pm.print_document(tailor_ctx, document_type="POS_RECEIPT", source_type="SALE", source_id=cash_sale.sale_id, reprint=True)
    db.close_thread_connection()


def test_prt_11_12_async_dispatch_failure_and_parent_child_retry_lineage(tmp_path: Path) -> None:
    """PRT-11 & PRT-12: Async print execution, FAILED persistence on hardware error, and child retry job lineage."""
    db, paths, ws, auth, settings, _, _, _, _, owner_ctx = _bootstrap_printing(tmp_path)

    should_fail = {"flag": True}

    def flaky_transport(_profile, _payload, _doc):
        if should_fail["flag"]:
            raise OSError("Printer offline / paper jam")

    pm = PrintManager(db, auth, settings, ws, paths=paths, transport_override=flaky_transport)
    pm.ensure_initialized()
    profile_id = int(pm.list_profiles()[0]["id"])

    # Async failure
    fut = pm.print_document(
        owner_ctx,
        document_type="POS_RECEIPT",
        source_type="TEST_PRINT",
        source_id=profile_id,
        profile_id_override=profile_id,
        async_dispatch=True,
    )
    assert isinstance(fut, Future)
    failed_res = fut.result(timeout=5.0)
    assert failed_res.status == "FAILED"
    assert "OSError" in (failed_res.error_code or "")

    # Retry succeeds and links via parent_job_id with incremented attempts & shared correlation_id
    should_fail["flag"] = False
    retry_res = pm.retry_failed_job(owner_ctx, failed_res.job_id, async_dispatch=False)
    assert isinstance(retry_res, PrintDispatchResult)
    assert retry_res.status == "PRINTED"
    assert retry_res.correlation_id == failed_res.correlation_id

    jobs = {int(j["id"]): j for j in pm.list_print_jobs()}
    assert jobs[failed_res.job_id]["status"] == "FAILED"
    assert jobs[retry_res.job_id]["parent_job_id"] == failed_res.job_id
    assert int(jobs[retry_res.job_id]["attempts"]) == 2
    pm.shutdown()
    db.close_thread_connection()
