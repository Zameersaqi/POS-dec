"""Service layer for Cash Shifts (T51-T52), Operational Expenses (T70-T71), and Stocktake (T35-T36)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from app.config.errors import PaymentError, PermissionDeniedError, ValidationError
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.domain.quantity import to_milli, validate_unit_qty_milli
from app.repositories.audit_repo import AuditRepository
from app.repositories.cash_repo import CashAndStocktakeRepository
from app.repositories.inventory_repo import InventoryRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.settings_service import SettingsService


PKR_DENOMINATIONS: tuple[int, ...] = (5000, 1000, 500, 100, 50, 20, 10, 5, 2, 1)


def compute_denomination_total_paisa(denominations: dict[int, int]) -> int:
    total_pkr = 0
    for denom, count in denominations.items():
        d = int(denom)
        c = int(count)
        if d <= 0 or c < 0:
            raise ValidationError("Denomination values must be positive and counts non-negative.")
        total_pkr += d * c
    return total_pkr * 100


class CashAndStocktakeService:
    """Coordinates cash shift lifecycle, expenses, and blind/approved stocktake postings."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        workstation: WorkstationIdentity,
        *,
        cash_repo: CashAndStocktakeRepository | None = None,
        inventory_repo: InventoryRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.workstation = workstation
        self.repo = cash_repo or CashAndStocktakeRepository()
        self.inventory_repo = inventory_repo or InventoryRepository()
        self.audit_repo = audit_repo or AuditRepository()

    # =========================================================================
    # Cash Shifts (T51, T52)
    # =========================================================================
    def open_shift(
        self,
        ctx: SecurityContext,
        *,
        opening_float_paisa: int | None = None,
    ) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "cash.open_shift")
        if opening_float_paisa is None:
            opening_float_paisa = int(self.settings_service.get("cash.opening_float_default_paisa"))
        if int(opening_float_paisa) < 0:
            raise ValidationError("Opening float cannot be negative.")

        ws_id = self.workstation.workstation_id
        with self.db.transaction(immediate=True) as conn:
            existing = self.repo.get_open_shift(conn, ws_id)
            if existing is not None:
                raise ValidationError(f"Workstation '{ws_id}' already has OPEN shift #{existing['id']}.")
            sid = self.repo.create_shift(
                conn,
                workstation_id=ws_id,
                opened_by=ctx.user_id,
                opening_float_paisa=int(opening_float_paisa),
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="cash_sessions",
                entity_id=sid,
                action="SHIFT_OPENED",
                after={"workstation_id": ws_id, "opening_float_paisa": int(opening_float_paisa)},
            )
            return self.repo.compute_shift_cash_totals(conn, sid)

    def get_open_shift(self, ctx: SecurityContext) -> dict[str, Any] | None:
        self.auth_service.require_permission(ctx, "pos.create_sale") if "pos.create_sale" in ctx.permissions else None
        with self.db.read_only() as conn:
            s = self.repo.get_open_shift(conn, self.workstation.workstation_id)
            if s is None:
                return None
            return self.repo.compute_shift_cash_totals(conn, int(s["id"]))

    def get_shift_summary(self, ctx: SecurityContext, shift_id: int) -> dict[str, Any]:
        if not (ctx.has_permission("cash.open_shift") or ctx.has_permission("cash.close_shift") or ctx.has_permission("reports.view")):
            raise PermissionDeniedError("Insufficient permissions to view cash shift.")
        with self.db.read_only() as conn:
            res = self.repo.compute_shift_cash_totals(conn, shift_id)
            res["movements"] = self.repo.list_movements(conn, shift_id)
            return res

    def list_shifts(self, ctx: SecurityContext, *, workstation_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if not (ctx.has_permission("cash.open_shift") or ctx.has_permission("cash.close_shift") or ctx.has_permission("reports.view")):
            raise PermissionDeniedError("Insufficient permissions to list cash shifts.")
        with self.db.read_only() as conn:
            return self.repo.list_shifts(conn, workstation_id=workstation_id, limit=limit)

    def record_cash_drawer_adjustment(
        self,
        ctx: SecurityContext,
        *,
        direction: str,
        amount_paisa: int,
        reason: str,
        shift_id: int | None = None,
    ) -> int:
        self.auth_service.require_permission(ctx, "cash.open_shift")
        d = direction.strip().upper()
        if d not in ("IN", "OUT"):
            raise ValidationError("Cash drawer adjustment direction must be IN or OUT.")
        amt = int(amount_paisa)
        if amt <= 0:
            raise ValidationError("Adjustment amount must be greater than zero.")
        if not reason.strip():
            raise ValidationError("Reason is required for cash drawer pay-in/drop.")

        allow_neg = bool(self.settings_service.get("exp.allow_negative_drawer"))
        with self.db.transaction(immediate=True) as conn:
            if shift_id is None:
                open_s = self.repo.get_open_shift(conn, self.workstation.workstation_id)
                if open_s is None:
                    raise ValidationError("No OPEN shift found on this workstation.")
                shift_id = int(open_s["id"])
            totals = self.repo.compute_shift_cash_totals(conn, shift_id)
            if totals["shift"]["status"] != "OPEN":
                raise ValidationError("Cannot adjust cash on a CLOSED shift.")
            if d == "OUT" and not allow_neg and amt > totals["expected_cash_paisa"]:
                raise PaymentError("Cash drop exceeds expected drawer cash and negative drawer is disallowed.")
            mid = self.repo.append_movement(
                conn,
                session_id=shift_id,
                direction=d,
                source_type="MANUAL_PAYIN" if d == "IN" else "CASH_DROP",
                source_id=None,
                amount_paisa=amt,
                reason=reason.strip(),
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="cash_movements",
                entity_id=mid,
                action=f"CASH_{d}",
                after={"shift_id": shift_id, "amount_paisa": amt, "reason": reason.strip()},
            )
            return mid

    def close_shift(
        self,
        ctx: SecurityContext,
        *,
        shift_id: int | None = None,
        counted_paisa: int | None = None,
        denominations: dict[int, int] | None = None,
        variance_reason: str = "",
        approver_ctx: SecurityContext | None = None,
    ) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "cash.close_shift")
        if denominations is not None:
            counted = compute_denomination_total_paisa(denominations)
        elif counted_paisa is not None:
            counted = int(counted_paisa)
        else:
            raise ValidationError("Either counted_paisa or denomination counts must be provided.")
        if counted < 0:
            raise ValidationError("Counted cash cannot be negative.")

        tolerance = int(self.settings_service.get("cash.variance_tolerance_paisa"))
        deny_unapproved = bool(self.settings_service.get("cash.deny_close_with_variance_unapproved"))

        with self.db.transaction(immediate=True) as conn:
            if shift_id is None:
                open_s = self.repo.get_open_shift(conn, self.workstation.workstation_id)
                if open_s is None:
                    raise ValidationError("No OPEN shift found to close.")
                shift_id = int(open_s["id"])

            summary = self.repo.compute_shift_cash_totals(conn, shift_id)
            if summary["shift"]["status"] != "OPEN":
                raise ValidationError(f"Shift #{shift_id} is already CLOSED.")

            expected = int(summary["expected_cash_paisa"])
            variance = counted - expected
            out_of_tolerance = abs(variance) > tolerance

            approved_by: int | None = None
            if out_of_tolerance:
                if not variance_reason.strip():
                    raise ValidationError(
                        f"Variance of {variance / 100:.2f} exceeds tolerance ({tolerance / 100:.2f}); explanation is required."
                    )
                eff_approver = approver_ctx or ctx
                if deny_unapproved:
                    self.auth_service.require_permission(eff_approver, "cash.approve_variance")
                    approved_by = eff_approver.user_id
                elif eff_approver.has_permission("cash.approve_variance"):
                    approved_by = eff_approver.user_id

            self.repo.close_shift(
                conn,
                shift_id=shift_id,
                expected_cash_paisa=expected,
                counted_paisa=counted,
                variance_paisa=variance,
                variance_reason=variance_reason,
                approved_by=approved_by,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                approver_id=approved_by,
                entity="cash_sessions",
                entity_id=shift_id,
                action="SHIFT_CLOSED",
                after={
                    "expected_cash_paisa": expected,
                    "counted_paisa": counted,
                    "variance_paisa": variance,
                    "variance_reason": variance_reason.strip(),
                    "denominations": denominations,
                },
            )
            closed = self.repo.compute_shift_cash_totals(conn, shift_id)
            closed["movements"] = self.repo.list_movements(conn, shift_id)
            return closed

    # =========================================================================
    # Expenses (T70, T71)
    # =========================================================================
    def list_expense_categories(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        if not (ctx.has_permission("expenses.create") or ctx.has_permission("reports.view")):
            raise PermissionDeniedError("Insufficient permission to view expense categories.")
        with self.db.read_only() as conn:
            return self.repo.list_expense_categories(conn)

    def create_expense_category(self, ctx: SecurityContext, name: str) -> int:
        self.auth_service.require_permission(ctx, "expenses.create")
        with self.db.transaction(immediate=True) as conn:
            cid = self.repo.create_expense_category(conn, name)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="expense_categories",
                entity_id=cid,
                action="EXPENSE_CATEGORY_CREATED",
                after={"name": name.strip()},
            )
            return cid

    def record_expense(
        self,
        ctx: SecurityContext,
        *,
        category_id: int,
        amount_paisa: int,
        source: str = "CASH",
        expense_date: str | None = None,
        reference_no: str = "",
        description: str = "",
        shift_id: int | None = None,
        approver_ctx: SecurityContext | None = None,
    ) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "expenses.create")
        amt = int(amount_paisa)
        if amt <= 0:
            raise ValidationError("Expense amount must be greater than zero.")
        src = source.strip().upper()
        if src not in ("CASH", "BANK"):
            raise ValidationError("Expense source must be CASH or BANK.")
        exp_date = (expense_date or date.today().isoformat()).strip()

        approval_threshold = int(self.settings_service.get("exp.manager_approval_above_paisa"))
        allow_neg_drawer = bool(self.settings_service.get("exp.allow_negative_drawer"))
        eff_approver_id: int | None = None
        if approval_threshold > 0 and amt > approval_threshold:
            eff_approver = approver_ctx or ctx
            self.auth_service.require_permission(eff_approver, "cash.approve_variance")
            eff_approver_id = eff_approver.user_id

        with self.db.transaction(immediate=True) as conn:
            cat = self.repo.get_expense_category(conn, category_id)
            if cat is None:
                raise ValidationError(f"Expense category #{category_id} not found.")

            target_shift_id: int | None = None
            if src == "CASH":
                if shift_id is None:
                    open_s = self.repo.get_open_shift(conn, self.workstation.workstation_id)
                    if open_s is None:
                        raise ValidationError("An OPEN cash shift is required to pay a CASH expense.")
                    target_shift_id = int(open_s["id"])
                else:
                    target_shift_id = int(shift_id)
                totals = self.repo.compute_shift_cash_totals(conn, target_shift_id)
                if totals["shift"]["status"] != "OPEN":
                    raise ValidationError("Cannot post CASH expense against a CLOSED shift.")
                if not allow_neg_drawer and amt > totals["expected_cash_paisa"]:
                    raise PaymentError(
                        f"Cash expense ({amt / 100:.2f}) exceeds expected drawer cash ({totals['expected_cash_paisa'] / 100:.2f}) and negative drawer is disabled."
                    )

            exp_no = self.repo.allocate_doc_no(conn, "EXP", "EXP-")
            eid = self.repo.insert_expense(
                conn,
                expense_no=exp_no,
                expense_date=exp_date,
                category_id=category_id,
                amount_paisa=amt,
                source=src,
                reference_no=reference_no,
                description=description,
                created_by=ctx.user_id,
            )
            if src == "CASH" and target_shift_id is not None:
                self.repo.append_movement(
                    conn,
                    session_id=target_shift_id,
                    direction="OUT",
                    source_type="EXPENSE",
                    source_id=eid,
                    amount_paisa=amt,
                    reason=f"{exp_no}: {cat['name']} - {description}".strip(" -"),
                )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                approver_id=eff_approver_id,
                entity="expenses",
                entity_id=eid,
                action="EXPENSE_RECORDED",
                after={"expense_no": exp_no, "amount_paisa": amt, "source": src, "category_id": category_id},
            )
            exp = self.repo.get_expense(conn, eid)
            assert exp is not None
            return exp

    def list_expenses(
        self,
        ctx: SecurityContext,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        category_id: int | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if not (ctx.has_permission("expenses.create") or ctx.has_permission("reports.view")):
            raise PermissionDeniedError("Insufficient permissions to view expenses.")
        with self.db.read_only() as conn:
            return self.repo.list_expenses(
                conn, date_from=date_from, date_to=date_to, category_id=category_id, limit=limit
            )

    # =========================================================================
    # Stocktake / Physical Inventory Count (T35, T36)
    # =========================================================================
    def create_stock_count(
        self,
        ctx: SecurityContext,
        *,
        location_code: str = "SELLABLE",
        blind: bool | None = None,
        variant_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "inventory.stocktake")
        is_blind = bool(self.settings_service.get("count.blind_default")) if blind is None else bool(blind)
        with self.db.transaction(immediate=True) as conn:
            loc = self.inventory_repo.get_location_by_code(conn, location_code)
            items = self.repo.list_countable_variants_with_balance(
                conn, location_id=int(loc["id"]), variant_ids=variant_ids
            )
            if not items:
                raise ValidationError("No active countable variants found for stocktake.")
            count_no = self.repo.allocate_doc_no(conn, "COUNT", "ST-")
            lines = [(int(it["variant_id"]), int(it["on_hand_milli"])) for it in items]
            cid = self.repo.create_stock_count(
                conn,
                count_no=count_no,
                location_id=int(loc["id"]),
                blind=is_blind,
                created_by=ctx.user_id,
                lines=lines,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="stock_counts",
                entity_id=cid,
                action="STOCK_COUNT_CREATED",
                after={"count_no": count_no, "location": loc["code"], "blind": is_blind, "line_count": len(lines)},
            )
            return self._mask_blind_if_needed(ctx, self.repo.get_stock_count(conn, cid))

    def _mask_blind_if_needed(self, ctx: SecurityContext, doc: dict[str, Any] | None) -> dict[str, Any]:
        if doc is None:
            raise ValidationError("Stock count not found.")
        if (
            int(doc["blind"]) == 1
            and doc["status"] in ("DRAFT", "COUNTING")
            and not ctx.has_permission("inventory.approve_count")
        ):
            masked = dict(doc)
            masked_lines = []
            for ln in doc["lines"]:
                copy_ln = dict(ln)
                copy_ln["expected_base_milli"] = None
                copy_ln["variance_base_milli"] = None
                masked_lines.append(copy_ln)
            masked["lines"] = masked_lines
            return masked
        return doc

    def get_stock_count(self, ctx: SecurityContext, count_id: int) -> dict[str, Any]:
        if not (ctx.has_permission("inventory.stocktake") or ctx.has_permission("inventory.view")):
            raise PermissionDeniedError("Insufficient permissions to view stocktake.")
        with self.db.read_only() as conn:
            doc = self.repo.get_stock_count(conn, count_id)
            return self._mask_blind_if_needed(ctx, doc)

    def list_stock_counts(self, ctx: SecurityContext, *, limit: int = 100) -> list[dict[str, Any]]:
        if not (ctx.has_permission("inventory.stocktake") or ctx.has_permission("inventory.view")):
            raise PermissionDeniedError("Insufficient permissions to list stocktakes.")
        with self.db.read_only() as conn:
            return self.repo.list_stock_counts(conn, limit=limit)

    def record_counted_qty(
        self,
        ctx: SecurityContext,
        *,
        count_id: int,
        variant_id: int,
        counted_qty: str | int | Decimal,
    ) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "inventory.stocktake")
        counted_milli = to_milli(counted_qty)
        if counted_milli < 0:
            raise ValidationError("Counted quantity cannot be negative.")

        with self.db.transaction(immediate=True) as conn:
            doc = self.repo.get_stock_count(conn, count_id)
            if doc is None:
                raise ValidationError(f"Stock count #{count_id} not found.")
            if doc["status"] not in ("DRAFT", "COUNTING"):
                raise ValidationError(f"Cannot modify counts in status '{doc['status']}'.")
            line = next((ln for ln in doc["lines"] if int(ln["variant_id"]) == int(variant_id)), None)
            if line is None:
                raise ValidationError(f"Variant #{variant_id} is not included in count #{count_id}.")
            validate_unit_qty_milli(
                counted_milli,
                unit_code=str(line["unit_code"]),
                is_continuous=bool(line["is_continuous"]),
                allow_zero=True,
            )
            self.repo.update_count_line(
                conn, count_id=count_id, variant_id=variant_id, counted_base_milli=counted_milli
            )
            if doc["status"] == "DRAFT":
                self.repo.set_stock_count_status(conn, count_id=count_id, status="COUNTING")
            updated = self.repo.get_stock_count(conn, count_id)
            return self._mask_blind_if_needed(ctx, updated)

    def submit_stock_count(self, ctx: SecurityContext, count_id: int) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "inventory.stocktake")
        with self.db.transaction(immediate=True) as conn:
            doc = self.repo.get_stock_count(conn, count_id)
            if doc is None:
                raise ValidationError(f"Stock count #{count_id} not found.")
            if doc["status"] not in ("DRAFT", "COUNTING"):
                raise ValidationError(f"Stock count #{count_id} cannot be submitted from '{doc['status']}'.")
            uncounted = [ln["sku"] for ln in doc["lines"] if ln["counted_base_milli"] is None]
            if uncounted:
                raise ValidationError(
                    f"All lines must be counted before submitting (uncounted: {', '.join(uncounted[:5])})."
                )
            self.repo.set_stock_count_status(conn, count_id=count_id, status="PENDING_APPROVAL")
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="stock_counts",
                entity_id=count_id,
                action="STOCK_COUNT_SUBMITTED",
                after={"count_no": doc["count_no"]},
            )
            return self._mask_blind_if_needed(ctx, self.repo.get_stock_count(conn, count_id))

    def approve_and_post_stock_count(
        self,
        ctx: SecurityContext,
        count_id: int,
        *,
        approver_ctx: SecurityContext | None = None,
    ) -> dict[str, Any]:
        require_approval = bool(self.settings_service.get("count.require_approval"))
        eff_approver = approver_ctx or ctx
        if require_approval:
            self.auth_service.require_permission(eff_approver, "inventory.approve_count")
        else:
            self.auth_service.require_permission(ctx, "inventory.stocktake")

        with self.db.transaction(immediate=True) as conn:
            doc = self.repo.get_stock_count(conn, count_id)
            if doc is None:
                raise ValidationError(f"Stock count #{count_id} not found.")
            if doc["status"] == "POSTED":
                raise ValidationError(f"Stock count #{count_id} is already POSTED.")
            uncounted = [ln["sku"] for ln in doc["lines"] if ln["counted_base_milli"] is None]
            if uncounted:
                raise ValidationError("Cannot post stock count with uncounted lines.")

            loc_id = int(doc["location_id"])
            posted_variances = 0
            for ln in doc["lines"]:
                vid = int(ln["variant_id"])
                counted = int(ln["counted_base_milli"])
                bal = self.inventory_repo.get_balance(conn, variant_id=vid, location_id=loc_id)
                delta = counted - int(bal["on_hand_milli"])
                if delta == 0:
                    continue
                posted_variances += 1
                self.inventory_repo.append_movement_and_update_balance(
                    conn,
                    variant_id=vid,
                    location_id=loc_id,
                    qty_in_milli=delta if delta > 0 else 0,
                    qty_out_milli=abs(delta) if delta < 0 else 0,
                    source_type="STOCKTAKE",
                    source_id=count_id,
                    unit_cost_snapshot_paisa=int(ln["wac_cost_paisa"]),
                    created_by=eff_approver.user_id,
                    allow_negative=True,
                )

            self.repo.set_stock_count_status(
                conn,
                count_id=count_id,
                status="POSTED",
                approved_by=eff_approver.user_id,
                set_posted_at=True,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                approver_id=eff_approver.user_id,
                entity="stock_counts",
                entity_id=count_id,
                action="STOCK_COUNT_POSTED",
                after={"count_no": doc["count_no"], "variance_lines_posted": posted_variances},
            )
            final_doc = self.repo.get_stock_count(conn, count_id)
            assert final_doc is not None
            return final_doc
