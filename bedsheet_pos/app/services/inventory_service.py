"""Inventory, Unit Conversions, Thaan Fabric Rolls & Bundles Service (AT-01, AT-03, UT-02, E2E-05, E2E-06)."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.config.errors import StockUnavailableError, ValidationError
from app.database.connection import DatabaseManager
from app.domain.quantity import convert_qty_milli, factor_to_micro, to_milli, validate_unit_qty_milli
from app.repositories.audit_repo import AuditRepository
from app.repositories.inventory_repo import InventoryRepository
from app.repositories.product_repo import ProductRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.settings_service import SettingsService


@dataclass(frozen=True)
class LedgerReconciliationMismatch:
    variant_id: int
    sku: str
    location_code: str
    balance_milli: int
    ledger_milli: int


class InventoryService:
    """Service layer coordinating stock movements, roll cutting lifecycle, bundle BOMs, and reconciliation."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        *,
        inventory_repo: InventoryRepository | None = None,
        product_repo: ProductRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.repo = inventory_repo or InventoryRepository()
        self.product_repo = product_repo or ProductRepository()
        self.audit_repo = audit_repo or AuditRepository()

    # --- Unit Conversions (UT-02) ---
    def register_unit_conversion(
        self,
        ctx: SecurityContext,
        *,
        from_unit_code: str,
        to_unit_code: str,
        factor: str | int | Decimal,
        product_id: int | None = None,
    ) -> int:
        self.auth_service.require_permission(ctx, "inventory.adjust")
        micro = factor_to_micro(factor)
        with self.db.transaction(immediate=True) as conn:
            u_from = self.product_repo.get_unit_by_code(conn, from_unit_code)
            u_to = self.product_repo.get_unit_by_code(conn, to_unit_code)
            if u_from is None or u_to is None:
                raise ValidationError("Invalid source or target unit code.")
            cid = self.repo.upsert_unit_conversion(
                conn,
                from_unit_id=int(u_from["id"]),
                to_unit_id=int(u_to["id"]),
                factor_micro=micro,
                product_id=product_id,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="unit_conversions",
                entity_id=cid,
                action="UNIT_CONVERSION_SAVED",
                after={"from": u_from["code"], "to": u_to["code"], "factor_micro": micro, "product_id": product_id},
            )
            return cid

    def convert_to_product_base_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        qty_milli: int,
        from_unit_id: int,
        to_base_unit_id: int,
        product_id: int,
    ) -> int:
        if from_unit_id == to_base_unit_id:
            return int(qty_milli)
        u_from = self.product_repo.get_unit_by_id(conn, from_unit_id)
        u_to = self.product_repo.get_unit_by_id(conn, to_base_unit_id)
        if u_from is None or u_to is None:
            raise ValidationError("Invalid unit reference during conversion.")
        factor_micro = self.repo.get_conversion_factor_micro(
            conn, from_unit_id=from_unit_id, to_unit_id=to_base_unit_id, product_id=product_id
        )
        return convert_qty_milli(
            qty_milli,
            from_unit_code=str(u_from["code"]),
            to_unit_code=str(u_to["code"]),
            factor_micro=factor_micro,
        )

    def convert_qty(
        self,
        ctx: SecurityContext,
        *,
        qty: str | int | Decimal,
        from_unit_code: str,
        to_unit_code: str,
        product_id: int | None = None,
    ) -> Decimal:
        self.auth_service.require_permission(ctx, "inventory.view")
        q_milli = to_milli(qty)
        with self.db.read_only() as conn:
            u_from = self.product_repo.get_unit_by_code(conn, from_unit_code)
            u_to = self.product_repo.get_unit_by_code(conn, to_unit_code)
            if u_from is None or u_to is None:
                raise ValidationError("Unknown unit code.")
            factor_micro = self.repo.get_conversion_factor_micro(
                conn,
                from_unit_id=int(u_from["id"]),
                to_unit_id=int(u_to["id"]),
                product_id=product_id,
            )
            res_milli = convert_qty_milli(
                q_milli,
                from_unit_code=str(u_from["code"]),
                to_unit_code=str(u_to["code"]),
                factor_micro=factor_micro,
            )
            return Decimal(res_milli) / Decimal("1000")

    def list_unit_conversions(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "inventory.view")
        with self.db.read_only() as conn:
            return self.repo.list_unit_conversions(conn)

    # --- Stock Adjustments & Location Transfers ---
    def adjust_stock(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        delta_qty: str | int | Decimal,
        location_code: str = "SELLABLE",
        reason: str = "",
        source_type: str = "ADJUSTMENT",
        unit_cost_paisa: int | None = None,
    ) -> int:
        self.auth_service.require_permission(ctx, "inventory.adjust")
        delta_milli = to_milli(delta_qty)
        if delta_milli == 0:
            raise ValidationError("Adjustment quantity cannot be zero.")
        if not reason.strip():
            raise ValidationError("An explanation reason is required for manual stock adjustments.")

        allow_neg = bool(self.settings_service.get("pos.allow_negative_stock"))
        with self.db.transaction(immediate=True) as conn:
            v = self.product_repo.ensure_require_variant(conn, variant_id)
            if not int(v["track_stock"]):
                raise ValidationError("Service items do not track physical inventory.")
            loc = self.repo.get_location_by_code(conn, location_code)
            loc_id = int(loc["id"])
            old_bal = self.repo.get_balance(conn, variant_id=variant_id, location_id=loc_id)
            old_qty_milli = max(0, int(old_bal["on_hand_milli"]))
            old_wac = int(v["wac_cost_paisa"])
            q_in = delta_milli if delta_milli > 0 else 0
            q_out = abs(delta_milli) if delta_milli < 0 else 0
            eff_cost = int(unit_cost_paisa) if unit_cost_paisa is not None else old_wac
            move_id = self.repo.append_movement_and_update_balance(
                conn,
                variant_id=variant_id,
                location_id=loc_id,
                qty_in_milli=q_in,
                qty_out_milli=q_out,
                source_type=source_type,
                unit_cost_snapshot_paisa=eff_cost,
                created_by=ctx.user_id,
                allow_negative=allow_neg,
            )
            if delta_milli > 0 and unit_cost_paisa is not None and int(unit_cost_paisa) > 0:
                if old_qty_milli <= 0 or old_wac <= 0:
                    new_wac = int(unit_cost_paisa)
                else:
                    new_wac = int(
                        (
                            (Decimal(old_qty_milli) * Decimal(old_wac) + Decimal(delta_milli) * Decimal(int(unit_cost_paisa)))
                            / Decimal(old_qty_milli + delta_milli)
                        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    )
                conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (new_wac, variant_id))
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="stock_movements",
                entity_id=move_id,
                action="STOCK_ADJUSTED",
                after={"variant_id": variant_id, "sku": v["sku"], "delta_milli": delta_milli, "location": loc["code"]},
                reason=reason.strip(),
            )
            return move_id

    def transfer_location(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        qty: str | int | Decimal,
        from_location_code: str,
        to_location_code: str,
        reason: str = "",
    ) -> None:
        self.auth_service.require_permission(ctx, "inventory.adjust")
        qty_milli = to_milli(qty)
        if qty_milli <= 0:
            raise ValidationError("Transfer quantity must be greater than zero.")
        if from_location_code.strip().upper() == to_location_code.strip().upper():
            raise ValidationError("Source and destination locations must be different.")

        with self.db.transaction(immediate=True) as conn:
            v = self.product_repo.ensure_require_variant(conn, variant_id)
            src = self.repo.get_location_by_code(conn, from_location_code)
            dst = self.repo.get_location_by_code(conn, to_location_code)
            self.repo.append_movement_and_update_balance(
                conn,
                variant_id=variant_id,
                location_id=int(src["id"]),
                qty_out_milli=qty_milli,
                source_type="TRANSFER_OUT",
                unit_cost_snapshot_paisa=int(v["wac_cost_paisa"]),
                created_by=ctx.user_id,
                allow_negative=False,
            )
            self.repo.append_movement_and_update_balance(
                conn,
                variant_id=variant_id,
                location_id=int(dst["id"]),
                qty_in_milli=qty_milli,
                source_type="TRANSFER_IN",
                unit_cost_snapshot_paisa=int(v["wac_cost_paisa"]),
                created_by=ctx.user_id,
                allow_negative=False,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="stock_balances",
                entity_id=variant_id,
                action="STOCK_TRANSFERRED",
                after={"from": src["code"], "to": dst["code"], "qty_milli": qty_milli},
                reason=reason.strip(),
            )

    # --- Fabric Rolls / Thaan Lifecycle (AT-03, E2E-05) ---
    def _remnant_threshold_in_roll_unit(self, conn: sqlite3.Connection, roll_unit_code: str, product_id: int) -> int:
        thresh_mtr_milli = to_milli(str(self.settings_service.get("roll.remnant_threshold_mtr") or "1.500"))
        code = roll_unit_code.strip().upper()
        if code == "MTR":
            return thresh_mtr_milli
        u_mtr = self.product_repo.get_unit_by_code(conn, "MTR")
        u_roll = self.product_repo.get_unit_by_code(conn, code)
        if u_mtr and u_roll:
            factor = self.repo.get_conversion_factor_micro(
                conn, from_unit_id=int(u_mtr["id"]), to_unit_id=int(u_roll["id"]), product_id=product_id
            )
            if factor:
                return convert_qty_milli(thresh_mtr_milli, from_unit_code="MTR", to_unit_code=code, factor_micro=factor)
        return thresh_mtr_milli

    def register_roll_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        actor_id: int | None,
        variant_id: int,
        original_length_milli: int,
        unit_code: str = "MTR",
        unit_cost_paisa: int = 0,
        mill_lot: str = "",
        location_code: str = "SELLABLE",
        roll_code: str | None = None,
        source_type: str = "ROLL_REGISTER",
        grn_line_id: int | None = None,
    ) -> tuple[int, str]:
        v = self.product_repo.ensure_require_variant(conn, variant_id)
        if v["item_type"] != "ROLL_FABRIC":
            raise ValidationError("Fabric rolls can only be registered for ROLL_FABRIC variants.")
        if original_length_milli <= 0:
            raise ValidationError("Roll length must be positive.")

        roll_unit = self.product_repo.get_unit_by_code(conn, unit_code)
        if roll_unit is None:
            raise ValidationError(f"Unknown roll unit '{unit_code}'.")
        validate_unit_qty_milli(original_length_milli, unit=roll_unit)

        loc = self.repo.get_location_by_code(conn, location_code)
        base_qty_milli = self.convert_to_product_base_in_tx(
            conn,
            qty_milli=original_length_milli,
            from_unit_id=int(roll_unit["id"]),
            to_base_unit_id=int(v["base_unit_id"]),
            product_id=int(v["product_id"]),
        )
        code = roll_code.strip() if (roll_code and roll_code.strip()) else self.repo.allocate_roll_code(conn)
        roll_id = self.repo.create_fabric_roll(
            conn,
            roll_code=code,
            variant_id=variant_id,
            location_id=int(loc["id"]),
            original_length_milli=original_length_milli,
            unit_id=int(roll_unit["id"]),
            unit_cost_paisa=unit_cost_paisa,
            mill_lot=mill_lot,
            grn_line_id=grn_line_id,
        )
        self.repo.append_roll_movement(
            conn,
            roll_id=roll_id,
            delta_milli=original_length_milli,
            remaining_after_milli=original_length_milli,
            source_type=source_type,
            source_id=grn_line_id,
            reason=f"Registered roll {code}",
            created_by=actor_id,
        )
        self.repo.append_movement_and_update_balance(
            conn,
            variant_id=variant_id,
            location_id=int(loc["id"]),
            qty_in_milli=base_qty_milli,
            source_type=source_type,
            source_id=roll_id,
            unit_cost_snapshot_paisa=unit_cost_paisa,
            created_by=actor_id,
            allow_negative=False,
        )
        return roll_id, code

    def register_roll(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        original_length: str | int | Decimal,
        unit_code: str = "MTR",
        unit_cost_paisa: int = 0,
        mill_lot: str = "",
        location_code: str = "SELLABLE",
        roll_code: str | None = None,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "inventory.manage_rolls")
        length_milli = to_milli(original_length)
        with self.db.transaction(immediate=True) as conn:
            return self.register_roll_in_tx(
                conn,
                actor_id=ctx.user_id,
                variant_id=variant_id,
                original_length_milli=length_milli,
                unit_code=unit_code,
                unit_cost_paisa=unit_cost_paisa,
                mill_lot=mill_lot,
                location_code=location_code,
                roll_code=roll_code,
            )

    def cut_roll_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        actor_id: int | None,
        roll_id: int,
        cut_length_milli: int,
        source_type: str = "ROLL_CUT",
        source_id: int | None = None,
        reason: str = "",
        mark_damaged: bool = False,
    ) -> str:
        """Cut exact length from a fabric roll, auto-transition REMNANT/EXHAUSTED, and update both ledgers."""
        roll = self.repo.get_fabric_roll(conn, roll_id)
        if roll is None:
            raise ValidationError(f"Fabric roll #{roll_id} not found.")
        if roll["status"] in ("EXHAUSTED", "DAMAGED"):
            raise StockUnavailableError(f"Roll '{roll['roll_code']}' is {roll['status']} and cannot be cut.")
        if cut_length_milli <= 0:
            raise ValidationError("Cut length must be greater than zero.")
        remaining_before = int(roll["remaining_length_milli"])
        if cut_length_milli > remaining_before:
            raise StockUnavailableError(
                f"Requested cut {cut_length_milli / 1000:.3f} {roll['unit_code']} exceeds remaining {remaining_before / 1000:.3f} on roll {roll['roll_code']}."
            )

        remaining_after = remaining_before - cut_length_milli
        if mark_damaged:
            new_status = "DAMAGED"
        elif remaining_after == 0:
            new_status = "EXHAUSTED"
        else:
            thresh_milli = self._remnant_threshold_in_roll_unit(conn, str(roll["unit_code"]), int(roll["product_id"]))
            new_status = "REMNANT" if remaining_after < thresh_milli else "ACTIVE"

        self.repo.update_roll_remaining(
            conn, roll_id=roll_id, remaining_after_milli=remaining_after, status=new_status
        )
        self.repo.append_roll_movement(
            conn,
            roll_id=roll_id,
            delta_milli=-cut_length_milli,
            remaining_after_milli=remaining_after,
            source_type=source_type,
            source_id=source_id,
            reason=reason,
            created_by=actor_id,
        )

        base_out_milli = self.convert_to_product_base_in_tx(
            conn,
            qty_milli=cut_length_milli,
            from_unit_id=int(roll["unit_id"]),
            to_base_unit_id=int(roll["base_unit_id"]),
            product_id=int(roll["product_id"]),
        )
        self.repo.append_movement_and_update_balance(
            conn,
            variant_id=int(roll["variant_id"]),
            location_id=int(roll["location_id"]),
            qty_out_milli=base_out_milli,
            source_type=source_type,
            source_id=source_id or roll_id,
            unit_cost_snapshot_paisa=int(roll["unit_cost_paisa"]),
            created_by=actor_id,
            allow_negative=bool(self.settings_service.get("pos.allow_negative_stock")),
        )
        return new_status

    def cut_roll(
        self,
        ctx: SecurityContext,
        *,
        roll_id: int,
        cut_length: str | int | Decimal,
        reason: str = "",
    ) -> str:
        if not (ctx.has_permission("inventory.manage_rolls") or ctx.has_permission("pos.sell_roll")):
            self.auth_service.require_permission(ctx, "inventory.manage_rolls")
        cut_milli = to_milli(cut_length)
        with self.db.transaction(immediate=True) as conn:
            return self.cut_roll_in_tx(
                conn,
                actor_id=ctx.user_id,
                roll_id=roll_id,
                cut_length_milli=cut_milli,
                source_type="MANUAL_CUT",
                reason=reason.strip() or "Manual roll cut",
            )

    def log_roll_waste(
        self,
        ctx: SecurityContext,
        *,
        roll_id: int,
        waste_length: str | int | Decimal,
        reason: str,
        mark_damaged: bool = False,
    ) -> str:
        self.auth_service.require_permission(ctx, "inventory.manage_rolls")
        if not reason.strip():
            raise ValidationError("A reason is required when logging roll cutting waste or damage.")
        waste_milli = to_milli(waste_length)
        with self.db.transaction(immediate=True) as conn:
            new_status = self.cut_roll_in_tx(
                conn,
                actor_id=ctx.user_id,
                roll_id=roll_id,
                cut_length_milli=waste_milli,
                source_type="ROLL_WASTE",
                reason=reason.strip(),
                mark_damaged=mark_damaged,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="fabric_rolls",
                entity_id=roll_id,
                action="ROLL_WASTE_LOGGED",
                after={"waste_milli": waste_milli, "status": new_status},
                reason=reason.strip(),
            )
            return new_status

    def suggest_fifo_rolls(self, conn: sqlite3.Connection, *, variant_id: int, needed_milli: int) -> list[dict[str, Any]]:
        rolls = self.repo.list_fabric_rolls(conn, variant_id=variant_id, include_exhausted=False, fifo_order=True)
        # Prioritize rolls that can satisfy the full cut in one piece first, FIFO within each tier
        full_fit = [r for r in rolls if int(r["remaining_length_milli"]) >= needed_milli]
        partial = [r for r in rolls if int(r["remaining_length_milli"]) < needed_milli]
        return full_fit + partial

    def list_rolls(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int | None = None,
        status: str | None = None,
        include_exhausted: bool = False,
    ) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "inventory.view")
        with self.db.read_only() as conn:
            return self.repo.list_fabric_rolls(
                conn,
                variant_id=variant_id,
                status=status,
                include_exhausted=include_exhausted,
                fifo_order=True,
            )

    def get_roll_movements(self, ctx: SecurityContext, roll_id: int) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "inventory.view")
        with self.db.read_only() as conn:
            return self.repo.list_roll_movements(conn, roll_id)

    # --- Virtual & Preassembled Bundles (AT-01, E2E-06) ---
    def set_bundle_recipe(
        self,
        ctx: SecurityContext,
        *,
        bundle_variant_id: int,
        components: list[tuple[int, str | int | Decimal]],
    ) -> None:
        self.auth_service.require_permission(ctx, "products.edit")
        if not components:
            raise ValidationError("Bundle recipe must contain at least one component.")
        parsed_comps = [(int(vid), to_milli(qty)) for vid, qty in components]
        with self.db.transaction(immediate=True) as conn:
            bv = self.product_repo.ensure_require_variant(conn, bundle_variant_id)
            if bv["item_type"] not in ("VIRTUAL_BUNDLE", "PREASSEMBLED_BUNDLE"):
                raise ValidationError("Recipes apply only to VIRTUAL_BUNDLE or PREASSEMBLED_BUNDLE variants.")
            for comp_vid, _ in parsed_comps:
                cv = self.product_repo.ensure_require_variant(conn, comp_vid)
                if cv["item_type"] == "VIRTUAL_BUNDLE":
                    raise ValidationError("Nested virtual bundles are not permitted.")
            self.repo.set_bundle_components(conn, bundle_variant_id=bundle_variant_id, components=parsed_comps)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="bundle_components",
                entity_id=bundle_variant_id,
                action="BUNDLE_RECIPE_UPDATED",
                after={"components": parsed_comps},
            )

    def get_bundle_recipe(self, ctx: SecurityContext, bundle_variant_id: int) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "inventory.view")
        with self.db.read_only() as conn:
            return self.repo.get_bundle_components(conn, bundle_variant_id)

    def get_virtual_bundle_available_milli(self, conn: sqlite3.Connection, bundle_variant_id: int) -> int:
        comps = self.repo.get_bundle_components(conn, bundle_variant_id)
        if not comps:
            return 0
        possible_units: list[int] = []
        for c in comps:
            avail = max(0, int(c["available_milli"]))
            per_bundle = int(c["qty_milli"])
            possible_units.append((avail // per_bundle) * 1000)
        return min(possible_units) if possible_units else 0

    def assemble_bundle(
        self,
        ctx: SecurityContext,
        *,
        bundle_variant_id: int,
        qty: str | int | Decimal,
        reason: str = "Preassembled bundle packing",
    ) -> None:
        """Atomically deduct components and credit preassembled bundle balance (E2E-06)."""
        self.auth_service.require_permission(ctx, "inventory.adjust")
        qty_milli = to_milli(qty)
        if qty_milli <= 0 or (qty_milli % 1000) != 0:
            raise ValidationError("Bundle assembly quantity must be a positive whole number.")
        whole_units = qty_milli // 1000

        with self.db.transaction(immediate=True) as conn:
            bv = self.product_repo.ensure_require_variant(conn, bundle_variant_id)
            if bv["item_type"] != "PREASSEMBLED_BUNDLE":
                raise ValidationError("Only PREASSEMBLED_BUNDLE items can be physically assembled.")
            comps = self.repo.get_bundle_components(conn, bundle_variant_id)
            if not comps:
                raise ValidationError("Define bundle components before assembling.")

            sellable = self.repo.get_location_by_code(conn, "SELLABLE")
            loc_id = int(sellable["id"])
            bundle_unit_cost = 0

            for c in comps:
                req_milli = int(c["qty_milli"]) * whole_units
                comp_vid = int(c["component_variant_id"])
                comp_wac = int(c["component_wac_paisa"])
                self.repo.append_movement_and_update_balance(
                    conn,
                    variant_id=comp_vid,
                    location_id=loc_id,
                    qty_out_milli=req_milli,
                    source_type="BUNDLE_ASSEMBLE_OUT",
                    source_id=bundle_variant_id,
                    unit_cost_snapshot_paisa=comp_wac,
                    created_by=ctx.user_id,
                    allow_negative=False,
                )
                line_cost = int(
                    ((Decimal(int(c["qty_milli"])) * Decimal(comp_wac)) / Decimal("1000")).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
                bundle_unit_cost += line_cost

            # Credit assembled bundle + update moving WAC cleanly
            existing_bal = self.repo.get_balance(conn, variant_id=bundle_variant_id, location_id=loc_id)
            old_qty_milli = max(0, existing_bal["on_hand_milli"])
            old_wac = int(bv["wac_cost_paisa"])
            if old_qty_milli + qty_milli > 0 and bundle_unit_cost > 0:
                new_wac = int(
                    (
                        (Decimal(old_qty_milli) * Decimal(old_wac) + Decimal(qty_milli) * Decimal(bundle_unit_cost))
                        / Decimal(old_qty_milli + qty_milli)
                    ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                )
            else:
                new_wac = old_wac

            self.repo.append_movement_and_update_balance(
                conn,
                variant_id=bundle_variant_id,
                location_id=loc_id,
                qty_in_milli=qty_milli,
                source_type="BUNDLE_ASSEMBLE_IN",
                source_id=bundle_variant_id,
                unit_cost_snapshot_paisa=bundle_unit_cost,
                created_by=ctx.user_id,
                allow_negative=False,
            )
            conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (new_wac, bundle_variant_id))
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="variants",
                entity_id=bundle_variant_id,
                action="BUNDLE_ASSEMBLED",
                after={"qty_milli": qty_milli, "unit_cost_paisa": bundle_unit_cost},
                reason=reason,
            )

    # --- Queries & Reconciliation ---
    def get_stock_balances(
        self, ctx: SecurityContext, *, query: str = "", location_code: str | None = None
    ) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "inventory.view")
        can_view_cost = ctx.has_permission("products.view_cost")
        with self.db.read_only() as conn:
            rows = self.repo.list_stock_balances(conn, query=query, location_code=location_code)
        if not can_view_cost:
            for r in rows:
                r["wac_cost_paisa"] = None
        return rows

    def get_stock_balance(
        self, variant_id: int, *, location_code: str = "SELLABLE"
    ) -> dict[str, int]:
        with self.db.read_only() as conn:
            loc = self.repo.get_location_by_code(conn, location_code)
            return self.repo.get_balance(conn, variant_id=int(variant_id), location_id=int(loc["id"]))

    def get_stock_movements(
        self, ctx: SecurityContext, *, variant_id: int | None = None, limit: int = 300
    ) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "inventory.view")
        can_view_cost = ctx.has_permission("products.view_cost")
        with self.db.read_only() as conn:
            rows = self.repo.list_stock_movements(conn, variant_id=variant_id, limit=limit)
        if not can_view_cost:
            for r in rows:
                r["unit_cost_snapshot_paisa"] = None
        return rows

    def reconcile_balances(
        self, ctx: SecurityContext, *, fix_drift: bool = False
    ) -> list[LedgerReconciliationMismatch]:
        """Verify stock_balances.on_hand_milli == SUM(in) - SUM(out) across all variants and locations."""
        self.auth_service.require_permission(ctx, "inventory.view")
        if fix_drift:
            self.auth_service.require_permission(ctx, "admin.database")

        mismatches: list[LedgerReconciliationMismatch] = []
        with self.db.transaction(immediate=fix_drift) as conn:
            rows = conn.execute(
                """
                WITH ledger AS (
                    SELECT variant_id, location_id,
                           SUM(base_qty_in_milli) - SUM(base_qty_out_milli) AS net_milli
                    FROM stock_movements
                    GROUP BY variant_id, location_id
                )
                SELECT COALESCE(sb.variant_id, l.variant_id) AS variant_id,
                       COALESCE(sb.location_id, l.location_id) AS location_id,
                       v.sku,
                       sl.code AS location_code,
                       COALESCE(sb.on_hand_milli, 0) AS bal_milli,
                       COALESCE(l.net_milli, 0) AS led_milli
                FROM ledger l
                LEFT JOIN stock_balances sb ON sb.variant_id = l.variant_id AND sb.location_id = l.location_id
                JOIN variants v ON v.id = COALESCE(sb.variant_id, l.variant_id)
                JOIN stock_locations sl ON sl.id = COALESCE(sb.location_id, l.location_id)
                WHERE COALESCE(sb.on_hand_milli, 0) != COALESCE(l.net_milli, 0)
                UNION
                SELECT sb.variant_id, sb.location_id, v.sku, sl.code AS location_code,
                       sb.on_hand_milli AS bal_milli, COALESCE(l.net_milli, 0) AS led_milli
                FROM stock_balances sb
                LEFT JOIN ledger l ON sb.variant_id = l.variant_id AND sb.location_id = l.location_id
                JOIN variants v ON v.id = sb.variant_id
                JOIN stock_locations sl ON sl.id = sb.location_id
                WHERE sb.on_hand_milli != COALESCE(l.net_milli, 0);
                """
            ).fetchall()

            for r in rows:
                mismatches.append(
                    LedgerReconciliationMismatch(
                        variant_id=int(r["variant_id"]),
                        sku=str(r["sku"]),
                        location_code=str(r["location_code"]),
                        balance_milli=int(r["bal_milli"]),
                        ledger_milli=int(r["led_milli"]),
                    )
                )
                if fix_drift:
                    conn.execute(
                        """
                        INSERT INTO stock_balances (variant_id, location_id, on_hand_milli, reserved_milli)
                        VALUES (?, ?, ?, 0)
                        ON CONFLICT(variant_id, location_id) DO UPDATE SET
                            on_hand_milli = excluded.on_hand_milli;
                        """,
                        (int(r["variant_id"]), int(r["location_id"]), int(r["led_milli"])),
                    )
        return mismatches
