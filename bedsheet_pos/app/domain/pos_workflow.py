"""Headless POS Keyboard Workflow State Machine (v3.3 Section 9.5, KB-01..KB-08)."""
from __future__ import annotations

from enum import Enum


class WorkflowStage(str, Enum):
    IDLE_SEARCH = "S0"
    QTY = "S1"
    UNIT_PRICE = "S2"
    LINE_DISC = "S2b"
    ORDER_DISCOUNT = "S3"
    CHECKOUT_DIALOG = "S11"


class CartFocusStateMachine:
    """Deterministic Enter/Escape keyboard focus state machine for POS billing."""

    def __init__(
        self,
        *,
        enter_chain_mode: str = "PRICE_DISC_BILL",
        include_qty_disc: bool = False,
    ) -> None:
        self.enter_chain_mode = enter_chain_mode
        self.include_qty_disc = include_qty_disc
        self.stage: WorkflowStage = WorkflowStage.IDLE_SEARCH
        self.active_line_index: int | None = None

    def configure(self, *, enter_chain_mode: str, include_qty_disc: bool = False) -> None:
        self.enter_chain_mode = enter_chain_mode
        self.include_qty_disc = include_qty_disc

    def on_item_added(self, line_index: int, *, is_roll_fabric: bool = False) -> WorkflowStage:
        """Select initial counter stage immediately after scan/search item addition (KB-01)."""
        self.active_line_index = line_index
        if is_roll_fabric or self.enter_chain_mode == "QTY_PRICE_DISC_BILL":
            self.stage = WorkflowStage.QTY
        else:
            self.stage = WorkflowStage.UNIT_PRICE
        return self.stage

    def on_enter_from_empty_search(self, *, has_cart_items: bool) -> WorkflowStage:
        """Pressing Enter on empty search box with cart items jumps directly to Order Discount (KB-04)."""
        if has_cart_items and self.stage == WorkflowStage.IDLE_SEARCH:
            self.stage = WorkflowStage.ORDER_DISCOUNT
        return self.stage

    def on_stage_enter_commit(self, *, valid: bool = True) -> WorkflowStage:
        """Advance along active Enter-chain after committing current focused field."""
        if not valid:
            return self.stage

        if self.stage == WorkflowStage.QTY:
            self.stage = WorkflowStage.UNIT_PRICE
        elif self.stage == WorkflowStage.UNIT_PRICE:
            if self.include_qty_disc:
                self.stage = WorkflowStage.LINE_DISC
            else:
                self.stage = WorkflowStage.ORDER_DISCOUNT
        elif self.stage == WorkflowStage.LINE_DISC:
            self.stage = WorkflowStage.ORDER_DISCOUNT
        elif self.stage == WorkflowStage.ORDER_DISCOUNT:
            self.stage = WorkflowStage.CHECKOUT_DIALOG
        elif self.stage == WorkflowStage.CHECKOUT_DIALOG:
            self.stage = WorkflowStage.IDLE_SEARCH
            self.active_line_index = None
        return self.stage

    def on_escape(self) -> WorkflowStage:
        """Esc ladder: S11 -> S3, any cart edit stage -> S0, S0 -> S0."""
        if self.stage == WorkflowStage.CHECKOUT_DIALOG:
            self.stage = WorkflowStage.ORDER_DISCOUNT
        else:
            self.stage = WorkflowStage.IDLE_SEARCH
        return self.stage

    def focus_search(self) -> WorkflowStage:
        self.stage = WorkflowStage.IDLE_SEARCH
        return self.stage

    def focus_order_discount(self, *, has_cart_items: bool) -> WorkflowStage:
        if has_cart_items:
            self.stage = WorkflowStage.ORDER_DISCOUNT
        return self.stage

    def open_checkout(self, *, has_cart_items: bool) -> WorkflowStage:
        if has_cart_items:
            self.stage = WorkflowStage.CHECKOUT_DIALOG
        return self.stage
