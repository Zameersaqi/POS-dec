"""Main POS Billing Counter Screen (SCR-02) with PRICE_DISC_BILL / QTY_PRICE_DISC_BILL workflow."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import ProductNotFoundError
from app.domain.cart import CartCalculation, CartCalculator, CartLine, CartState
from app.domain.money import format_money_pkr, paisa_to_decimal_pkr, pkr_to_paisa
from app.domain.pos_workflow import CartFocusStateMachine, WorkflowStage
from app.domain.quantity import format_qty_milli, to_milli
from app.services.auth_service import AuthService, SecurityContext
from app.services.hold_service import HoldService
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.keyboard_workflow import AutoSelectDelegate, AutoSelectEventFilter, CartFocusController
from app.ui.pin_dialog import ManagerPinDialog


class HeldCartsDialog(QDialog):
    def __init__(self, held_rows: list[dict[str, Any]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Resume Held Sale (F7)")
        self.setMinimumSize(540, 320)
        self.selected_hold_id: int | None = None
        self.discard_hold_id: int | None = None

        layout = QVBoxLayout(self)
        self.list_widget = QListWidget()
        for r in held_rows:
            text = f"{r['hold_no']}  |  {r['label']}  |  By {r.get('created_by_username') or '-'}  |  {str(r['created_at'])[:16]}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, int(r["id"]))
            self.list_widget.addItem(item)
        self.list_widget.itemDoubleClicked.connect(lambda _it: self._on_resume())
        layout.addWidget(self.list_widget)

        btns = QHBoxLayout()
        discard_btn = QPushButton("Discard Selected")
        discard_btn.clicked.connect(self._on_discard)
        btns.addWidget(discard_btn)
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        resume_btn = QPushButton("Resume Sale")
        resume_btn.setDefault(True)
        resume_btn.clicked.connect(self._on_resume)
        btns.addWidget(cancel_btn)
        btns.addWidget(resume_btn)
        layout.addLayout(btns)

    def _on_resume(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is None:
            return
        self.selected_hold_id = int(cur.data(Qt.ItemDataRole.UserRole))
        self.accept()

    def _on_discard(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is None:
            return
        self.discard_hold_id = int(cur.data(Qt.ItemDataRole.UserRole))
        self.accept()


class POSScreen(QWidget):
    """SCR-02: High-speed POS billing counter with deterministic calculation & keyboard Enter-chain."""

    def __init__(
        self,
        *,
        auth_service: AuthService,
        settings_service: SettingsService,
        product_service: ProductService,
        inventory_service: InventoryService,
        hold_service: HoldService,
        actor_ctx: SecurityContext,
        on_checkout_requested: Callable[[CartState, CartCalculation], bool] | None = None,
        on_select_customer_requested: Callable[[CartState], tuple[int, str, int | None] | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.product_service = product_service
        self.inventory_service = inventory_service
        self.hold_service = hold_service
        self.actor_ctx = actor_ctx
        self.on_checkout_requested = on_checkout_requested
        self.on_select_customer_requested = on_select_customer_requested

        self.cart = CartState(
            price_tier=str(self.settings_service.get("pos.default_price_tier") or "RETAIL")
        )
        self.last_calc: CartCalculation = CartCalculator.compute(self.cart)
        self.state_machine = CartFocusStateMachine(
            enter_chain_mode=str(self.settings_service.get("pos.enter_chain_mode") or "PRICE_DISC_BILL"),
            include_qty_disc=bool(self.settings_service.get("pos.enter_chain_include_qty_disc")),
        )
        self._suppress_table_signals = False

        self._build_ui()
        self.settings_service.subscribe(self._on_settings_changed)
        self._apply_live_settings()
        self.refresh_cart_display()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Header Bar
        top_bar = QHBoxLayout()
        self.customer_lbl = QLabel("Customer: Walk-In Customer")
        self.customer_lbl.setStyleSheet("font-weight: bold;")
        top_bar.addWidget(self.customer_lbl)

        self.cust_btn = QPushButton("Select Customer (F4)")
        self.cust_btn.clicked.connect(self._on_select_customer)
        top_bar.addWidget(self.cust_btn)

        top_bar.addWidget(QLabel("Tier:"))
        self.tier_combo = QComboBox()
        self.tier_combo.addItems(["RETAIL", "WHOLESALE"])
        self.tier_combo.setCurrentText(self.cart.price_tier)
        self.tier_combo.currentTextChanged.connect(self._on_tier_changed)
        top_bar.addWidget(self.tier_combo)

        self.chain_lbl = QLabel("")
        top_bar.addWidget(self.chain_lbl)
        top_bar.addStretch(1)

        self.hold_btn = QPushButton("Hold (F6)")
        self.hold_btn.clicked.connect(self._on_hold_cart)
        top_bar.addWidget(self.hold_btn)

        self.resume_btn = QPushButton("Resume (F7)")
        self.resume_btn.clicked.connect(self._on_resume_cart)
        top_bar.addWidget(self.resume_btn)

        clear_btn = QPushButton("Clear Cart")
        clear_btn.clicked.connect(self._on_clear_cart)
        top_bar.addWidget(clear_btn)
        root.addLayout(top_bar)

        # Scan / Search Bar (S0)
        scan_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Scan Barcode or Product Code (1001), or type name & press Enter (Ctrl+F)...")
        self.search_input.returnPressed.connect(self._on_search_enter)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        scan_row.addWidget(self.search_input, 4)

        add_btn = QPushButton("Add Item")
        add_btn.clicked.connect(self._on_search_enter)
        scan_row.addWidget(add_btn)
        root.addLayout(scan_row)

        self.search_results = QListWidget()
        self.search_results.setMaximumHeight(110)
        self.search_results.setVisible(False)
        self.search_results.itemDoubleClicked.connect(self._on_pick_search_item)
        root.addWidget(self.search_results)

        # Split workspace: Cart Grid + Summary Rail
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.cart_table = QTableWidget(0, 9)
        self.cart_table.setHorizontalHeaderLabels([
            "Code",
            "Product",
            "Unit",
            "Qty",
            "Unit Price",
            "Line Disc",
            "Tax",
            "Line Total",
            "Remove",
        ])
        self.cart_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.cart_table.setItemDelegate(
            AutoSelectDelegate(
                enabled_fn=lambda: bool(self.settings_service.get("ui.auto_select_numeric_inputs")),
                parent=self.cart_table,
            )
        )
        self.cart_table.cellChanged.connect(self._on_cart_cell_changed)
        splitter.addWidget(self.cart_table)

        # Right Summary Rail
        rail = QGroupBox("Bill Summary")
        rail.setMinimumWidth(290)
        rlayout = QVBoxLayout(rail)
        form = QFormLayout()

        self.subtotal_lbl = QLabel("Rs. 0")
        self.line_disc_lbl = QLabel("Rs. 0")
        self.tax_lbl = QLabel("Rs. 0")

        disc_row = QHBoxLayout()
        self.order_disc_mode = QComboBox()
        self.order_disc_mode.addItems(["FIXED", "PCT"])
        self.order_disc_mode.currentIndexChanged.connect(self._on_order_discount_changed)
        self.order_disc_input = QLineEdit("0")
        self.order_disc_input.installEventFilter(
            AutoSelectEventFilter(
                enabled_fn=lambda: bool(self.settings_service.get("ui.auto_select_numeric_inputs")),
                parent=self.order_disc_input,
            )
        )
        self.order_disc_input.returnPressed.connect(self._on_order_discount_enter)
        disc_row.addWidget(self.order_disc_mode)
        disc_row.addWidget(self.order_disc_input)

        self.order_disc_val_lbl = QLabel("Rs. 0")
        self.grand_total_lbl = QLabel("Rs. 0")
        self.grand_total_lbl.setStyleSheet("font-size: 22px; font-weight: bold;")

        form.addRow("Subtotal:", self.subtotal_lbl)
        form.addRow("Line Discounts:", self.line_disc_lbl)
        form.addRow("Order Disc (S3):", disc_row)
        form.addRow("Order Disc Amt:", self.order_disc_val_lbl)
        form.addRow("Tax Total:", self.tax_lbl)
        form.addRow("GRAND TOTAL:", self.grand_total_lbl)
        rlayout.addLayout(form)

        self.warning_lbl = QLabel("")
        self.warning_lbl.setWordWrap(True)
        rlayout.addWidget(self.warning_lbl)
        rlayout.addStretch(1)

        self.checkout_btn = QPushButton("Checkout / Bill (F8)")
        self.checkout_btn.setMinimumHeight(46)
        self.checkout_btn.setStyleSheet("font-size: 15px; font-weight: bold;")
        self.checkout_btn.clicked.connect(self._on_checkout)
        rlayout.addWidget(self.checkout_btn)
        splitter.addWidget(rail)

        splitter.setSizes([720, 300])
        root.addWidget(splitter, 1)

        self.focus_controller = CartFocusController(
            host_widget=self,
            search_input=self.search_input,
            cart_table=self.cart_table,
            order_discount_input=self.order_disc_input,
            state_machine=self.state_machine,
            on_open_checkout=self._on_checkout,
            parent=self,
        )

    def _on_settings_changed(self, _changed_keys: list[str]) -> None:
        self._apply_live_settings()
        self.refresh_cart_display()

    def _apply_live_settings(self) -> None:
        mode = str(self.settings_service.get("pos.enter_chain_mode") or "PRICE_DISC_BILL")
        incl = bool(self.settings_service.get("pos.enter_chain_include_qty_disc"))
        self.state_machine.configure(enter_chain_mode=mode, include_qty_disc=incl)
        self.chain_lbl.setText(f"[{mode}]")
        self.focus_controller.bind_shortcuts(
            {
                str(self.settings_service.get("keys.focus_search") or "Ctrl+F"): self._focus_search,
                str(self.settings_service.get("keys.select_customer") or "F4"): self._on_select_customer,
                str(self.settings_service.get("keys.hold_sale") or "F6"): self._on_hold_cart,
                str(self.settings_service.get("keys.resume_sale") or "F7"): self._on_resume_cart,
                str(self.settings_service.get("keys.checkout") or "F8"): self._on_checkout,
                "Ctrl+D": lambda: self.focus_controller.apply_stage_focus(
                    self.state_machine.focus_order_discount(has_cart_items=bool(self.cart.lines))
                ),
                "Esc": self._on_escape,
            }
        )

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Delete and self.cart_table.hasFocus():
            row = self.cart_table.currentRow()
            if row >= 0:
                self._remove_cart_row(row)
                return
        super().keyPressEvent(event)

    def _focus_search(self) -> None:
        self.focus_controller.apply_stage_focus(self.state_machine.focus_search())

    def _on_escape(self) -> None:
        self.search_results.setVisible(False)
        next_stage = self.state_machine.on_escape()
        self.focus_controller.apply_stage_focus(next_stage)

    def _on_search_text_changed(self, text: str) -> None:
        q = text.strip()
        if len(q) < 2:
            self.search_results.setVisible(False)
            return
        rows = self.product_service.search_variants(self.actor_ctx, query=q, limit=10)
        self.search_results.clear()
        for v in rows:
            sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
            dec = int(self.settings_service.get("reg.currency_decimals") or 0)
            pr = format_money_pkr(int(v["retail_price_paisa"]), symbol=sym, decimals=dec)
            lbl = f"{v['sku']}  |  {v['name_en']}  {v['attribute_signature']}  |  {pr}"
            item = QListWidgetItem(lbl)
            item.setData(Qt.ItemDataRole.UserRole, int(v["id"]))
            self.search_results.addItem(item)
        self.search_results.setVisible(len(rows) > 0)

    def _on_pick_search_item(self, item: QListWidgetItem) -> None:
        vid = int(item.data(Qt.ItemDataRole.UserRole))
        v = self.product_service.get_variant(self.actor_ctx, vid)
        self.search_results.setVisible(False)
        self.search_input.clear()
        self._add_variant_to_cart(v)

    def _on_search_enter(self) -> None:
        q = self.search_input.text().strip()
        if not q:
            if self.cart.lines:
                stage = self.state_machine.on_enter_from_empty_search(has_cart_items=True)
                self.focus_controller.apply_stage_focus(stage)
            return
        try:
            v = self.product_service.find_by_scan(self.actor_ctx, q)
            self.search_results.setVisible(False)
            self.search_input.clear()
            self._add_variant_to_cart(v)
        except ProductNotFoundError:
            if self.search_results.count() > 0:
                self._on_pick_search_item(self.search_results.item(0))
            else:
                QMessageBox.information(self, "Not Found", f"No product found for '{q}'.")

    def _add_variant_to_cart(self, v: dict[str, Any]) -> None:
        vid = int(v["id"])
        price_res = self.product_service.resolve_variant_price(
            self.actor_ctx,
            variant_id=vid,
            tier=self.cart.price_tier,
            price_list_id=self.cart.price_list_id,
        )
        roll_id: int | None = None
        roll_code = ""
        qty_milli = 1000

        if v["item_type"] == "ROLL_FABRIC":
            rolls = self.inventory_service.list_rolls(self.actor_ctx, variant_id=vid, include_exhausted=False)
            if not rolls:
                QMessageBox.warning(self, "No Active Rolls", "No active or remnant rolls available for this fabric.")
                return
            roll_choices = [
                f"{r['roll_code']} ({format_qty_milli(int(r['remaining_length_milli']))} {r['unit_code']} - {r['status']})"
                for r in rolls
            ]
            chosen, ok = QInputDialog.getItem(self, "Select Thaan Roll", "Available Rolls (FIFO):", roll_choices, 0, False)
            if not ok:
                return
            r_idx = roll_choices.index(chosen)
            roll = rolls[r_idx]
            roll_id = int(roll["id"])
            roll_code = str(roll["roll_code"])
            qty_str, ok_q = QInputDialog.getText(
                self, "Cut Length", f"Enter cut length ({roll['unit_code']}):", text="1.000"
            )
            if not ok_q:
                return
            qty_milli = to_milli(qty_str)

        line = CartLine(
            variant_id=vid,
            sku=str(v["sku"]),
            product_name=str(v["name_en"]),
            product_name_urdu=str(v["name_urdu"]),
            attribute_signature=str(v["attribute_signature"]),
            item_type=str(v["item_type"]),
            unit_id=int(v["base_unit_id"]),
            unit_code=str(v["unit_code"]),
            is_continuous=bool(v["is_continuous"]),
            decimal_places=int(v["decimal_places"]),
            roll_id=roll_id,
            roll_code=roll_code,
            qty_milli=qty_milli,
            unit_rate_paisa=price_res.effective_price_paisa,
            catalog_unit_rate_paisa=price_res.effective_price_paisa,
            min_price_paisa=price_res.min_price_paisa,
            enforce_min_price=bool(v["enforce_min_price"]),
            wac_cost_paisa=int(v["wac_cost_paisa"] or 0),
            tax_rate_bps=int(v.get("tax_rate_bps") or 0),
            tax_mode=str(v.get("tax_mode") or "EXCLUSIVE"),
        )
        policy = str(self.settings_service.get("pos.duplicate_scan_increment") or "INCREMENT_QTY")
        added = self.cart.add_or_increment_line(line, duplicate_policy=policy)
        line_idx = self.cart.lines.index(added)
        self.refresh_cart_display()

        stage = self.state_machine.on_item_added(line_idx, is_roll_fabric=(v["item_type"] == "ROLL_FABRIC"))
        self.focus_controller.apply_stage_focus(stage)

    def _on_cart_cell_changed(self, row: int, col: int) -> None:
        if self._suppress_table_signals or not (0 <= row < len(self.cart.lines)):
            return
        line = self.cart.lines[row]
        item = self.cart_table.item(row, col)
        if item is None:
            return
        raw = item.text().strip()
        try:
            if col == CartFocusController.COL_QTY:
                line.qty_milli = to_milli(raw)
                self.state_machine.active_line_index = row
                self.state_machine.stage = WorkflowStage.QTY
            elif col == CartFocusController.COL_PRICE:
                new_rate = pkr_to_paisa(raw)
                enforce_global = bool(self.settings_service.get("prod.enforce_min_price"))
                if (
                    enforce_global
                    and line.enforce_min_price
                    and line.min_price_paisa > 0
                    and new_rate < line.min_price_paisa
                    and not self.actor_ctx.has_permission("pos.override_price")
                ):
                    dlg = ManagerPinDialog(action_label=f"Price below minimum ({line.sku})", parent=self)
                    if dlg.exec() != QDialog.DialogCode.Accepted:
                        self.refresh_cart_display()
                        return
                    approver = self.auth_service.verify_manager_pin(
                        dlg.username, dlg.pin, required_permission="pos.override_price"
                    )
                    line.override_approver_id = approver.user_id
                line.unit_rate_paisa = new_rate
                line.price_override = new_rate != line.catalog_unit_rate_paisa
                self.state_machine.active_line_index = row
                self.state_machine.stage = WorkflowStage.UNIT_PRICE
            elif col == CartFocusController.COL_DISC:
                line.line_disc_mode = "FIXED"
                line.line_disc_value = pkr_to_paisa(raw or "0")
                self.state_machine.active_line_index = row
                self.state_machine.stage = WorkflowStage.LINE_DISC
            else:
                return
            self.refresh_cart_display()
            next_stage = self.state_machine.on_stage_enter_commit(valid=True)
            self.focus_controller.apply_stage_focus(next_stage)
        except Exception as exc:
            show_error_dialog(self, exc, title="Cart Edit Error")
            self.refresh_cart_display()

    def _remove_cart_row(self, row: int) -> None:
        self.cart.remove_line(row)
        self.refresh_cart_display()
        self._focus_search()

    def _on_order_discount_changed(self) -> None:
        self.cart.order_disc_mode = self.order_disc_mode.currentText()
        self.refresh_cart_display()

    def _on_order_discount_enter(self) -> None:
        try:
            raw = self.order_disc_input.text().strip() or "0"
            mode = self.order_disc_mode.currentText()
            self.cart.order_disc_mode = mode
            if mode == "PCT":
                self.cart.order_disc_value = int(Decimal(raw) * Decimal("100"))
            else:
                self.cart.order_disc_value = pkr_to_paisa(raw)
            self.refresh_cart_display()

            if self.last_calc.exceeds_max_discount_cap:
                QMessageBox.warning(self, "Discount Limit Exceeded", "Discount exceeds store maximum discount %.")
                return
            if self.last_calc.requires_discount_pin and not self.actor_ctx.has_permission("pos.approve_discount"):
                dlg = ManagerPinDialog(action_label="Approve Discount Above Cashier Cap", parent=self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                approver = self.auth_service.verify_manager_pin(
                    dlg.username, dlg.pin, required_permission="pos.approve_discount"
                )
                self.cart.discount_approver_id = approver.user_id
            if self.last_calc.requires_discount_reason:
                reason, ok = QInputDialog.getText(self, "Discount Reason", "Reason required for large discount:")
                if not ok or not reason.strip():
                    return
                self.cart.discount_reason = reason.strip()

            self.refresh_cart_display()
            self.state_machine.stage = WorkflowStage.ORDER_DISCOUNT
            next_stage = self.state_machine.on_stage_enter_commit(valid=True)
            self.focus_controller.apply_stage_focus(next_stage)
        except Exception as exc:
            show_error_dialog(self, exc, title="Discount Error")

    def refresh_cart_display(self) -> None:
        cashier_cap = Decimal(str(self.settings_service.get("disc.cashier_max_pct") or "5.0"))
        max_cap = Decimal(str(self.settings_service.get("disc.max_total_discount_pct") or "25.0"))
        reason_thresh = int(self.settings_service.get("disc.require_reason_above_paisa") or 500000)
        enforce_min = bool(self.settings_service.get("prod.enforce_min_price"))

        self.last_calc = CartCalculator.compute(
            self.cart,
            cashier_max_disc_pct=cashier_cap,
            max_total_disc_pct=max_cap,
            require_reason_above_paisa=reason_thresh,
            enforce_min_price_global=enforce_min,
        )

        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)

        self._suppress_table_signals = True
        try:
            self.cart_table.setRowCount(len(self.last_calc.lines))
            for idx, cl in enumerate(self.last_calc.lines):
                ln = cl.source
                title = f"{ln.product_name} ({ln.attribute_signature})" if ln.attribute_signature else ln.product_name
                if ln.roll_code:
                    title += f" [Roll {ln.roll_code}]"

                for c_idx, text, editable in (
                    (0, ln.sku, False),
                    (1, title, False),
                    (2, ln.unit_code, False),
                    (3, format_qty_milli(ln.qty_milli, decimal_places=ln.decimal_places, is_continuous=ln.is_continuous), True),
                    (4, str(int(paisa_to_decimal_pkr(ln.unit_rate_paisa))) if dec == 0 else str(paisa_to_decimal_pkr(ln.unit_rate_paisa)), True),
                    (5, str(int(paisa_to_decimal_pkr(cl.line_disc_paisa))) if dec == 0 else str(paisa_to_decimal_pkr(cl.line_disc_paisa)), True),
                    (6, format_money_pkr(cl.tax_paisa, symbol=sym, decimals=dec), False),
                    (7, format_money_pkr(cl.line_total_paisa, symbol=sym, decimals=dec), False),
                ):
                    it = QTableWidgetItem(text)
                    if not editable:
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.cart_table.setItem(idx, c_idx, it)

                del_btn = QPushButton("X")
                del_btn.clicked.connect(lambda _chk=False, r=idx: self._remove_cart_row(r))
                self.cart_table.setCellWidget(idx, 8, del_btn)
        finally:
            self._suppress_table_signals = False

        self.customer_lbl.setText(f"Customer: {self.cart.customer_name}")
        self.subtotal_lbl.setText(format_money_pkr(self.last_calc.subtotal_paisa, symbol=sym, decimals=dec))
        self.line_disc_lbl.setText(format_money_pkr(self.last_calc.line_disc_paisa, symbol=sym, decimals=dec))
        self.order_disc_val_lbl.setText(format_money_pkr(self.last_calc.order_disc_paisa, symbol=sym, decimals=dec))
        self.tax_lbl.setText(format_money_pkr(self.last_calc.tax_paisa, symbol=sym, decimals=dec))
        self.grand_total_lbl.setText(format_money_pkr(self.last_calc.grand_total_paisa, symbol=sym, decimals=dec))

        warnings: list[str] = []
        if self.last_calc.exceeds_max_discount_cap:
            warnings.append("Discount exceeds store maximum cap.")
        elif self.last_calc.requires_discount_pin:
            warnings.append("Manager PIN required for discount above cashier cap.")
        if self.last_calc.requires_min_price_pin:
            warnings.append("Manager PIN required for item below minimum selling price.")
        self.warning_lbl.setText("  ".join(warnings))

    def _on_tier_changed(self, tier: str) -> None:
        self.cart.price_tier = tier

    def _on_select_customer(self) -> None:
        if self.on_select_customer_requested is not None:
            res = self.on_select_customer_requested(self.cart)
            if res is not None:
                self.cart.customer_id, self.cart.customer_name, self.cart.price_list_id = res
                self.refresh_cart_display()

    def _on_hold_cart(self) -> None:
        if not self.cart.lines:
            return
        label, ok = QInputDialog.getText(self, "Hold Sale (F6)", "Reference label (e.g. phone/name):", text=self.cart.customer_name)
        if not ok:
            return
        try:
            res = self.hold_service.hold_cart(self.actor_ctx, self.cart, label=label)
            self.cart.clear()
            self.order_disc_input.setText("0")
            self.refresh_cart_display()
            self._focus_search()
            QMessageBox.information(self, "Sale Held", f"Cart parked under {res['hold_no']}.")
        except Exception as exc:
            show_error_dialog(self, exc, title="Hold Sale")

    def _on_resume_cart(self) -> None:
        try:
            rows = self.hold_service.list_held_carts(self.actor_ctx)
            if not rows:
                QMessageBox.information(self, "No Held Sales", "There are no active held carts.")
                return
            dlg = HeldCartsDialog(rows, parent=self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            if dlg.discard_hold_id is not None:
                self.hold_service.discard_held_cart(self.actor_ctx, hold_id=dlg.discard_hold_id)
                return
            if dlg.selected_hold_id is not None:
                self.cart = self.hold_service.resume_held_cart(self.actor_ctx, hold_id=dlg.selected_hold_id)
                self.tier_combo.setCurrentText(self.cart.price_tier)
                self.refresh_cart_display()
                self._focus_search()
        except Exception as exc:
            show_error_dialog(self, exc, title="Resume Sale")

    def _on_clear_cart(self) -> None:
        self.cart.clear()
        self.order_disc_input.setText("0")
        self.refresh_cart_display()
        self._focus_search()

    def _on_checkout(self) -> None:
        if not self.cart.lines:
            QMessageBox.information(self, "Empty Cart", "Scan or add at least one item before checkout.")
            return
        if self.on_checkout_requested is not None:
            completed = self.on_checkout_requested(self.cart, self.last_calc)
            if completed:
                self.cart.clear()
                self.order_disc_input.setText("0")
                self.refresh_cart_display()
                next_stage = self.state_machine.on_stage_enter_commit(valid=True)
                self.focus_controller.apply_stage_focus(next_stage)
        else:
            QMessageBox.information(
                self,
                "Checkout Preview",
                f"Grand Total: {self.grand_total_lbl.text()} (Checkout Engine wired in Part 6).",
            )
