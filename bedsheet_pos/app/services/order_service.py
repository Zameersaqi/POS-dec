"""Customer Khata, Measurements, Quotations, Advance Orders, Stitching Work Orders & Delivery/COD Service."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.config.errors import PaymentError, ValidationError
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.domain.cart import CartLine, CartState
from app.domain.quantity import to_milli
from app.repositories.audit_repo import AuditRepository
from app.repositories.inventory_repo import InventoryRepository
from app.repositories.order_repo import OrderRepository
from app.repositories.party_repo import PartyRepository
from app.repositories.product_repo import ProductRepository
from app.repositories.sales_repo import SalesRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.inventory_service import InventoryService
from app.services.sales_service import CheckoutResult, SalesService, TenderInput
from app.services.settings_service import SettingsService


@dataclass(frozen=True)
class QuoteLineInput:
    variant_id: int
    qty: str | int | Decimal
    unit_id: int | None = None
    proposed_rate_paisa: int = 0
    discount_paisa: int = 0


@dataclass(frozen=True)
class SalesOrderLineInput:
    variant_id: int
    qty: str | int | Decimal
    agreed_rate_paisa: int


@dataclass(frozen=True)
class StitchingLineInput:
    line_kind: str  # FABRIC_ISSUED | LABOUR | CHARGE
    variant_id: int | None = None
    qty: str | int | Decimal = "0"
    rate_paisa: int = 0
    roll_id: int | None = None


class OrderService:
    """Service coordinating customer Khata receipts, quotes, advance bookings, stitching jobs, and deliveries."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        inventory_service: InventoryService,
        sales_service: SalesService,
        workstation: WorkstationIdentity | None = None,
        *,
        party_repo: PartyRepository | None = None,
        order_repo: OrderRepository | None = None,
        product_repo: ProductRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        sales_repo: SalesRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.inventory_service = inventory_service
        self.sales_service = sales_service
        self.workstation = workstation
        self.party_repo = party_repo or PartyRepository()
        self.repo = order_repo or OrderRepository()
        self.product_repo = product_repo or ProductRepository()
        self.inv_repo = inventory_repo or inventory_service.repo
        self.sales_repo = sales_repo or sales_service.repo
        self.audit_repo = audit_repo or AuditRepository()

    # --- Customers, Measurements & Khata Payments (SCR-17, SCR-18, E2E-12) ---
    def create_customer(
        self,
        ctx: SecurityContext,
        *,
        name: str,
        urdu_name: str = "",
        phone: str = "",
        alternate_phone: str = "",
        address: str = "",
        city: str = "",
        price_list_id: int | None = None,
        credit_limit_paisa: int | None = None,
        payment_terms_days: int = 0,
        opening_receivable_paisa: int = 0,
        block_overdue_credit: bool | None = None,
    ) -> int:
        self.auth_service.require_permission(ctx, "customers.manage")
        lim = (
            int(credit_limit_paisa)
            if credit_limit_paisa is not None
            else int(self.settings_service.get("cust.default_credit_limit_paisa") or 0)
        )
        blk = (
            bool(block_overdue_credit)
            if block_overdue_credit is not None
            else bool(self.settings_service.get("cust.block_overdue_credit_sales"))
        )
        with self.db.transaction(immediate=True) as conn:
            cid = self.party_repo.create_customer(
                conn,
                name=name,
                urdu_name=urdu_name,
                phone=phone,
                alternate_phone=alternate_phone,
                address=address,
                city=city,
                price_list_id=price_list_id,
                credit_limit_paisa=lim,
                payment_terms_days=payment_terms_days,
                opening_receivable_paisa=opening_receivable_paisa,
                block_overdue_credit=blk,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="customers",
                entity_id=cid,
                action="CUSTOMER_CREATED",
                after={"name": name, "credit_limit_paisa": lim},
            )
            return cid

    def update_customer(
        self,
        ctx: SecurityContext,
        customer_id: int,
        *,
        name: str,
        urdu_name: str = "",
        phone: str = "",
        alternate_phone: str = "",
        address: str = "",
        city: str = "",
        price_list_id: int | None = None,
        credit_limit_paisa: int = 0,
        payment_terms_days: int = 0,
        block_overdue_credit: bool = True,
        is_active: bool = True,
    ) -> None:
        self.auth_service.require_permission(ctx, "customers.manage")
        with self.db.transaction(immediate=True) as conn:
            self.party_repo.update_customer(
                conn,
                customer_id,
                name=name,
                urdu_name=urdu_name,
                phone=phone,
                alternate_phone=alternate_phone,
                address=address,
                city=city,
                price_list_id=price_list_id,
                credit_limit_paisa=credit_limit_paisa,
                payment_terms_days=payment_terms_days,
                block_overdue_credit=block_overdue_credit,
                is_active=is_active,
            )

    def get_customer(self, ctx: SecurityContext, customer_id: int) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.party_repo.get_customer(conn, customer_id)

    def list_customers(self, ctx: SecurityContext, *, query: str = "", active_only: bool = True) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.party_repo.list_customers(conn, query=query, active_only=active_only)

    def add_measurement_profile(
        self,
        ctx: SecurityContext,
        *,
        customer_id: int,
        template_type: str,
        measurements: dict[str, Any],
    ) -> tuple[int, int]:
        self.auth_service.require_permission(ctx, "customers.manage")
        with self.db.transaction(immediate=True) as conn:
            self.party_repo.get_customer(conn, customer_id)
            return self.party_repo.add_measurement_profile(
                conn,
                customer_id=customer_id,
                template_type=template_type,
                measurements=measurements,
                created_by=ctx.user_id,
            )

    def list_measurements(self, ctx: SecurityContext, customer_id: int) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.party_repo.list_measurements(conn, customer_id)

    def receive_customer_payment(
        self,
        ctx: SecurityContext,
        *,
        customer_id: int,
        amount_paisa: int,
        source: str,
        reference_no: str = "",
        pay_date: str | None = None,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "customers.receive_payment")
        src = source.strip().upper()
        if src not in ("CASH", "BANK", "WALLET"):
            raise PaymentError("Customer receipt source must be CASH, BANK, or WALLET.")
        if bool(self.settings_service.get("pay.require_ref_for_bank_wallet")) and src in ("BANK", "WALLET") and not reference_no.strip():
            raise PaymentError(f"Transaction reference number is required for {src} receipts.")

        with self.db.transaction(immediate=True) as conn:
            cust = self.party_repo.get_customer(conn, customer_id)
            if int(cust["is_walkin"]) == 1:
                raise PaymentError("Cannot record Khata receipt against Walk-In Customer.")
            pay_id, receipt_no = self.party_repo.record_customer_payment(
                conn,
                customer_id=customer_id,
                pay_date=pay_date or date.today().isoformat(),
                amount_paisa=amount_paisa,
                source=src,
                reference_no=reference_no,
                created_by=ctx.user_id,
            )
            if src == "CASH" and self.workstation is not None:
                shift = self.sales_repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
                if shift is None:
                    raise PaymentError("Open a cash shift before accepting CASH Khata payments.")
                self.sales_repo.append_cash_movement(
                    conn,
                    session_id=int(shift["id"]),
                    direction="IN",
                    source_type="CUSTOMER_RECEIPT",
                    source_id=pay_id,
                    amount_paisa=amount_paisa,
                    reason=f"Khata receipt {receipt_no}",
                )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="customer_payments",
                entity_id=pay_id,
                action="CUSTOMER_PAYMENT_POSTED",
                after={"receipt_no": receipt_no, "amount_paisa": amount_paisa, "source": src},
            )
            return pay_id, receipt_no

    # --- Quotations (SCR-19, E2E-07) ---
    def create_quotation(
        self,
        ctx: SecurityContext,
        *,
        customer_id: int | None,
        lines: list[QuoteLineInput],
        valid_until: str | None = None,
        terms_note: str = "",
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "pos.create_quote")
        if not lines:
            raise ValidationError("Quotation requires at least one line item.")
        val_days = int(self.settings_service.get("quote.validity_days") or 15)
        prefix = str(self.settings_service.get("quote.prefix") or "QT-")
        v_date = valid_until or (date.today() + timedelta(days=val_days)).isoformat()

        with self.db.transaction(immediate=True) as conn:
            prepared: list[dict[str, Any]] = []
            for ln in lines:
                v = self.product_repo.ensure_require_variant(conn, ln.variant_id)
                qty_m = to_milli(ln.qty)
                if qty_m <= 0:
                    raise ValidationError("Quotation quantity must be positive.")
                prepared.append(
                    {
                        "variant_id": ln.variant_id,
                        "qty_milli": qty_m,
                        "unit_id": ln.unit_id or int(v["base_unit_id"]),
                        "proposed_rate_paisa": int(ln.proposed_rate_paisa),
                        "discount_paisa": int(ln.discount_paisa),
                    }
                )
            qid, quote_no = self.repo.create_quotation(
                conn,
                customer_id=customer_id or 1,
                valid_until=v_date,
                terms_note=terms_note,
                lines=prepared,
                created_by=ctx.user_id,
                prefix=prefix,
            )
            return qid, quote_no

    def convert_quotation_to_sale(
        self,
        ctx: SecurityContext,
        *,
        quotation_id: int,
        tenders: list[TenderInput],
        idempotency_key: str | None = None,
    ) -> CheckoutResult:
        self.auth_service.require_permission(ctx, "pos.create_sale")
        with self.db.read_only() as conn:
            q = self.repo.get_quotation(conn, quotation_id)
        if q is None:
            raise ValidationError("Quotation not found.")
        if q["status"] != "DRAFT":
            raise ValidationError(f"Cannot convert quotation in status '{q['status']}'.")
        if str(q["valid_until"]) < date.today().isoformat():
            with self.db.transaction(immediate=True) as conn:
                conn.execute("UPDATE quotations SET status = 'EXPIRED' WHERE id = ?;", (quotation_id,))
            raise ValidationError(f"Quotation {q['quote_no']} expired on {q['valid_until']}.")

        cart = CartState(customer_id=int(q["customer_id"] or 1))
        for ql in q["lines"]:
            cart.lines.append(
                CartLine(
                    variant_id=int(ql["variant_id"]),
                    sku=str(ql["sku"]),
                    product_name=str(ql["name_en"]),
                    unit_id=int(ql["unit_id"]),
                    unit_code=str(ql["unit_code"]),
                    is_continuous=bool(ql["is_continuous"]),
                    qty_milli=int(ql["qty_milli"]),
                    unit_rate_paisa=int(ql["proposed_rate_paisa"]),
                    catalog_unit_rate_paisa=int(ql["proposed_rate_paisa"]),
                    min_price_paisa=int(ql["min_price_paisa"] or 0),
                    line_disc_mode="FIXED",
                    line_disc_value=int(ql["discount_paisa"]),
                    tax_rate_bps=int(ql["rate_bps"] or 0),
                    tax_mode=str(ql["tax_mode"] or "EXCLUSIVE"),
                )
            )
        res = self.sales_service.checkout(ctx, cart, tenders, idempotency_key=idempotency_key)
        with self.db.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE quotations SET status = 'CONVERTED', converted_sale_id = ? WHERE id = ?;",
                (res.sale_id, quotation_id),
            )
        return res

    def list_quotations(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "pos.create_quote")
        with self.db.read_only() as conn:
            return self.repo.list_quotations(conn)

    # --- Advance Sales Orders (SCR-20, E2E-08) ---
    def create_sales_order(
        self,
        ctx: SecurityContext,
        *,
        customer_id: int,
        lines: list[SalesOrderLineInput],
        promised_date: str | None = None,
        reserve_stock: bool | None = None,
        deposit_paisa: int = 0,
        deposit_is_cash: bool = True,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "pos.create_order")
        if not lines:
            raise ValidationError("Advance order requires at least one item.")
        res_flag = (
            bool(reserve_stock)
            if reserve_stock is not None
            else bool(self.settings_service.get("orders.reserve_stock_default"))
        )
        with self.db.transaction(immediate=True) as conn:
            self.party_repo.get_customer(conn, customer_id)
            sellable_loc_id = int(self.inv_repo.get_location_by_code(conn, "SELLABLE")["id"])
            prepared: list[dict[str, Any]] = []
            for ln in lines:
                v = self.product_repo.ensure_require_variant(conn, ln.variant_id)
                qty_m = to_milli(ln.qty)
                if qty_m <= 0:
                    raise ValidationError("Order quantity must be positive.")
                if res_flag and int(v["track_stock"]) == 1:
                    self.inv_repo.adjust_reserved(
                        conn,
                        variant_id=ln.variant_id,
                        location_id=sellable_loc_id,
                        delta_reserved_milli=qty_m,
                        allow_negative_available=False,
                    )
                prepared.append(
                    {
                        "variant_id": ln.variant_id,
                        "qty_milli": qty_m,
                        "agreed_rate_paisa": int(ln.agreed_rate_paisa),
                    }
                )
            oid, order_no = self.repo.create_sales_order(
                conn,
                customer_id=customer_id,
                promised_date=promised_date,
                reserve_stock=res_flag,
                deposit_paisa=deposit_paisa,
                lines=prepared,
                created_by=ctx.user_id,
            )
            if deposit_paisa > 0 and deposit_is_cash and self.workstation is not None:
                shift = self.sales_repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
                if shift is not None:
                    self.sales_repo.append_cash_movement(
                        conn,
                        session_id=int(shift["id"]),
                        direction="IN",
                        source_type="ADVANCE_DEPOSIT",
                        source_id=oid,
                        amount_paisa=deposit_paisa,
                        reason=f"Order deposit {order_no}",
                    )
            return oid, order_no

    def cancel_sales_order(self, ctx: SecurityContext, order_id: int, *, reason: str = "") -> None:
        self.auth_service.require_permission(ctx, "pos.cancel_order")
        with self.db.transaction(immediate=True) as conn:
            so = self.repo.get_sales_order(conn, order_id)
            if so is None:
                raise ValidationError("Advance order not found.")
            if so["status"] != "BOOKED":
                raise ValidationError(f"Cannot cancel order in status '{so['status']}'.")
            if int(so["reserve_stock"]) == 1:
                sellable_loc_id = int(self.inv_repo.get_location_by_code(conn, "SELLABLE")["id"])
                for ln in so["lines"]:
                    if int(ln["track_stock"]) == 1:
                        self.inv_repo.adjust_reserved(
                            conn,
                            variant_id=int(ln["variant_id"]),
                            location_id=sellable_loc_id,
                            delta_reserved_milli=-int(ln["qty_milli"]),
                        )
            conn.execute("UPDATE sales_orders SET status = 'CANCELLED' WHERE id = ?;", (order_id,))
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="sales_orders",
                entity_id=order_id,
                action="SALES_ORDER_CANCELLED",
                reason=reason,
            )

    def complete_sales_order(
        self,
        ctx: SecurityContext,
        *,
        order_id: int,
        tenders: list[TenderInput],
        idempotency_key: str | None = None,
    ) -> CheckoutResult:
        self.auth_service.require_permission(ctx, "pos.create_sale")
        with self.db.transaction(immediate=True) as conn:
            so = self.repo.get_sales_order(conn, order_id)
            if so is None:
                raise ValidationError("Advance order not found.")
            if so["status"] != "BOOKED":
                raise ValidationError(f"Order {so['order_no']} is not in BOOKED status.")
            # Release soft reservation right before billing converts to real stock deduction
            if int(so["reserve_stock"]) == 1:
                sellable_loc_id = int(self.inv_repo.get_location_by_code(conn, "SELLABLE")["id"])
                for ln in so["lines"]:
                    if int(ln["track_stock"]) == 1:
                        self.inv_repo.adjust_reserved(
                            conn,
                            variant_id=int(ln["variant_id"]),
                            location_id=sellable_loc_id,
                            delta_reserved_milli=-int(ln["qty_milli"]),
                        )

        cart = CartState(customer_id=int(so["customer_id"]))
        for ln in so["lines"]:
            cart.lines.append(
                CartLine(
                    variant_id=int(ln["variant_id"]),
                    sku=str(ln["sku"]),
                    product_name=str(ln["name_en"]),
                    unit_id=int(ln["base_unit_id"]),
                    unit_code=str(ln["unit_code"]),
                    is_continuous=bool(ln["is_continuous"]),
                    qty_milli=int(ln["qty_milli"]),
                    unit_rate_paisa=int(ln["agreed_rate_paisa"]),
                    catalog_unit_rate_paisa=int(ln["agreed_rate_paisa"]),
                    min_price_paisa=0,
                )
            )
        res = self.sales_service.checkout(ctx, cart, tenders, idempotency_key=idempotency_key)
        with self.db.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE sales_orders SET status = 'COMPLETED', converted_sale_id = ? WHERE id = ?;",
                (res.sale_id, order_id),
            )
        return res

    def list_sales_orders(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "pos.create_order")
        with self.db.read_only() as conn:
            return self.repo.list_sales_orders(conn)

    # --- Stitching / Tailoring Work Orders (SCR-21, E2E-09, E2E-10) ---
    def create_stitching_order(
        self,
        ctx: SecurityContext,
        *,
        customer_id: int,
        lines: list[StitchingLineInput],
        measurement_profile_id: int | None = None,
        tailor_user_id: int | None = None,
        due_date: str | None = None,
        labour_charge_paisa: int = 0,
        advance_paid_paisa: int = 0,
        status: str = "CONFIRMED",
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "orders.manage_stitching")
        if bool(self.settings_service.get("stch.require_measurement_profile")) and measurement_profile_id is None:
            raise ValidationError("A customer measurement profile is required for new stitching orders.")

        with self.db.transaction(immediate=True) as conn:
            self.party_repo.get_customer(conn, customer_id)
            sellable_loc_id = int(self.inv_repo.get_location_by_code(conn, "SELLABLE")["id"])
            prepared: list[dict[str, Any]] = []
            for ln in lines:
                qty_m = to_milli(ln.qty) if ln.line_kind == "FABRIC_ISSUED" else 0
                prepared.append(
                    {
                        "line_kind": ln.line_kind,
                        "variant_id": ln.variant_id,
                        "qty_milli": qty_m,
                        "rate_paisa": int(ln.rate_paisa),
                    }
                )
            sid, job_no = self.repo.create_stitching_order(
                conn,
                customer_id=customer_id,
                measurement_profile_id=measurement_profile_id,
                tailor_user_id=tailor_user_id,
                due_date=due_date,
                status=status,
                labour_charge_paisa=labour_charge_paisa,
                advance_paid_paisa=advance_paid_paisa,
                lines=prepared,
            )

            # Issue fabric stock/rolls immediately when FABRIC_ISSUED lines are provided
            for ln in lines:
                if ln.line_kind == "FABRIC_ISSUED" and ln.variant_id is not None:
                    qty_m = to_milli(ln.qty)
                    if qty_m <= 0:
                        continue
                    v = self.product_repo.ensure_require_variant(conn, ln.variant_id)
                    if ln.roll_id is not None:
                        self.inventory_service.cut_roll_in_tx(
                            conn,
                            actor_id=ctx.user_id,
                            roll_id=ln.roll_id,
                            cut_length_milli=qty_m,
                            source_type="STITCHING_ISSUE",
                            source_id=sid,
                            reason=f"Tailoring {job_no}",
                        )
                    elif int(v["track_stock"]) == 1:
                        self.inv_repo.append_movement_and_update_balance(
                            conn,
                            variant_id=ln.variant_id,
                            location_id=sellable_loc_id,
                            qty_out_milli=qty_m,
                            source_type="STITCHING_ISSUE",
                            source_id=sid,
                            unit_cost_snapshot_paisa=int(v["wac_cost_paisa"]),
                            created_by=ctx.user_id,
                            allow_negative=bool(self.settings_service.get("pos.allow_negative_stock")),
                        )
            return sid, job_no

    def update_stitching_status(self, ctx: SecurityContext, order_id: int, new_status: str) -> None:
        self.auth_service.require_permission(ctx, "orders.manage_stitching")
        st = new_status.strip().upper()
        if st not in ("INQUIRY", "CONFIRMED", "IN_PROGRESS", "READY", "DELIVERED", "CANCELLED"):
            raise ValidationError(f"Invalid stitching status '{new_status}'.")
        with self.db.transaction(immediate=True) as conn:
            so = self.repo.get_stitching_order(conn, order_id)
            if so is None:
                raise ValidationError("Stitching job not found.")
            conn.execute("UPDATE stitching_orders SET status = ? WHERE id = ?;", (st, order_id))
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="stitching_orders",
                entity_id=order_id,
                action="STITCHING_STATUS_CHANGED",
                before={"status": so["status"]},
                after={"status": st},
            )

    def list_stitching_orders(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "orders.manage_stitching")
        with self.db.read_only() as conn:
            return self.repo.list_stitching_orders(conn)

    # --- Deliveries & COD Dispatch (SCR-22, E2E-11) ---
    def create_delivery(
        self,
        ctx: SecurityContext,
        *,
        sale_id: int,
        recipient_name: str,
        recipient_phone: str,
        address: str,
        courier: str | None = None,
        tracking_ref: str = "",
        cod_amount_paisa: int = 0,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "orders.manage_delivery")
        eff_courier = (
            courier.strip()
            if courier is not None and courier.strip()
            else str(self.settings_service.get("deliv.default_courier") or "")
        )
        with self.db.transaction(immediate=True) as conn:
            sale = self.sales_repo.get_sale(conn, sale_id)
            if sale is None:
                raise ValidationError("Sale invoice not found for dispatch.")
            return self.repo.create_delivery(
                conn,
                sale_id=sale_id,
                recipient_name=recipient_name,
                recipient_phone=recipient_phone,
                address=address,
                courier=eff_courier,
                tracking_ref=tracking_ref,
                cod_amount_paisa=cod_amount_paisa,
                actor_id=ctx.user_id,
            )

    def update_delivery_status(
        self, ctx: SecurityContext, delivery_id: int, *, status: str, note: str = ""
    ) -> None:
        self.auth_service.require_permission(ctx, "orders.manage_delivery")
        st = status.strip().upper()
        if st not in ("PENDING", "DISPATCHED", "DELIVERED", "FAILED", "RETURNED"):
            raise ValidationError(f"Invalid delivery status '{status}'.")
        with self.db.transaction(immediate=True) as conn:
            d = self.repo.get_delivery(conn, delivery_id)
            if d is None:
                raise ValidationError("Delivery record not found.")
            conn.execute("UPDATE deliveries SET status = ? WHERE id = ?;", (st, delivery_id))
            self.repo.append_delivery_event(
                conn, delivery_id=delivery_id, event_type=st, note=note, actor_id=ctx.user_id
            )

    def reconcile_cod_delivery(self, ctx: SecurityContext, delivery_id: int) -> None:
        self.auth_service.require_permission(ctx, "orders.manage_delivery")
        with self.db.transaction(immediate=True) as conn:
            d = self.repo.get_delivery(conn, delivery_id)
            if d is None:
                raise ValidationError("Delivery record not found.")
            if d["status"] != "DELIVERED":
                raise ValidationError("Only DELIVERED COD parcels can be reconciled.")
            if int(d["cod_reconciled"]) == 1:
                raise ValidationError("COD amount is already reconciled.")
            cod_amt = int(d["cod_amount_paisa"])
            if cod_amt > 0 and self.workstation is not None:
                shift = self.sales_repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
                if shift is None:
                    raise PaymentError("Open a cash shift before reconciling COD cash.")
                self.sales_repo.append_cash_movement(
                    conn,
                    session_id=int(shift["id"]),
                    direction="IN",
                    source_type="COD_RECONCILIATION",
                    source_id=delivery_id,
                    amount_paisa=cod_amt,
                    reason=f"COD collected for {d['delivery_no']}",
                )
            conn.execute("UPDATE deliveries SET cod_reconciled = 1 WHERE id = ?;", (delivery_id,))
            self.repo.append_delivery_event(
                conn, delivery_id=delivery_id, event_type="COD_RECONCILED", note="COD settled to drawer", actor_id=ctx.user_id
            )

    def list_deliveries(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "orders.manage_delivery")
        with self.db.read_only() as conn:
            return self.repo.list_deliveries(conn)
