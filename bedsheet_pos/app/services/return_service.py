"""Sales Returns, Exchanges, Cut-Fabric Remnant Disposition & Store Credit Issuance Service (AT-10, E2E-03)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.config.errors import PaymentError, ValidationError
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.domain.quantity import to_milli
from app.repositories.audit_repo import AuditRepository
from app.repositories.inventory_repo import InventoryRepository
from app.repositories.order_repo import OrderRepository
from app.repositories.party_repo import PartyRepository
from app.repositories.sales_repo import SalesRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.inventory_service import InventoryService
from app.services.settings_service import SettingsService


@dataclass(frozen=True)
class SaleReturnLineInput:
    sale_line_id: int
    qty: str | int | Decimal
    disposition: str = "RESTOCK"  # RESTOCK | DAMAGED
    measured_length: str | int | Decimal | None = None


@dataclass(frozen=True)
class SaleReturnResult:
    return_id: int
    return_no: str
    refund_total_paisa: int
    settlement_mode: str
    store_credit_id: int | None = None


class ReturnService:
    """Service layer enforcing cumulative return caps, return windows, cut-fabric rules, and restock/quarantine."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        inventory_service: InventoryService,
        workstation: WorkstationIdentity | None = None,
        *,
        order_repo: OrderRepository | None = None,
        sales_repo: SalesRepository | None = None,
        party_repo: PartyRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.inventory_service = inventory_service
        self.workstation = workstation
        self.repo = order_repo or OrderRepository()
        self.sales_repo = sales_repo or SalesRepository()
        self.party_repo = party_repo or PartyRepository()
        self.inv_repo = inventory_repo or inventory_service.repo
        self.audit_repo = audit_repo or AuditRepository()

    def create_sale_return(
        self,
        ctx: SecurityContext,
        *,
        sale_id: int,
        lines: list[SaleReturnLineInput],
        settlement_mode: str,
        approver_pin_creds: tuple[str, str] | None = None,
        reason: str = "",
        store_credit_expiry_days: int = 365,
    ) -> SaleReturnResult:
        self.auth_service.require_permission(ctx, "pos.create_return")
        if not lines:
            raise ValidationError("Select at least one sale line to return.")
        mode = settlement_mode.strip().upper()
        if mode not in ("CASH_REFUND", "ORIGINAL_MODE", "STORE_CREDIT", "EXCHANGE"):
            raise ValidationError("Invalid return settlement mode.")

        max_window_days = int(self.settings_service.get("ret.max_return_window_days") or 7)
        allow_cut_fabric = bool(self.settings_service.get("ret.allow_cut_fabric_return"))
        approve_above_paisa = int(self.settings_service.get("ret.manager_approve_above_paisa") or 0)
        quarantine_loc_id = int(self.settings_service.get("inv.quarantine_location") or 2)

        with self.db.transaction(immediate=True) as conn:
            sale = self.sales_repo.get_sale(conn, sale_id)
            if sale is None:
                raise ValidationError("Original sale invoice not found.")
            if sale["status"] != "POSTED":
                raise ValidationError(f"Cannot process return against invoice in status '{sale['status']}'.")

            sale_lines_map = {int(sl["id"]): sl for sl in self.sales_repo.get_sale_lines(conn, sale_id)}
            sellable_loc_id = int(self.inv_repo.get_location_by_code(conn, "SELLABLE")["id"])

            # Check return window age
            posted_dt = datetime.fromisoformat(str(sale["posted_at"]).replace("Z", "+00:00"))
            age_days = (datetime.now(timezone.utc) - posted_dt).days
            requires_manager = age_days > max_window_days

            refund_total_paisa = 0
            prepared_lines: list[dict[str, Any]] = []

            for req in lines:
                sl = sale_lines_map.get(req.sale_line_id)
                if sl is None:
                    raise ValidationError(f"Sale line #{req.sale_line_id} does not belong to invoice {sale['invoice_no']}.")

                disp = req.disposition.strip().upper()
                if disp not in ("RESTOCK", "DAMAGED"):
                    raise ValidationError("Line disposition must be RESTOCK or DAMAGED.")

                qty_m = to_milli(req.qty)
                if qty_m <= 0:
                    raise ValidationError("Return quantity must be greater than zero.")

                # Cumulative over-return protection across all prior returns on this sale line (AT-10)
                orig_qty_m = int(sl["qty_milli"])
                prior_m = self.repo.get_already_returned_qty_milli(conn, req.sale_line_id)
                if prior_m + qty_m > orig_qty_m:
                    raise ValidationError(
                        f"Over-return rejected for '{sl['name_en']}': requested {qty_m/1000:.3f} + prior {prior_m/1000:.3f} > sold {orig_qty_m/1000:.3f}."
                    )

                itype = str(sl["item_type"])
                meas_m = to_milli(req.measured_length) if req.measured_length is not None else None
                if itype == "ROLL_FABRIC":
                    if not allow_cut_fabric:
                        requires_manager = True
                    if meas_m is not None and meas_m > qty_m:
                        raise ValidationError("Measured restock fabric length cannot exceed returned quantity.")

                # Proportional exact refund from frozen line_total_paisa
                line_refund = int(
                    (
                        (Decimal(int(sl["line_total_paisa"])) * Decimal(qty_m)) / Decimal(orig_qty_m)
                    ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                )
                refund_total_paisa += line_refund
                prepared_lines.append(
                    {
                        "sl": sl,
                        "qty_milli": qty_m,
                        "disposition": disp,
                        "measured_length_milli": meas_m,
                        "line_refund_paisa": line_refund,
                    }
                )

            if approve_above_paisa > 0 and refund_total_paisa > approve_above_paisa:
                requires_manager = True

            approver_id: int | None = None
            if requires_manager:
                if ctx.has_permission("pos.approve_return"):
                    approver_id = ctx.user_id
                elif approver_pin_creds is not None:
                    sup = self.auth_service.verify_manager_pin(
                        approver_pin_creds[0], approver_pin_creds[1], required_permission="pos.approve_return"
                    )
                    approver_id = sup.user_id
                else:
                    raise ValidationError(
                        "Manager PIN approval (pos.approve_return) is required for out-of-window, cut-fabric, or high-value return."
                    )

            customer_id = int(sale["customer_id"] or 1)
            if mode == "STORE_CREDIT":
                cust = self.sales_repo.get_customer(conn, customer_id)
                if int(cust["is_walkin"]) == 1:
                    raise PaymentError("Select or attach a named customer account to issue Store Credit.")

            ret_id, ret_no = self.repo.insert_sale_return(
                conn,
                sale_id=sale_id,
                return_date=date.today().isoformat(),
                settlement_mode=mode,
                manager_approved_by=approver_id,
                created_by=ctx.user_id,
            )

            for item in prepared_lines:
                sl = item["sl"]
                qty_m = int(item["qty_milli"])
                disp = item["disposition"]
                meas_m = item["measured_length_milli"]
                target_loc_id = sellable_loc_id if disp == "RESTOCK" else quarantine_loc_id
                target_loc_code = "SELLABLE" if disp == "RESTOCK" else "QUARANTINE"
                restock_roll_id: int | None = None

                if int(sl["track_stock"]) == 1:
                    itype = str(sl["item_type"])
                    if itype == "ROLL_FABRIC":
                        eff_len = meas_m if meas_m is not None else qty_m
                        restock_roll_id, _ = self.inventory_service.register_roll_in_tx(
                            conn,
                            actor_id=ctx.user_id,
                            variant_id=int(sl["variant_id"]),
                            original_length_milli=eff_len,
                            unit_code=str(sl["unit_code"]),
                            unit_cost_paisa=int(sl["cost_snapshot_paisa"]),
                            mill_lot=f"RET-{ret_no}",
                            location_code=target_loc_code,
                            source_type="SALE_RETURN",
                        )
                        thresh = self.inventory_service._remnant_threshold_in_roll_unit(
                            conn, str(sl["unit_code"]), int(sl["product_id"])
                        )
                        if eff_len < thresh:
                            conn.execute("UPDATE fabric_rolls SET status = 'REMNANT' WHERE id = ?;", (restock_roll_id,))
                    elif itype == "VIRTUAL_BUNDLE":
                        comps = self.inv_repo.get_bundle_components(conn, int(sl["variant_id"]))
                        whole_bundles = Decimal(qty_m) / Decimal("1000")
                        for c in comps:
                            comp_in = int(
                                (Decimal(int(c["qty_milli"])) * whole_bundles).quantize(
                                    Decimal("1"), rounding=ROUND_HALF_UP
                                )
                            )
                            self.inv_repo.append_movement_and_update_balance(
                                conn,
                                variant_id=int(c["component_variant_id"]),
                                location_id=target_loc_id,
                                qty_in_milli=comp_in,
                                source_type="SALE_RETURN",
                                source_id=ret_id,
                                unit_cost_snapshot_paisa=int(c["component_wac_paisa"]),
                                created_by=ctx.user_id,
                            )
                    else:
                        base_in = self.inventory_service.convert_to_product_base_in_tx(
                            conn,
                            qty_milli=qty_m,
                            from_unit_id=int(sl["unit_id"]),
                            to_base_unit_id=int(sl["base_unit_id"]),
                            product_id=int(sl["product_id"]),
                        )
                        self.inv_repo.append_movement_and_update_balance(
                            conn,
                            variant_id=int(sl["variant_id"]),
                            location_id=target_loc_id,
                            qty_in_milli=base_in,
                            source_type="SALE_RETURN",
                            source_id=ret_id,
                            unit_cost_snapshot_paisa=int(sl["cost_snapshot_paisa"]),
                            created_by=ctx.user_id,
                        )

                self.repo.insert_return_line(
                    conn,
                    return_id=ret_id,
                    sale_line_id=int(sl["id"]),
                    qty_milli=qty_m,
                    disposition=disp,
                    measured_length_milli=meas_m,
                    restock_roll_id=restock_roll_id,
                )

            store_credit_id: int | None = None
            if mode == "STORE_CREDIT" and refund_total_paisa > 0:
                exp_at = (datetime.now(timezone.utc) + timedelta(days=store_credit_expiry_days)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                store_credit_id = self.repo.create_store_credit(
                    conn,
                    return_id=ret_id,
                    customer_id=customer_id,
                    amount_paisa=refund_total_paisa,
                    expires_at=exp_at,
                )
            elif mode == "CASH_REFUND" and refund_total_paisa > 0 and self.workstation is not None:
                shift = self.sales_repo.get_open_shift_for_workstation(conn, self.workstation.workstation_id)
                if shift is None:
                    raise PaymentError("Open a cash shift before issuing a cash drawer refund.")
                self.sales_repo.append_cash_movement(
                    conn,
                    session_id=int(shift["id"]),
                    direction="OUT",
                    source_type="SALE_RETURN",
                    source_id=ret_id,
                    amount_paisa=refund_total_paisa,
                    reason=f"Return refund {ret_no}",
                )
            elif mode == "ORIGINAL_MODE" and refund_total_paisa > 0 and int(sale["balance_paisa"]) > 0:
                # Reduce unpaid Khata credit balance via customer_payment credit adjustment
                reduce_amt = min(refund_total_paisa, int(sale["balance_paisa"]))
                self.party_repo.record_customer_payment(
                    conn,
                    customer_id=customer_id,
                    pay_date=date.today().isoformat(),
                    amount_paisa=reduce_amt,
                    source="CASH" if self.workstation is None else "BANK",
                    reference_no=f"CREDIT-ADJ-{ret_no}",
                    created_by=ctx.user_id,
                )

            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                approver_id=approver_id,
                entity="sale_returns",
                entity_id=ret_id,
                action="SALE_RETURN_POSTED",
                after={
                    "return_no": ret_no,
                    "sale_id": sale_id,
                    "settlement_mode": mode,
                    "refund_total_paisa": refund_total_paisa,
                },
                reason=reason.strip(),
            )
            return SaleReturnResult(
                return_id=ret_id,
                return_no=ret_no,
                refund_total_paisa=refund_total_paisa,
                settlement_mode=mode,
                store_credit_id=store_credit_id,
            )

    def list_sale_returns(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "pos.create_return")
        with self.db.read_only() as conn:
            return self.repo.list_sale_returns(conn)
