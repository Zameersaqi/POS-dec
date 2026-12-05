"""Procurement Service: Suppliers, POs, GRNs with Moving WAC & Landed Cost, Supplier Bills, Payments & Purchase Returns."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.config.errors import PaymentError, StockUnavailableError, ValidationError
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.domain.quantity import to_milli
from app.repositories.audit_repo import AuditRepository
from app.repositories.inventory_repo import InventoryRepository
from app.repositories.product_repo import ProductRepository
from app.repositories.purchase_repo import PurchaseRepository
from app.repositories.sales_repo import SalesRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.inventory_service import InventoryService
from app.services.settings_service import SettingsService


@dataclass(frozen=True)
class PurchaseOrderLineInput:
    variant_id: int
    ordered_qty: str | int | Decimal
    expected_unit_cost_paisa: int = 0
    tax_profile_id: int | None = None


@dataclass(frozen=True)
class GrnLineInput:
    variant_id: int
    accepted_qty: str | int | Decimal
    rejected_qty: str | int | Decimal = "0"
    unit_cost_paisa: int = 0
    landed_extra_paisa: int = 0
    purchase_line_id: int | None = None
    roll_lengths: tuple[str | int | Decimal, ...] = ()
    roll_unit_code: str = "MTR"
    mill_lot: str = ""


@dataclass(frozen=True)
class PurchaseReturnLineInput:
    variant_id: int
    qty: str | int | Decimal
    unit_cost_paisa: int
    grn_line_id: int | None = None
    roll_id: int | None = None


class PurchaseService:
    """Service layer enforcing RBAC, over-receipt limits, Moving WAC math, and Khata supplier ledger integrity."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        inventory_service: InventoryService,
        workstation: WorkstationIdentity | None = None,
        *,
        purchase_repo: PurchaseRepository | None = None,
        product_repo: ProductRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        sales_repo: SalesRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.inventory_service = inventory_service
        self.workstation = workstation
        self.repo = purchase_repo or PurchaseRepository()
        self.product_repo = product_repo or ProductRepository()
        self.inv_repo = inventory_repo or inventory_service.repo
        self.sales_repo = sales_repo or SalesRepository()
        self.audit_repo = audit_repo or AuditRepository()

    # --- Suppliers (SCR-16) ---
    def create_supplier(
        self,
        ctx: SecurityContext,
        *,
        name: str,
        contact_person: str = "",
        phone: str = "",
        address: str = "",
        ntn_number: str = "",
        strn_number: str = "",
        payment_terms_days: int | None = None,
        opening_payable_paisa: int = 0,
        notes: str = "",
    ) -> int:
        self.auth_service.require_permission(ctx, "suppliers.manage")
        terms = (
            int(payment_terms_days)
            if payment_terms_days is not None
            else int(self.settings_service.get("sup.default_payment_terms_days") or 0)
        )
        with self.db.transaction(immediate=True) as conn:
            sid = self.repo.create_supplier(
                conn,
                name=name,
                contact_person=contact_person,
                phone=phone,
                address=address,
                ntn_number=ntn_number,
                strn_number=strn_number,
                payment_terms_days=terms,
                opening_payable_paisa=opening_payable_paisa,
                notes=notes,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="suppliers",
                entity_id=sid,
                action="SUPPLIER_CREATED",
                after={"name": name, "opening_payable_paisa": opening_payable_paisa},
            )
            return sid

    def update_supplier(
        self,
        ctx: SecurityContext,
        supplier_id: int,
        *,
        name: str,
        contact_person: str = "",
        phone: str = "",
        address: str = "",
        ntn_number: str = "",
        strn_number: str = "",
        payment_terms_days: int = 0,
        notes: str = "",
        is_active: bool = True,
    ) -> None:
        self.auth_service.require_permission(ctx, "suppliers.manage")
        with self.db.transaction(immediate=True) as conn:
            self.repo.update_supplier(
                conn,
                supplier_id,
                name=name,
                contact_person=contact_person,
                phone=phone,
                address=address,
                ntn_number=ntn_number,
                strn_number=strn_number,
                payment_terms_days=payment_terms_days,
                notes=notes,
                is_active=is_active,
            )

    def list_suppliers(
        self, ctx: SecurityContext, *, query: str = "", active_only: bool = True
    ) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.list_suppliers(conn, query=query, active_only=active_only)

    def get_supplier_payable(self, ctx: SecurityContext, supplier_id: int) -> int:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.get_supplier_payable_paisa(conn, supplier_id)

    # --- Purchase Orders (SCR-10) ---
    def create_purchase_order(
        self,
        ctx: SecurityContext,
        *,
        supplier_id: int,
        lines: list[PurchaseOrderLineInput],
        order_date: str | None = None,
        expected_date: str | None = None,
        auto_approve: bool = False,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "purchases.create_po")
        if not lines:
            raise ValidationError("Purchase order requires at least one line item.")

        parsed_lines: list[dict[str, Any]] = []
        for ln in lines:
            qty_m = to_milli(ln.ordered_qty)
            if qty_m <= 0:
                raise ValidationError("Ordered quantity must be greater than zero.")
            parsed_lines.append(
                {
                    "variant_id": ln.variant_id,
                    "ordered_qty_milli": qty_m,
                    "expected_unit_cost_paisa": int(ln.expected_unit_cost_paisa),
                    "tax_profile_id": ln.tax_profile_id,
                }
            )

        with self.db.transaction(immediate=True) as conn:
            self.repo.get_supplier(conn, supplier_id)
            for pl in parsed_lines:
                self.product_repo.ensure_require_variant(conn, pl["variant_id"])
            status = "APPROVED" if auto_approve else "DRAFT"
            po_id, po_no = self.repo.create_purchase_order(
                conn,
                supplier_id=supplier_id,
                order_date=order_date or date.today().isoformat(),
                expected_date=expected_date,
                lines=parsed_lines,
                status=status,
                created_by=ctx.user_id,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="purchases",
                entity_id=po_id,
                action="PO_CREATED",
                after={"po_no": po_no, "status": status, "line_count": len(parsed_lines)},
            )
            return po_id, po_no

    def approve_purchase_order(self, ctx: SecurityContext, purchase_id: int) -> None:
        self.auth_service.require_permission(ctx, "purchases.create_po")
        with self.db.transaction(immediate=True) as conn:
            po = self.repo.get_purchase_order(conn, purchase_id)
            if po is None:
                raise ValidationError("Purchase order not found.")
            if po["status"] != "DRAFT":
                raise ValidationError(f"Cannot approve PO in status '{po['status']}'.")
            conn.execute("UPDATE purchases SET status = 'APPROVED' WHERE id = ?;", (purchase_id,))

    def list_purchase_orders(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.list_purchase_orders(conn)

    def get_purchase_order(self, ctx: SecurityContext, purchase_id: int) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            po = self.repo.get_purchase_order(conn, purchase_id)
            if po is None:
                raise ValidationError("Purchase order not found.")
            return po

    # --- Goods Receipt Note + Moving WAC (SCR-11, AT-07, IT-08) ---
    @staticmethod
    def compute_moving_wac(
        *,
        old_qty_milli: int,
        old_wac_paisa: int,
        accepted_qty_milli: int,
        unit_cost_paisa: int,
        landed_extra_paisa: int = 0,
    ) -> tuple[int, int]:
        """Return (new_wac_paisa, effective_received_unit_cost_paisa) using exact Decimal ROUND_HALF_UP."""
        if accepted_qty_milli <= 0:
            return old_wac_paisa, unit_cost_paisa

        in_val = (Decimal(accepted_qty_milli) * Decimal(int(unit_cost_paisa)) / Decimal("1000")) + Decimal(
            int(landed_extra_paisa)
        )
        eff_in_unit = int(
            ((in_val * Decimal("1000")) / Decimal(accepted_qty_milli)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
        eff_old_qty = max(0, int(old_qty_milli))
        old_val = (Decimal(eff_old_qty) * Decimal(int(old_wac_paisa))) / Decimal("1000")
        total_qty_milli = eff_old_qty + int(accepted_qty_milli)
        new_wac = int(
            (((old_val + in_val) * Decimal("1000")) / Decimal(total_qty_milli)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        return new_wac, eff_in_unit

    def receive_grn(
        self,
        ctx: SecurityContext,
        *,
        supplier_id: int,
        lines: list[GrnLineInput],
        purchase_id: int | None = None,
        received_date: str | None = None,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "purchases.receive_grn")
        if not lines:
            raise ValidationError("GRN requires at least one item line.")

        tol_pct = Decimal(str(self.settings_service.get("po.over_receipt_tolerance_pct") or "0.0"))
        with self.db.transaction(immediate=True) as conn:
            self.repo.get_supplier(conn, supplier_id)
            if purchase_id is not None:
                po = self.repo.get_purchase_order(conn, purchase_id)
                if po is None:
                    raise ValidationError("Referenced Purchase Order not found.")
                if po["status"] in ("CANCELLED", "RECEIVED"):
                    raise ValidationError(f"Cannot receive against PO in status '{po['status']}'.")
                if po["status"] == "DRAFT":
                    conn.execute("UPDATE purchases SET status = 'APPROVED' WHERE id = ?;", (purchase_id,))

            sellable_loc_id = int(self.inv_repo.get_location_by_code(conn, "SELLABLE")["id"])
            grn_id, grn_no = self.repo.create_grn_header(
                conn,
                purchase_id=purchase_id,
                supplier_id=supplier_id,
                received_date=received_date or date.today().isoformat(),
                created_by=ctx.user_id,
            )

            for ln in lines:
                acc_m = to_milli(ln.accepted_qty)
                rej_m = to_milli(ln.rejected_qty)
                if acc_m < 0 or rej_m < 0 or (acc_m == 0 and rej_m == 0):
                    raise ValidationError("GRN line quantities must be positive.")

                v = self.product_repo.ensure_require_variant(conn, ln.variant_id)

                # Enforce PO over-receipt tolerance when linked to purchase_line_id
                if ln.purchase_line_id is not None:
                    pl = conn.execute(
                        "SELECT * FROM purchase_lines WHERE id = ?;",
                        (ln.purchase_line_id,),
                    ).fetchone()
                    if pl is None:
                        raise ValidationError("Referenced PO line not found.")
                    ordered = int(pl["ordered_qty_milli"])
                    prev_rec = int(pl["received_qty_milli"])
                    max_allowed = int(
                        (Decimal(ordered) * (Decimal("100") + tol_pct) / Decimal("100")).quantize(
                            Decimal("1"), rounding=ROUND_HALF_UP
                        )
                    )
                    if prev_rec + acc_m > max_allowed:
                        raise ValidationError(
                            f"Over-receipt exceeds PO tolerance ({tol_pct}%): "
                            f"{(prev_rec + acc_m) / 1000:.3f} > {max_allowed / 1000:.3f}."
                        )
                    conn.execute(
                        "UPDATE purchase_lines SET received_qty_milli = received_qty_milli + ? WHERE id = ?;",
                        (acc_m, ln.purchase_line_id),
                    )

                grn_line_id = self.repo.insert_grn_line(
                    conn,
                    grn_id=grn_id,
                    purchase_line_id=ln.purchase_line_id,
                    variant_id=ln.variant_id,
                    accepted_qty_milli=acc_m,
                    rejected_qty_milli=rej_m,
                    unit_cost_paisa=ln.unit_cost_paisa,
                    landed_extra_paisa=ln.landed_extra_paisa,
                )

                if acc_m > 0:
                    old_qty_milli = self.repo.get_total_on_hand_across_locations(conn, ln.variant_id)
                    new_wac, eff_unit_cost = self.compute_moving_wac(
                        old_qty_milli=old_qty_milli,
                        old_wac_paisa=int(v["wac_cost_paisa"]),
                        accepted_qty_milli=acc_m,
                        unit_cost_paisa=ln.unit_cost_paisa,
                        landed_extra_paisa=ln.landed_extra_paisa,
                    )

                    if ln.roll_lengths:
                        roll_m_list = [to_milli(rl) for rl in ln.roll_lengths]
                        if sum(roll_m_list) != acc_m:
                            raise ValidationError(
                                f"Sum of roll lengths ({sum(roll_m_list)/1000:.3f}) must match GRN accepted qty ({acc_m/1000:.3f})."
                            )
                        for rl_m in roll_m_list:
                            self.inventory_service.register_roll_in_tx(
                                conn,
                                actor_id=ctx.user_id,
                                variant_id=ln.variant_id,
                                original_length_milli=rl_m,
                                unit_code=ln.roll_unit_code,
                                unit_cost_paisa=eff_unit_cost,
                                mill_lot=ln.mill_lot,
                                location_code="SELLABLE",
                                source_type="GRN",
                                grn_line_id=grn_line_id,
                            )
                    else:
                        self.inv_repo.append_movement_and_update_balance(
                            conn,
                            variant_id=ln.variant_id,
                            location_id=sellable_loc_id,
                            qty_in_milli=acc_m,
                            source_type="GRN",
                            source_id=grn_id,
                            unit_cost_snapshot_paisa=eff_unit_cost,
                            created_by=ctx.user_id,
                            allow_negative=False,
                        )

                    conn.execute(
                        "UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;",
                        (new_wac, ln.variant_id),
                    )

            # Update PO aggregate fulfillment status
            if purchase_id is not None:
                po_lines = self.repo.get_purchase_lines(conn, purchase_id)
                all_done = all(int(x["received_qty_milli"]) >= int(x["ordered_qty_milli"]) for x in po_lines)
                any_rec = any(int(x["received_qty_milli"]) > 0 for x in po_lines)
                if all_done:
                    conn.execute("UPDATE purchases SET status = 'RECEIVED' WHERE id = ?;", (purchase_id,))
                elif any_rec:
                    conn.execute("UPDATE purchases SET status = 'PARTIALLY_RECEIVED' WHERE id = ?;", (purchase_id,))

            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="goods_receipts",
                entity_id=grn_id,
                action="GRN_POSTED",
                after={"grn_no": grn_no, "purchase_id": purchase_id, "line_count": len(lines)},
            )
            return grn_id, grn_no

    def list_grns(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.list_grns(conn)

    # --- Supplier Invoices / Bills (T45, SCR-12) ---
    def post_purchase_invoice(
        self,
        ctx: SecurityContext,
        *,
        supplier_id: int,
        supplier_bill_no: str,
        grn_id: int | None,
        subtotal_paisa: int,
        tax_paisa: int = 0,
        freight_paisa: int = 0,
        loading_paisa: int = 0,
        bill_date: str | None = None,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "purchases.post_bill")
        if not supplier_bill_no.strip():
            raise ValidationError("Supplier bill number is required.")
        if bool(self.settings_service.get("pur.require_grn_for_bill")) and grn_id is None:
            raise ValidationError("A physical Goods Receipt (GRN) is required before posting a supplier bill.")

        total = int(subtotal_paisa) + int(tax_paisa) + int(freight_paisa) + int(loading_paisa)
        if total < 0:
            raise ValidationError("Total invoice amount cannot be negative.")

        with self.db.transaction(immediate=True) as conn:
            self.repo.get_supplier(conn, supplier_id)
            if grn_id is not None:
                grn = self.repo.get_grn(conn, grn_id)
                if grn is None or int(grn["supplier_id"]) != supplier_id:
                    raise ValidationError("GRN does not match selected supplier.")
            pinv_id, pinv_no = self.repo.insert_purchase_invoice(
                conn,
                supplier_id=supplier_id,
                supplier_bill_no=supplier_bill_no,
                grn_id=grn_id,
                bill_date=bill_date or date.today().isoformat(),
                subtotal_paisa=subtotal_paisa,
                tax_paisa=tax_paisa,
                freight_paisa=freight_paisa,
                loading_paisa=loading_paisa,
                total_paisa=total,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="purchase_invoices",
                entity_id=pinv_id,
                action="SUPPLIER_BILL_POSTED",
                after={"pinv_no": pinv_no, "supplier_bill_no": supplier_bill_no, "total_paisa": total},
            )
            return pinv_id, pinv_no

    def list_purchase_invoices(
        self, ctx: SecurityContext, *, supplier_id: int | None = None
    ) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.list_purchase_invoices(conn, supplier_id=supplier_id)

    # --- Supplier Payments (T46, T68) ---
    def pay_supplier(
        self,
        ctx: SecurityContext,
        *,
        supplier_id: int,
        amount_paisa: int,
        source: str,
        reference_no: str = "",
        pay_date: str | None = None,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "purchases.pay")
        if amount_paisa <= 0:
            raise PaymentError("Payment amount must be greater than zero.")
        src = source.strip().upper()
        if src not in ("CASH", "BANK"):
            raise PaymentError("Supplier payment source must be CASH or BANK.")

        with self.db.transaction(immediate=True) as conn:
            self.repo.get_supplier(conn, supplier_id)
            pay_id, pay_no = self.repo.insert_supplier_payment(
                conn,
                supplier_id=supplier_id,
                pay_date=pay_date or date.today().isoformat(),
                amount_paisa=amount_paisa,
                source=src,
                reference_no=reference_no,
                created_by=ctx.user_id,
            )
            self.repo.allocate_supplier_payment(
                conn,
                supplier_payment_id=pay_id,
                supplier_id=supplier_id,
                amount_paisa=amount_paisa,
            )
            if src == "CASH" and self.workstation is not None:
                shift = self.sales_repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
                if shift is not None:
                    self.sales_repo.append_cash_movement(
                        conn,
                        session_id=int(shift["id"]),
                        direction="OUT",
                        source_type="SUPPLIER_PAYMENT",
                        source_id=pay_id,
                        amount_paisa=amount_paisa,
                        reason=f"Supplier payout {pay_no}",
                    )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="supplier_payments",
                entity_id=pay_id,
                action="SUPPLIER_PAID",
                after={"pay_no": pay_no, "amount_paisa": amount_paisa, "source": src},
            )
            return pay_id, pay_no

    # --- Purchase Returns / Debit Notes (T47, T69, SCR-15) ---
    def create_purchase_return(
        self,
        ctx: SecurityContext,
        *,
        supplier_id: int,
        lines: list[PurchaseReturnLineInput],
        settlement_mode: str,
        reason: str,
        original_grn_id: int | None = None,
        original_pinv_id: int | None = None,
        return_date: str | None = None,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "purchases.create_return")
        if not lines:
            raise ValidationError("Purchase return requires at least one item line.")
        if not reason.strip():
            raise ValidationError("A return reason is mandatory.")
        mode = settlement_mode.strip().upper()
        if mode not in ("DEBIT_NOTE", "CASH_REFUND", "BANK_REFUND"):
            raise ValidationError("Settlement mode must be DEBIT_NOTE, CASH_REFUND, or BANK_REFUND.")

        with self.db.transaction(immediate=True) as conn:
            self.repo.get_supplier(conn, supplier_id)
            sellable_loc_id = int(self.inv_repo.get_location_by_code(conn, "SELLABLE")["id"])

            pr_id, pr_no = self.repo.insert_purchase_return(
                conn,
                original_grn_id=original_grn_id,
                original_pinv_id=original_pinv_id,
                supplier_id=supplier_id,
                return_date=return_date or date.today().isoformat(),
                settlement_mode=mode,
                reason=reason,
                created_by=ctx.user_id,
            )

            refund_total_paisa = 0
            for ln in lines:
                qty_m = to_milli(ln.qty)
                if qty_m <= 0:
                    raise ValidationError("Returned quantity must be greater than zero.")
                self.product_repo.ensure_require_variant(conn, ln.variant_id)
                if ln.roll_id is not None:
                    roll = self.inv_repo.get_fabric_roll(conn, ln.roll_id)
                    if roll is None:
                        raise ValidationError("Fabric roll not found.")
                    if int(roll["remaining_length_milli"]) < qty_m:
                        raise StockUnavailableError("Cannot return more meters than remaining on fabric roll.")
                    rem_after = int(roll["remaining_length_milli"]) - qty_m
                    new_st = "EXHAUSTED" if rem_after == 0 else "ACTIVE"
                    self.inv_repo.update_roll_remaining(
                        conn, roll_id=ln.roll_id, remaining_after_milli=rem_after, status=new_st
                    )
                    self.inv_repo.append_roll_movement(
                        conn,
                        roll_id=ln.roll_id,
                        delta_milli=-qty_m,
                        remaining_after_milli=rem_after,
                        source_type="PURCHASE_RETURN",
                        source_id=pr_id,
                        reason=f"Purchase Return {pr_no}",
                        created_by=ctx.user_id,
                    )

                self.inv_repo.append_movement_and_update_balance(
                    conn,
                    variant_id=ln.variant_id,
                    location_id=sellable_loc_id,
                    qty_out_milli=qty_m,
                    source_type="PURCHASE_RETURN",
                    source_id=pr_id,
                    unit_cost_snapshot_paisa=ln.unit_cost_paisa,
                    created_by=ctx.user_id,
                    allow_negative=False,
                )
                self.repo.insert_purchase_return_line(
                    conn,
                    return_id=pr_id,
                    grn_line_id=ln.grn_line_id,
                    variant_id=ln.variant_id,
                    qty_milli=qty_m,
                    unit_cost_paisa=ln.unit_cost_paisa,
                    roll_id=ln.roll_id,
                )
                refund_total_paisa += int(
                    ((Decimal(qty_m) * Decimal(int(ln.unit_cost_paisa))) / Decimal("1000")).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )

            if mode == "CASH_REFUND" and refund_total_paisa > 0 and self.workstation is not None:
                shift = self.sales_repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
                if shift is not None:
                    self.sales_repo.append_cash_movement(
                        conn,
                        session_id=int(shift["id"]),
                        direction="IN",
                        source_type="PURCHASE_RETURN",
                        source_id=pr_id,
                        amount_paisa=refund_total_paisa,
                        reason=f"Cash refund {pr_no}",
                    )

            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="purchase_returns",
                entity_id=pr_id,
                action="PURCHASE_RETURN_POSTED",
                after={"pr_no": pr_no, "settlement_mode": mode, "refund_total_paisa": refund_total_paisa},
                reason=reason.strip(),
            )
            return pr_id, pr_no
