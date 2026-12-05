"""Atomic Checkout, Multi-Tender Split, Virtual Bundle Deduction, Void Reversal & Idempotency Service."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.config.errors import PaymentError, ValidationError
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.domain.cart import CartCalculation, CartCalculator, CartState
from app.repositories.audit_repo import AuditRepository
from app.repositories.inventory_repo import InventoryRepository
from app.repositories.product_repo import ProductRepository
from app.repositories.sales_repo import SalesRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.inventory_service import InventoryService
from app.services.settings_service import SettingsService


@dataclass(frozen=True)
class TenderInput:
    method_code: str
    amount_paisa: int
    reference_no: str = ""


@dataclass(frozen=True)
class CheckoutResult:
    sale_id: int
    invoice_no: str
    grand_total_paisa: int
    paid_paisa: int
    balance_paisa: int
    change_paisa: int
    already_posted: bool = False


class SalesService:
    """Service layer guaranteeing atomic ACID POS checkout, split tenders, and void reversals."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        inventory_service: InventoryService,
        workstation: WorkstationIdentity,
        *,
        sales_repo: SalesRepository | None = None,
        product_repo: ProductRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.inventory_service = inventory_service
        self.workstation = workstation
        self.repo = sales_repo or SalesRepository()
        self.product_repo = product_repo or ProductRepository()
        self.inv_repo = inventory_repo or inventory_service.repo
        self.audit_repo = audit_repo or AuditRepository()

    def checkout(
        self,
        ctx: SecurityContext,
        cart: CartState,
        tenders: list[TenderInput],
        *,
        idempotency_key: str | None = None,
        override_pin_creds: tuple[str, str] | None = None,
        discount_pin_creds: tuple[str, str] | None = None,
        credit_override_pin_creds: tuple[str, str] | None = None,
        _inject_failure_after_lines: bool = False,
    ) -> CheckoutResult:
        """Execute full checkout atomically inside one BEGIN IMMEDIATE transaction."""
        self.auth_service.require_permission(ctx, "pos.create_sale")
        if not cart.lines:
            raise ValidationError("Cannot complete checkout on an empty cart.")

        idem_key = (idempotency_key or str(uuid.uuid4())).strip()

        # Idempotency fast-path (AT-04)
        with self.db.read_only() as conn:
            existing = self.repo.find_sale_by_idempotency_key(conn, idem_key)
            if existing is not None:
                return CheckoutResult(
                    sale_id=int(existing["id"]),
                    invoice_no=str(existing["invoice_no"]),
                    grand_total_paisa=int(existing["grand_total_paisa"]),
                    paid_paisa=int(existing["paid_paisa"]),
                    balance_paisa=int(existing["balance_paisa"]),
                    change_paisa=0,
                    already_posted=True,
                )

        # Authoritative service-side cart recomputation
        cashier_cap = Decimal(str(self.settings_service.get("disc.cashier_max_pct") or "5.0"))
        max_cap = Decimal(str(self.settings_service.get("disc.max_total_discount_pct") or "25.0"))
        reason_thresh = int(self.settings_service.get("disc.require_reason_above_paisa") or 500000)
        enforce_min = bool(self.settings_service.get("prod.enforce_min_price"))
        allow_neg = bool(self.settings_service.get("pos.allow_negative_stock"))
        require_ref = bool(self.settings_service.get("pay.require_ref_for_bank_wallet"))
        block_overdue = bool(self.settings_service.get("cust.block_overdue_credit_sales"))
        allow_walkin_credit = bool(self.settings_service.get("cust.allow_walkin_credit"))
        points_per_paisa = Decimal(str(self.settings_service.get("loyalty.points_per_paisa") or "0"))

        calc: CartCalculation = CartCalculator.compute(
            cart,
            cashier_max_disc_pct=cashier_cap,
            max_total_disc_pct=max_cap,
            require_reason_above_paisa=reason_thresh,
            enforce_min_price_global=enforce_min,
        )

        if calc.exceeds_max_discount_cap:
            raise ValidationError(
                f"Total discount ({calc.effective_discount_pct}%) exceeds store maximum cap ({max_cap}%)."
            )
        if calc.requires_discount_reason:
            raise ValidationError("A discount reason is required above the configured threshold.")

        discount_approver_id = cart.discount_approver_id
        if calc.requires_discount_pin:
            if ctx.has_permission("pos.approve_discount"):
                discount_approver_id = ctx.user_id
            elif discount_pin_creds is not None:
                sup = self.auth_service.verify_manager_pin(
                    discount_pin_creds[0],
                    discount_pin_creds[1],
                    required_permission="pos.approve_discount",
                )
                discount_approver_id = sup.user_id
            else:
                raise ValidationError("Manager PIN approval is required for discount exceeding cashier limit.")

        price_approver_id: int | None = None
        if calc.requires_min_price_pin:
            if ctx.has_permission("pos.override_price"):
                price_approver_id = ctx.user_id
            elif override_pin_creds is not None:
                sup = self.auth_service.verify_manager_pin(
                    override_pin_creds[0],
                    override_pin_creds[1],
                    required_permission="pos.override_price",
                )
                price_approver_id = sup.user_id
            else:
                raise ValidationError("Manager PIN approval is required for selling below minimum price.")

        # Validate tenders & amounts
        grand_total = calc.grand_total_paisa
        if grand_total > 0 and not tenders:
            raise PaymentError("At least one payment tender is required.")

        cash_tender_total = 0
        non_cash_tender_total = 0
        credit_tender_total = 0
        parsed_tenders: list[tuple[dict[str, Any], int, str]] = []

        with self.db.transaction(immediate=True) as conn:
            # Double-check idempotency inside write lock
            existing = self.repo.find_sale_by_idempotency_key(conn, idem_key)
            if existing is not None:
                return CheckoutResult(
                    sale_id=int(existing["id"]),
                    invoice_no=str(existing["invoice_no"]),
                    grand_total_paisa=int(existing["grand_total_paisa"]),
                    paid_paisa=int(existing["paid_paisa"]),
                    balance_paisa=int(existing["balance_paisa"]),
                    change_paisa=0,
                    already_posted=True,
                )

            for t in tenders:
                if t.amount_paisa <= 0:
                    raise PaymentError("Tender amounts must be greater than zero.")
                pm = self.repo.get_payment_method_by_code(conn, t.method_code)
                if require_ref and int(pm["requires_reference"]) == 1 and not t.reference_no.strip():
                    raise PaymentError(f"Transaction reference number is required for {pm['name']}.")
                mcode = str(pm["code"])
                if mcode == "CASH":
                    cash_tender_total += int(t.amount_paisa)
                else:
                    non_cash_tender_total += int(t.amount_paisa)
                    if mcode == "CUSTOMER_CREDIT":
                        credit_tender_total += int(t.amount_paisa)
                parsed_tenders.append((pm, int(t.amount_paisa), t.reference_no.strip()))

            if non_cash_tender_total > grand_total:
                raise PaymentError("Non-cash tenders cannot exceed the invoice grand total.")
            total_tendered = cash_tender_total + non_cash_tender_total
            if total_tendered < grand_total:
                raise PaymentError(
                    f"Insufficient tender amount ({total_tendered / 100:.2f} < {grand_total / 100:.2f})."
                )

            change_paisa = total_tendered - grand_total
            net_cash_collected = max(0, cash_tender_total - change_paisa)
            paid_paisa = grand_total - credit_tender_total
            balance_paisa = credit_tender_total

            customer_id = cart.customer_id or 1
            customer = self.repo.get_customer(conn, customer_id)

            # Validate STORE_CREDIT and CUSTOMER_CREDIT rules
            store_credit_total = sum(amt for pm, amt, _ in parsed_tenders if pm["code"] == "STORE_CREDIT")
            if store_credit_total > 0:
                if int(customer["is_walkin"]) == 1:
                    raise PaymentError("Select a named customer account to redeem Store Credit.")
                self.repo.redeem_store_credit_fifo(
                    conn, customer_id=customer_id, amount_paisa=store_credit_total
                )

            if credit_tender_total > 0:
                self.auth_service.require_permission(ctx, "pos.credit_sale")
                if int(customer["is_walkin"]) == 1 and not allow_walkin_credit:
                    raise PaymentError("Customer Credit (Khata) is not permitted for Walk-In Customer.")

                curr_rec = self.repo.get_customer_receivable_paisa(conn, customer_id)
                limit_p = int(customer["credit_limit_paisa"])
                overdue_cnt = self.repo.get_overdue_invoice_count(
                    conn, customer_id, payment_terms_days=int(customer["payment_terms_days"])
                )
                needs_credit_override = (
                    (curr_rec + credit_tender_total > limit_p)
                    or (block_overdue and int(customer["block_overdue_credit"]) == 1 and overdue_cnt > 0)
                )
                if needs_credit_override:
                    approved = False
                    if credit_override_pin_creds is not None:
                        sup = self.auth_service.verify_manager_pin(
                            credit_override_pin_creds[0],
                            credit_override_pin_creds[1],
                            required_permission="customers.override_credit_limit",
                        )
                        approved = True
                        self.audit_repo.record_audit(
                            conn,
                            actor_id=ctx.user_id,
                            approver_id=sup.user_id,
                            entity="customers",
                            entity_id=customer_id,
                            action="CREDIT_LIMIT_OVERRIDDEN",
                            after={"new_credit_paisa": credit_tender_total, "projected_balance": curr_rec + credit_tender_total},
                        )
                    elif ctx.has_permission("customers.override_credit_limit"):
                        approved = True
                    if not approved:
                        if overdue_cnt > 0 and block_overdue and int(customer["block_overdue_credit"]) == 1:
                            raise PaymentError("Customer has overdue invoices; Manager override required for credit sale.")
                        raise PaymentError(
                            f"Credit sale would exceed customer limit ({(curr_rec + credit_tender_total) / 100:.2f} > {limit_p / 100:.2f})."
                        )

            # Open cash shift check whenever physical cash drawer moves
            open_shift = self.repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
            if net_cash_collected > 0 and open_shift is None:
                raise PaymentError(
                    f"No OPEN cash shift on workstation '{self.workstation.workstation_id}'. Open a shift before accepting Cash."
                )
            shift_id = int(open_shift["id"]) if open_shift is not None else None

            invoice_no = self.repo.allocate_invoice_no(conn)
            sale_id = self.repo.insert_sale(
                conn,
                invoice_no=invoice_no,
                idempotency_key=idem_key,
                customer_id=customer_id,
                price_tier=cart.price_tier,
                subtotal_paisa=calc.subtotal_paisa,
                line_disc_paisa=calc.line_disc_paisa,
                order_disc_paisa=calc.order_disc_paisa,
                tax_paisa=calc.tax_paisa,
                grand_total_paisa=grand_total,
                paid_paisa=paid_paisa,
                balance_paisa=balance_paisa,
                shift_id=shift_id,
                workstation_id=self.workstation.workstation_id,
                cashier_id=ctx.user_id,
            )

            sellable_loc = self.inv_repo.get_location_by_code(conn, "SELLABLE")
            sellable_loc_id = int(sellable_loc["id"])

            # Persist frozen sale_lines & deduct stock/rolls/virtual-bundles atomically
            for cl in calc.lines:
                ln = cl.source
                v = self.product_repo.ensure_require_variant(conn, ln.variant_id)
                cost_snapshot = int(v["wac_cost_paisa"])

                if int(v["track_stock"]) == 1:
                    itype = str(v["item_type"])
                    if itype == "ROLL_FABRIC":
                        if ln.roll_id is None:
                            raise ValidationError(f"Fabric roll selection is required for '{ln.product_name}'.")
                        roll_row = self.inv_repo.get_fabric_roll(conn, ln.roll_id)
                        if roll_row is None:
                            raise ValidationError("Selected fabric roll not found.")
                        cost_snapshot = int(roll_row["unit_cost_paisa"])
                        self.inventory_service.cut_roll_in_tx(
                            conn,
                            actor_id=ctx.user_id,
                            roll_id=ln.roll_id,
                            cut_length_milli=ln.qty_milli,
                            source_type="SALE",
                            source_id=sale_id,
                            reason=f"Sale {invoice_no}",
                        )
                    elif itype == "VIRTUAL_BUNDLE":
                        comps = self.inv_repo.get_bundle_components(conn, ln.variant_id)
                        if not comps:
                            raise ValidationError(f"Virtual bundle '{ln.product_name}' has no component recipe.")
                        bundle_cost_per_unit = 0
                        whole_bundles = Decimal(ln.qty_milli) / Decimal("1000")
                        for c in comps:
                            comp_req_milli = int(
                                (Decimal(int(c["qty_milli"])) * whole_bundles).quantize(
                                    Decimal("1"), rounding=ROUND_HALF_UP
                                )
                            )
                            comp_wac = int(c["component_wac_paisa"])
                            bundle_cost_per_unit += int(
                                ((Decimal(int(c["qty_milli"])) * Decimal(comp_wac)) / Decimal("1000")).quantize(
                                    Decimal("1"), rounding=ROUND_HALF_UP
                                )
                            )
                            self.inv_repo.append_movement_and_update_balance(
                                conn,
                                variant_id=int(c["component_variant_id"]),
                                location_id=sellable_loc_id,
                                qty_out_milli=comp_req_milli,
                                source_type="SALE",
                                source_id=sale_id,
                                unit_cost_snapshot_paisa=comp_wac,
                                created_by=ctx.user_id,
                                allow_negative=allow_neg,
                            )
                        cost_snapshot = bundle_cost_per_unit
                    else:
                        base_out_milli = self.inventory_service.convert_to_product_base_in_tx(
                            conn,
                            qty_milli=ln.qty_milli,
                            from_unit_id=ln.unit_id,
                            to_base_unit_id=int(v["base_unit_id"]),
                            product_id=int(v["product_id"]),
                        )
                        self.inv_repo.append_movement_and_update_balance(
                            conn,
                            variant_id=ln.variant_id,
                            location_id=sellable_loc_id,
                            qty_out_milli=base_out_milli,
                            source_type="SALE",
                            source_id=sale_id,
                            unit_cost_snapshot_paisa=cost_snapshot,
                            created_by=ctx.user_id,
                            allow_negative=allow_neg,
                        )

                sl_id = self.repo.insert_sale_line(
                    conn,
                    sale_id=sale_id,
                    line_no=cl.line_no,
                    variant_id=ln.variant_id,
                    roll_id=ln.roll_id,
                    qty_milli=ln.qty_milli,
                    unit_id=ln.unit_id,
                    unit_rate_paisa=ln.unit_rate_paisa,
                    line_disc_paisa=cl.line_disc_paisa,
                    order_disc_alloc_paisa=cl.order_disc_alloc_paisa,
                    tax_rate_snapshot_bps=ln.tax_rate_bps,
                    tax_paisa=cl.tax_paisa,
                    line_total_paisa=cl.line_total_paisa,
                    cost_snapshot_paisa=cost_snapshot,
                    price_override=ln.price_override,
                )
                if ln.price_override:
                    self.audit_repo.record_audit(
                        conn,
                        actor_id=ctx.user_id,
                        approver_id=ln.override_approver_id or price_approver_id,
                        entity="sale_lines",
                        entity_id=sl_id,
                        action="POS_PRICE_OVERRIDE",
                        before={"catalog_rate_paisa": ln.catalog_unit_rate_paisa},
                        after={"override_rate_paisa": ln.unit_rate_paisa, "invoice_no": invoice_no},
                    )

            if _inject_failure_after_lines:
                raise RuntimeError("Simulated mid-checkout failure to verify ACID rollback.")

            # Persist applied sale_payments and cash_movements (strictly CASH drawer isolation)
            cash_remaining_to_apply = net_cash_collected
            for pm, amt, ref in parsed_tenders:
                if pm["code"] == "CASH":
                    applied = min(amt, cash_remaining_to_apply)
                    cash_remaining_to_apply -= applied
                    if applied <= 0:
                        continue
                    self.repo.insert_sale_payment(
                        conn,
                        sale_id=sale_id,
                        payment_method_id=int(pm["id"]),
                        amount_paisa=applied,
                        reference_no=ref,
                    )
                    if shift_id is not None and int(pm["affects_cash_drawer"]) == 1:
                        self.repo.append_cash_movement(
                            conn,
                            session_id=shift_id,
                            direction="IN",
                            source_type="SALE",
                            source_id=sale_id,
                            amount_paisa=applied,
                            reason=f"Cash sale {invoice_no}",
                        )
                else:
                    self.repo.insert_sale_payment(
                        conn,
                        sale_id=sale_id,
                        payment_method_id=int(pm["id"]),
                        amount_paisa=amt,
                        reference_no=ref,
                    )

            if discount_approver_id is not None:
                self.audit_repo.record_audit(
                    conn,
                    actor_id=ctx.user_id,
                    approver_id=discount_approver_id,
                    entity="sales",
                    entity_id=sale_id,
                    action="POS_DISCOUNT_APPROVED",
                    after={
                        "invoice_no": invoice_no,
                        "discount_pct": str(calc.effective_discount_pct),
                        "reason": cart.discount_reason,
                    },
                )

            if points_per_paisa > 0 and int(customer["is_walkin"]) == 0 and paid_paisa > 0:
                pts = int((Decimal(paid_paisa) * points_per_paisa).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                if pts > 0:
                    self.repo.append_loyalty_points(
                        conn,
                        customer_id=customer_id,
                        sale_id=sale_id,
                        points_delta=pts,
                        reason=f"Earned on {invoice_no}",
                    )

            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="sales",
                entity_id=sale_id,
                action="SALE_POSTED",
                after={"invoice_no": invoice_no, "grand_total_paisa": grand_total, "balance_paisa": balance_paisa},
            )

            return CheckoutResult(
                sale_id=sale_id,
                invoice_no=invoice_no,
                grand_total_paisa=grand_total,
                paid_paisa=paid_paisa,
                balance_paisa=balance_paisa,
                change_paisa=change_paisa,
                already_posted=False,
            )

    def void_sale(
        self,
        ctx: SecurityContext,
        *,
        sale_id: int,
        reason: str,
        approver_pin_creds: tuple[str, str] | None = None,
    ) -> None:
        """Void a posted sale cleanly with full stock/roll/cash compensating reversals (IT-01)."""
        if not reason.strip():
            raise ValidationError("A void reason is mandatory.")

        approver_id: int | None = None
        if ctx.has_permission("pos.void_sale"):
            approver_id = ctx.user_id
        elif approver_pin_creds is not None:
            sup = self.auth_service.verify_manager_pin(
                approver_pin_creds[0], approver_pin_creds[1], required_permission="pos.void_sale"
            )
            approver_id = sup.user_id
        else:
            self.auth_service.require_permission(ctx, "pos.void_sale")

        with self.db.transaction(immediate=True) as conn:
            sale = self.repo.get_sale(conn, sale_id)
            if sale is None:
                raise ValidationError("Sale invoice not found.")
            if sale["status"] == "VOIDED":
                raise ValidationError(f"Invoice '{sale['invoice_no']}' is already voided.")

            conn.execute("UPDATE sales SET status = 'VOIDED' WHERE id = ?;", (sale_id,))
            sellable_loc = self.inv_repo.get_location_by_code(conn, "SELLABLE")
            sellable_loc_id = int(sellable_loc["id"])

            lines = self.repo.get_sale_lines(conn, sale_id)
            for ln in lines:
                if int(ln["track_stock"]) != 1:
                    continue
                itype = str(ln["item_type"])
                qty_milli = int(ln["qty_milli"])
                if itype == "ROLL_FABRIC" and ln["roll_id"] is not None:
                    roll = self.inv_repo.get_fabric_roll(conn, int(ln["roll_id"]))
                    if roll is not None:
                        rem_after = int(roll["remaining_length_milli"]) + qty_milli
                        thresh = self.inventory_service._remnant_threshold_in_roll_unit(
                            conn, str(roll["unit_code"]), int(roll["product_id"])
                        )
                        new_status = "REMNANT" if rem_after < thresh else "ACTIVE"
                        self.inv_repo.update_roll_remaining(
                            conn, roll_id=int(roll["id"]), remaining_after_milli=rem_after, status=new_status
                        )
                        self.inv_repo.append_roll_movement(
                            conn,
                            roll_id=int(roll["id"]),
                            delta_milli=qty_milli,
                            remaining_after_milli=rem_after,
                            source_type="SALE_VOID",
                            source_id=sale_id,
                            reason=f"Void {sale['invoice_no']}: {reason.strip()}",
                            created_by=ctx.user_id,
                        )
                        base_in = self.inventory_service.convert_to_product_base_in_tx(
                            conn,
                            qty_milli=qty_milli,
                            from_unit_id=int(roll["unit_id"]),
                            to_base_unit_id=int(roll["base_unit_id"]),
                            product_id=int(roll["product_id"]),
                        )
                        self.inv_repo.append_movement_and_update_balance(
                            conn,
                            variant_id=int(ln["variant_id"]),
                            location_id=sellable_loc_id,
                            qty_in_milli=base_in,
                            source_type="SALE_VOID",
                            source_id=sale_id,
                            unit_cost_snapshot_paisa=int(ln["cost_snapshot_paisa"]),
                            created_by=ctx.user_id,
                        )
                elif itype == "VIRTUAL_BUNDLE":
                    comps = self.inv_repo.get_bundle_components(conn, int(ln["variant_id"]))
                    whole_bundles = Decimal(qty_milli) / Decimal("1000")
                    for c in comps:
                        comp_in = int(
                            (Decimal(int(c["qty_milli"])) * whole_bundles).quantize(
                                Decimal("1"), rounding=ROUND_HALF_UP
                            )
                        )
                        self.inv_repo.append_movement_and_update_balance(
                            conn,
                            variant_id=int(c["component_variant_id"]),
                            location_id=sellable_loc_id,
                            qty_in_milli=comp_in,
                            source_type="SALE_VOID",
                            source_id=sale_id,
                            unit_cost_snapshot_paisa=int(c["component_wac_paisa"]),
                            created_by=ctx.user_id,
                        )
                else:
                    base_in = self.inventory_service.convert_to_product_base_in_tx(
                        conn,
                        qty_milli=qty_milli,
                        from_unit_id=int(ln["unit_id"]),
                        to_base_unit_id=int(ln["base_unit_id"]),
                        product_id=int(ln["product_id"]),
                    )
                    self.inv_repo.append_movement_and_update_balance(
                        conn,
                        variant_id=int(ln["variant_id"]),
                        location_id=sellable_loc_id,
                        qty_in_milli=base_in,
                        source_type="SALE_VOID",
                        source_id=sale_id,
                        unit_cost_snapshot_paisa=int(ln["cost_snapshot_paisa"]),
                        created_by=ctx.user_id,
                    )

            # Compensate cash drawer movements if CASH was received
            payments = self.repo.get_sale_payments(conn, sale_id)
            cash_paid = sum(int(p["amount_paisa"]) for p in payments if int(p["affects_cash_drawer"]) == 1)
            if cash_paid > 0:
                target_shift = self.repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
                sid = int(target_shift["id"]) if target_shift is not None else sale["shift_id"]
                if sid is not None:
                    self.repo.append_cash_movement(
                        conn,
                        session_id=int(sid),
                        direction="OUT",
                        source_type="SALE_VOID",
                        source_id=sale_id,
                        amount_paisa=cash_paid,
                        reason=f"Void refund for {sale['invoice_no']}: {reason.strip()}",
                    )

            # Reverse loyalty points if earned
            pts_row = conn.execute(
                "SELECT COALESCE(SUM(points_delta), 0) FROM loyalty_ledger WHERE sale_id = ?;",
                (sale_id,),
            ).fetchone()
            pts_earned = int(pts_row[0]) if pts_row else 0
            if pts_earned != 0 and sale["customer_id"] is not None:
                self.repo.append_loyalty_points(
                    conn,
                    customer_id=int(sale["customer_id"]),
                    sale_id=sale_id,
                    points_delta=-pts_earned,
                    reason=f"Void reversal {sale['invoice_no']}",
                )

            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                approver_id=approver_id,
                entity="sales",
                entity_id=sale_id,
                action="SALE_VOIDED",
                before={"status": "POSTED"},
                after={"status": "VOIDED", "invoice_no": sale["invoice_no"]},
                reason=reason.strip(),
            )

    def get_sale_details(self, ctx: SecurityContext, sale_id: int) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "pos.create_sale")
        with self.db.read_only() as conn:
            sale = self.repo.get_sale(conn, sale_id)
            if sale is None:
                raise ValidationError("Sale not found.")
            sale["lines"] = self.repo.get_sale_lines(conn, sale_id)
            sale["payments"] = self.repo.get_sale_payments(conn, sale_id)
            return sale

    def list_sales(self, ctx: SecurityContext, *, query: str = "", limit: int = 200) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "pos.create_sale")
        with self.db.read_only() as conn:
            return self.repo.list_sales(conn, query=query, limit=limit)
