"""Atomic Checkout, Multi-Tender Split, Void Reversal, Idempotency & Khata Credit Tests (Part 6)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.config.errors import PaymentError, ValidationError
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.domain.cart import CartLine, CartState
from app.domain.money import pkr_to_paisa
from app.domain.quantity import to_milli
from app.services.auth_service import AuthService
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.services.sales_service import SalesService, TenderInput
from app.services.settings_service import SettingsService


def _bootstrap_pos(tmp_path: Path):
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

    # Create a CASHIER user so RBAC / PIN escalation tests are realistic
    cashier_id = auth.create_user(
        owner_ctx,
        username="cashier1",
        full_name="Bilal Cashier",
        password="CashierPass#123",
        pin="1111",
        role_codes=["CASHIER"],
    )
    cashier_ctx = auth.login_with_password("cashier1", "CashierPass#123")

    # Open an active cash shift for this workstation
    with db.transaction(immediate=True) as conn:
        cur = conn.execute(
            """
            INSERT INTO cash_sessions (workstation_id, opened_by, opening_float_paisa, status)
            VALUES (?, ?, ?, 'OPEN');
            """,
            (ws.workstation_id, cashier_id, pkr_to_paisa("5000")),
        )
        shift_id = int(cur.lastrowid)

    return db, ws, auth, settings, prod, inv, sales, owner_ctx, cashier_ctx, shift_id


def _cat_id(prod: ProductService, name: str) -> int:
    for c in prod.list_categories():
        if c["name"] == name:
            return int(c["id"])
    raise AssertionError(f"Category {name!r} not found")


def _cart_line(
    vid: int,
    sku: str,
    *,
    unit_id: int = 2,
    unit_code: str = "SET",
    is_continuous: bool = False,
    qty: str = "1",
    rate_pkr: str = "2000",
    catalog_rate_pkr: str | None = None,
    min_pkr: str = "1500",
    tax_bps: int = 0,
    tax_mode: str = "EXCLUSIVE",
    roll_id: int | None = None,
    price_override: bool = False,
) -> CartLine:
    rate = pkr_to_paisa(rate_pkr)
    cat_rate = pkr_to_paisa(catalog_rate_pkr) if catalog_rate_pkr is not None else rate
    return CartLine(
        variant_id=vid,
        sku=sku,
        product_name=f"Item {sku}",
        unit_id=unit_id,
        unit_code=unit_code,
        is_continuous=is_continuous,
        qty_milli=to_milli(qty),
        unit_rate_paisa=rate,
        catalog_unit_rate_paisa=cat_rate,
        min_price_paisa=pkr_to_paisa(min_pkr),
        tax_rate_bps=tax_bps,
        tax_mode=tax_mode,
        roll_id=roll_id,
        price_override=price_override,
    )


def test_at_04_db_01_idempotency_and_acid_rollback(tmp_path: Path) -> None:
    """AT-04 & DB-01: Duplicate idempotency_key posts once; simulated mid-checkout crash rolls back 100%."""
    db, ws, _, _, prod, inv, sales, owner_ctx, cashier_ctx, shift_id = _bootstrap_pos(tmp_path)
    cat = _cat_id(prod, "Cotton Printed")
    _, v_id, code = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat,
        name_en="King Bedsheet",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("3000"),
        min_price_paisa=pkr_to_paisa("2500"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="10", reason="Opening", unit_cost_paisa=pkr_to_paisa("1800"))

    cart = CartState(lines=[_cart_line(v_id, code, qty="2", rate_pkr="3000", min_pkr="2500")])

    # DB-01: Crash mid-checkout after sale_lines & stock deduction -> complete rollback
    with pytest.raises(RuntimeError, match="Simulated mid-checkout failure"):
        sales.checkout(
            cashier_ctx,
            cart,
            [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("6000"))],
            idempotency_key="crash-key-1",
            _inject_failure_after_lines=True,
        )

    with db.read_only() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sales;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sale_lines;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sale_payments;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cash_movements;").fetchone()[0] == 0
        seq_next = conn.execute("SELECT next_val FROM document_sequences WHERE doc_type = 'INVOICE';").fetchone()[0]
        assert seq_next == 1001
        bal = conn.execute("SELECT on_hand_milli FROM stock_balances WHERE variant_id = ?;", (v_id,)).fetchone()[0]
        assert bal == to_milli("10")

    # AT-04: First real checkout with idem_key = 'tx-abc', then duplicate replay
    res1 = sales.checkout(
        cashier_ctx,
        cart,
        [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("6000"))],
        idempotency_key="tx-abc",
    )
    assert res1.already_posted is False
    assert res1.invoice_no == "INV-1001"

    res2 = sales.checkout(
        cashier_ctx,
        cart,
        [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("6000"))],
        idempotency_key="tx-abc",
    )
    assert res2.already_posted is True
    assert res2.sale_id == res1.sale_id
    assert res2.invoice_no == res1.invoice_no

    with db.read_only() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sales;").fetchone()[0] == 1
        bal = conn.execute("SELECT on_hand_milli FROM stock_balances WHERE variant_id = ?;", (v_id,)).fetchone()[0]
        assert bal == to_milli("8")  # Deducted once (2 units), NOT 4 units!
    db.close_thread_connection()


def test_at_08_it_06_split_tender_ref_and_cash_drawer_isolation(tmp_path: Path) -> None:
    """AT-08 & IT-06: Multi-tender split requires reference on bank/wallet, computes cash change, isolates cash drawer."""
    db, _, _, _, prod, inv, sales, owner_ctx, cashier_ctx, shift_id = _bootstrap_pos(tmp_path)
    cat = _cat_id(prod, "Sateen")
    _, v_id, code = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat,
        name_en="Silk Percale Set",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("5000"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="5", reason="Stock in", unit_cost_paisa=pkr_to_paisa("3200"))

    cart = CartState(lines=[_cart_line(v_id, code, qty="1", rate_pkr="5000")])

    # Missing reference on BANK_TRANSFER when pay.require_ref_for_bank_wallet=True -> rejected
    with pytest.raises(PaymentError, match="reference"):
        sales.checkout(
            cashier_ctx,
            cart,
            [
                TenderInput(method_code="BANK_TRANSFER", amount_paisa=pkr_to_paisa("3000"), reference_no=""),
                TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("2000")),
            ],
            idempotency_key="split-fail-ref",
        )

    # Non-cash tenders exceeding total -> rejected
    with pytest.raises(PaymentError, match="Non-cash tenders"):
        sales.checkout(
            cashier_ctx,
            cart,
            [
                TenderInput(method_code="BANK_TRANSFER", amount_paisa=pkr_to_paisa("5500"), reference_no="UBL-99"),
            ],
            idempotency_key="split-fail-over",
        )

    # Valid multi-tender: Bank 2,000 + Card 1,000 + Cash tendered 2,500 -> change 500, net cash drawer inflow 2,000
    res = sales.checkout(
        cashier_ctx,
        cart,
        [
            TenderInput(method_code="BANK_TRANSFER", amount_paisa=pkr_to_paisa("2000"), reference_no="UBL-4421"),
            TenderInput(method_code="MANUAL_CARD", amount_paisa=pkr_to_paisa("1000"), reference_no="POS-77"),
            TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("2500")),
        ],
        idempotency_key="split-ok-1",
    )
    assert res.grand_total_paisa == pkr_to_paisa("5000")
    assert res.paid_paisa == pkr_to_paisa("5000")
    assert res.change_paisa == pkr_to_paisa("500")

    with db.read_only() as conn:
        drawer_moves = conn.execute(
            "SELECT direction, amount_paisa FROM cash_movements WHERE session_id = ?;", (shift_id,)
        ).fetchall()
        assert len(drawer_moves) == 1
        assert drawer_moves[0]["direction"] == "IN"
        assert int(drawer_moves[0]["amount_paisa"]) == pkr_to_paisa("2000")

        pm_rows = conn.execute(
            """
            SELECT pm.code, sp.amount_paisa
            FROM sale_payments sp JOIN payment_methods pm ON pm.id = sp.payment_method_id
            WHERE sp.sale_id = ? ORDER BY sp.id ASC;
            """,
            (res.sale_id,),
        ).fetchall()
        assert [(r["code"], int(r["amount_paisa"])) for r in pm_rows] == [
            ("BANK_TRANSFER", pkr_to_paisa("2000")),
            ("MANUAL_CARD", pkr_to_paisa("1000")),
            ("CASH", pkr_to_paisa("2000")),
        ]
    db.close_thread_connection()


def test_at_09_price_override_and_discount_pin_escalation_audit(tmp_path: Path) -> None:
    """AT-09: Cashier selling below min_price or above 5% cap requires Manager PIN and logs immutable audit rows."""
    db, _, _, _, prod, inv, sales, owner_ctx, cashier_ctx, _ = _bootstrap_pos(tmp_path)
    cat = _cat_id(prod, "Bridal / Velvet")
    _, v_id, code = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat,
        name_en="Bridal Velvet 8Pc",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("10000"),
        min_price_paisa=pkr_to_paisa("9000"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="4", reason="Stock", unit_cost_paisa=pkr_to_paisa("6500"))

    # Price overridden to Rs. 8,000 (< min 9,000) + 10% order discount (> cashier cap 5%)
    cart = CartState(
        lines=[
            _cart_line(
                v_id,
                code,
                qty="1",
                rate_pkr="8000",
                catalog_rate_pkr="10000",
                min_pkr="9000",
                price_override=True,
            )
        ],
        order_disc_mode="PCT",
        order_disc_value=1000,  # 10%
        discount_reason="VIP Wedding package",
    )

    # Blocked without discount PIN & override PIN
    with pytest.raises(ValidationError, match="Manager PIN"):
        sales.checkout(
            cashier_ctx,
            cart,
            [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("7200"))],
            idempotency_key="pin-blocked-1",
        )

    # Blocked if wrong role / wrong PIN supplied
    with pytest.raises(Exception):
        sales.checkout(
            cashier_ctx,
            cart,
            [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("7200"))],
            idempotency_key="pin-blocked-2",
            override_pin_creds=("cashier1", "1111"),
            discount_pin_creds=("cashier1", "1111"),
        )

    # Authorized with Owner PIN ('5678')
    res = sales.checkout(
        cashier_ctx,
        cart,
        [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("7200"))],
        idempotency_key="pin-approved-1",
        override_pin_creds=("owner", "5678"),
        discount_pin_creds=("owner", "5678"),
    )
    assert res.grand_total_paisa == pkr_to_paisa("7200")

    with db.read_only() as conn:
        actions = [
            r["action"]
            for r in conn.execute("SELECT action FROM audit_log WHERE approver_id = ?;", (owner_ctx.user_id,)).fetchall()
        ]
        assert "POS_PRICE_OVERRIDE" in actions
        assert "POS_DISCOUNT_APPROVED" in actions
    db.close_thread_connection()


def test_it_01_e2e_02_st_05_standard_roll_virtual_bundle_checkout_void_and_snapshots(tmp_path: Path) -> None:
    """IT-01, E2E-02, ST-05: Checkout across standard, thaan roll & virtual bundle; snapshot isolation; void reversal."""
    db, ws, auth, settings, prod, inv, sales, owner_ctx, cashier_ctx, shift_id = _bootstrap_pos(tmp_path)

    cat_sheet = _cat_id(prod, "Cotton Printed")
    cat_thaan = _cat_id(prod, "Unstitched / Thaan Fabric")
    cat_bundle = _cat_id(prod, "Bedsheet Sets")

    # 1. Standard item (18% tax profile: id 2 or custom? let's inspect/create a variant with explicit tax_bps=1800)
    with db.transaction(immediate=True) as conn:
        cur = conn.execute(
            "INSERT INTO tax_profiles (name, tax_rate_bps, mode, is_active) VALUES ('GST 18%', 1800, 'EXCLUSIVE', 1);"
        )
        tax_18_id = int(cur.lastrowid)

    _, v_sheet, c_sheet = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Standard Sheet",
        base_unit_code="SET",
        tax_profile_id=tax_18_id,
        retail_price_paisa=pkr_to_paisa("2000"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_sheet, delta_qty="10", reason="Init", unit_cost_paisa=pkr_to_paisa("1200"))

    # 2. Roll fabric item
    p_thaan, v_thaan, c_thaan = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_thaan,
        name_en="Lattha Cut Fabric",
        base_unit_code="MTR",
        item_type="ROLL_FABRIC",
        retail_price_paisa=pkr_to_paisa("500"),
    )
    roll_id, _ = inv.register_roll(
        owner_ctx,
        variant_id=v_thaan,
        unit_code="MTR",
        original_length="10.000",
        unit_cost_paisa=pkr_to_paisa("300"),
        mill_lot="A1",
    )

    # 3. Virtual Bundle = 1x Standard Sheet + 2x Pillowcover
    _, v_pillow, _ = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_sheet,
        name_en="Pillow Pair",
        base_unit_code="PAIR",
        retail_price_paisa=pkr_to_paisa("600"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_pillow, delta_qty="20", reason="Init", unit_cost_paisa=pkr_to_paisa("350"))

    _, v_vbundle, c_vbundle = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat_bundle,
        name_en="Bedroom Combo Virtual",
        base_unit_code="SET",
        item_type="VIRTUAL_BUNDLE",
        retail_price_paisa=pkr_to_paisa("2500"),
    )
    inv.set_bundle_recipe(
        owner_ctx,
        bundle_variant_id=v_vbundle,
        components=[(v_sheet, "1"), (v_pillow, "1")],
    )

    # MTR unit id
    with db.read_only() as conn:
        mtr_uid = int(conn.execute("SELECT id FROM units WHERE code = 'MTR';").fetchone()[0])
        set_uid = int(conn.execute("SELECT id FROM units WHERE code = 'SET';").fetchone()[0])

    # Build mixed cart:
    # - 1x Standard Sheet (Rs.2,000 + 18% GST = Rs.2,360)
    # - 9.000 MTR Roll cut from 10.000 MTR roll -> leaves 1.000 MTR (< 1.500 remnant threshold -> REMNANT!)
    # - 2x Virtual Bundle (deducts 2 more Standard Sheets + 2 Pillow Pairs)
    cart = CartState(
        lines=[
            _cart_line(v_sheet, c_sheet, unit_id=set_uid, unit_code="SET", qty="1", rate_pkr="2000", min_pkr="0", tax_bps=1800),
            _cart_line(
                v_thaan,
                c_thaan,
                unit_id=mtr_uid,
                unit_code="MTR",
                is_continuous=True,
                qty="9.000",
                rate_pkr="500",
                min_pkr="0",
                roll_id=roll_id,
            ),
            _cart_line(v_vbundle, c_vbundle, unit_id=set_uid, unit_code="SET", qty="2", rate_pkr="2500", min_pkr="0"),
        ]
    )
    # Expected total: (2000 + 360) + (9*500=4500) + (2*2500=5000) = 11,860
    res = sales.checkout(
        cashier_ctx,
        cart,
        [TenderInput(method_code="CASH", amount_paisa=pkr_to_paisa("12000"))],
        idempotency_key="mixed-e2e-02",
    )
    assert res.grand_total_paisa == pkr_to_paisa("11860")
    assert res.change_paisa == pkr_to_paisa("140")

    # Verify roll status transitioned to REMNANT and balances deducted cleanly
    with db.read_only() as conn:
        r_after = conn.execute("SELECT remaining_length_milli, status FROM fabric_rolls WHERE id = ?;", (roll_id,)).fetchone()
        assert r_after["remaining_length_milli"] == to_milli("1.000")
        assert r_after["status"] == "REMNANT"

        sheet_bal = conn.execute("SELECT on_hand_milli FROM stock_balances WHERE variant_id = ?;", (v_sheet,)).fetchone()[0]
        pillow_bal = conn.execute("SELECT on_hand_milli FROM stock_balances WHERE variant_id = ?;", (v_pillow,)).fetchone()[0]
        assert sheet_bal == to_milli("7")   # 10 - 1 direct - 2 from virtual bundle
        assert pillow_bal == to_milli("18") # 20 - 2 from virtual bundle

    # ST-05: Mutate tax_profile rate & variant WAC after sale; historical sale_lines snapshots MUST remain untouched
    with db.transaction(immediate=True) as conn:
        conn.execute("UPDATE tax_profiles SET tax_rate_bps = 2500 WHERE id = ?;", (tax_18_id,))
        conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (pkr_to_paisa("9999"), v_sheet))

    details = sales.get_sale_details(cashier_ctx, res.sale_id)
    assert details["lines"][0]["tax_rate_snapshot_bps"] == 1800
    assert details["lines"][0]["cost_snapshot_paisa"] == pkr_to_paisa("1200")
    assert details["lines"][1]["cost_snapshot_paisa"] == pkr_to_paisa("300")
    assert details["lines"][2]["cost_snapshot_paisa"] == pkr_to_paisa("1550")  # 1200 + 350

    # IT-01: Void the sale with Manager PIN -> restores stock, roll length & status=ACTIVE, and cash drawer OUT
    sales.void_sale(
        cashier_ctx,
        sale_id=res.sale_id,
        reason="Customer cancelled order at counter",
        approver_pin_creds=("owner", "5678"),
    )

    with db.read_only() as conn:
        s_row = conn.execute("SELECT status FROM sales WHERE id = ?;", (res.sale_id,)).fetchone()
        assert s_row["status"] == "VOIDED"

        r_void = conn.execute("SELECT remaining_length_milli, status FROM fabric_rolls WHERE id = ?;", (roll_id,)).fetchone()
        assert r_void["remaining_length_milli"] == to_milli("10.000")
        assert r_void["status"] == "ACTIVE"

        sheet_bal = conn.execute("SELECT on_hand_milli FROM stock_balances WHERE variant_id = ?;", (v_sheet,)).fetchone()[0]
        pillow_bal = conn.execute("SELECT on_hand_milli FROM stock_balances WHERE variant_id = ?;", (v_pillow,)).fetchone()[0]
        assert sheet_bal == to_milli("10")
        assert pillow_bal == to_milli("20")

        net_cash = conn.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount_paisa ELSE -amount_paisa END), 0)
            FROM cash_movements WHERE session_id = ?;
            """,
            (shift_id,),
        ).fetchone()[0]
        assert int(net_cash) == 0

    assert inv.reconcile_balances(owner_ctx) == []
    db.close_thread_connection()


def test_it_07_customer_khata_limit_overdue_override_and_store_credit_fifo(tmp_path: Path) -> None:
    """IT-07: Walk-in credit denied; Khata limit/overdue enforced with PIN override; Store Credit FIFO redeemed."""
    db, _, _, settings, prod, inv, sales, owner_ctx, cashier_ctx, _ = _bootstrap_pos(tmp_path)
    cat = _cat_id(prod, "Cotton Printed")
    _, v_id, code = prod.create_product_with_variant(
        owner_ctx,
        category_id=cat,
        name_en="Quilt Cover",
        base_unit_code="SET",
        retail_price_paisa=pkr_to_paisa("4000"),
    )
    inv.adjust_stock(owner_ctx, variant_id=v_id, delta_qty="10", reason="Init", unit_cost_paisa=pkr_to_paisa("2500"))

    # Create named customer with Rs. 5,000 credit limit + Rs. 1,500 store credit (split across two FIFO vouchers)
    with db.transaction(immediate=True) as conn:
        cur = conn.execute(
            """
            INSERT INTO customers (name, phone, credit_limit_paisa, payment_terms_days, is_walkin, block_overdue_credit)
            VALUES ('Mrs. Farooq', '03001234567', ?, 7, 0, 1);
            """,
            (pkr_to_paisa("5000"),),
        )
        cust_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO store_credits (customer_id, amount_paisa, redeemed_paisa, status) VALUES (?, ?, 0, 'ACTIVE');",
            (cust_id, pkr_to_paisa("1000")),
        )
        conn.execute(
            "INSERT INTO store_credits (customer_id, amount_paisa, redeemed_paisa, status) VALUES (?, ?, 0, 'ACTIVE');",
            (cust_id, pkr_to_paisa("1000")),
        )

    # Walk-in credit blocked
    walkin_cart = CartState(customer_id=1, lines=[_cart_line(v_id, code, qty="1", rate_pkr="4000")])
    with pytest.raises(PaymentError, match="Walk-In"):
        sales.checkout(
            cashier_ctx,
            walkin_cart,
            [TenderInput(method_code="CUSTOMER_CREDIT", amount_paisa=pkr_to_paisa("4000"))],
            idempotency_key="walkin-cred",
        )

    # Redeem Rs. 1,500 Store Credit FIFO + Rs. 2,500 Customer Credit (within Rs. 5,000 limit)
    cust_cart = CartState(customer_id=cust_id, lines=[_cart_line(v_id, code, qty="1", rate_pkr="4000")])
    res1 = sales.checkout(
        cashier_ctx,
        cust_cart,
        [
            TenderInput(method_code="STORE_CREDIT", amount_paisa=pkr_to_paisa("1500")),
            TenderInput(method_code="CUSTOMER_CREDIT", amount_paisa=pkr_to_paisa("2500")),
        ],
        idempotency_key="khata-ok-1",
    )
    assert res1.balance_paisa == pkr_to_paisa("2500")
    assert res1.paid_paisa == pkr_to_paisa("1500")

    with db.read_only() as conn:
        sc_rows = conn.execute("SELECT redeemed_paisa, status FROM store_credits WHERE customer_id = ? ORDER BY id;", (cust_id,)).fetchall()
        assert [(int(r["redeemed_paisa"]), r["status"]) for r in sc_rows] == [
            (pkr_to_paisa("1000"), "REDEEMED"),
            (pkr_to_paisa("500"), "ACTIVE"),
        ]

    # Second Rs. 4,000 credit sale pushes receivable to Rs. 6,500 (> limit 5,000) -> blocked without PIN
    with pytest.raises(PaymentError, match="exceed customer limit"):
        sales.checkout(
            cashier_ctx,
            cust_cart,
            [TenderInput(method_code="CUSTOMER_CREDIT", amount_paisa=pkr_to_paisa("4000"))],
            idempotency_key="khata-over-blocked",
        )

    # Override with Manager PIN -> succeeds and logs audit
    res2 = sales.checkout(
        cashier_ctx,
        cust_cart,
        [TenderInput(method_code="CUSTOMER_CREDIT", amount_paisa=pkr_to_paisa("4000"))],
        idempotency_key="khata-over-approved",
        credit_override_pin_creds=("owner", "5678"),
    )
    assert res2.balance_paisa == pkr_to_paisa("4000")
    with db.read_only() as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'CREDIT_LIMIT_OVERRIDDEN';").fetchone()[0]
        assert cnt == 1
    db.close_thread_connection()
