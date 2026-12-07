"""Multi-Tender Checkout & Payment Split Dialog (S11) with Store Credit, Khata, Shift Guard, & Safe Receipt Print."""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError, PaymentError, ValidationError
from app.domain.cart import CartCalculation, CartCalculator, CartState
from app.domain.money import format_money_pkr, paisa_to_decimal_pkr, pkr_to_paisa
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.services.auth_service import AuthService, SecurityContext
from app.services.sales_service import CheckoutResult, SalesService, TenderInput
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.keyboard_workflow import AutoSelectEventFilter
from app.ui.pin_dialog import ManagerPinDialog
from app.ui.printer_manager_dialog import PrintPreviewDialog
from app.ui.theme import danger_button_style, primary_button_style, secondary_button_style, success_button_style


class CheckoutDialog(QDialog):
    """S11: Atomic Multi-Tender Checkout Dialog with cash quick-tender, store credit, Khata, and receipt dispatch."""

    def __init__(
        self,
        *,
        sales_service: SalesService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        cart: CartState,
        calc: CartCalculation | None = None,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.sales_service = sales_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.cart = cart
        self.print_manager = print_manager
        self.calc = calc or CartCalculator.compute(
            cart,
            cashier_max_disc_pct=Decimal(str(self.settings_service.get("disc.cashier_max_pct") or "5.0")),
            max_total_disc_pct=Decimal(str(self.settings_service.get("disc.max_total_discount_pct") or "25.0")),
            require_reason_above_paisa=int(self.settings_service.get("disc.require_reason_above_paisa") or 500000),
            enforce_min_price_global=bool(self.settings_service.get("prod.enforce_min_price")),
        )
        self.idempotency_key = str(uuid.uuid4())
        self.checkout_result: CheckoutResult | None = None
        self.print_dispatch_result: PrintDispatchResult | None = None
        self.print_warning: str | None = None
        self._auto_select_filter = AutoSelectEventFilter(parent=self)

        self._currency_symbol = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        self._currency_decimals = int(self.settings_service.get("reg.currency_decimals") or 0)
        self._require_ref = bool(self.settings_service.get("pay.require_ref_for_bank_wallet"))
        self._allow_walkin_credit = bool(self.settings_service.get("cust.allow_walkin_credit"))
        self._preview_before_print = bool(self.settings_service.get("print.preview_before_print"))
        self._auto_print_default = self.print_manager is not None
        self._payment_methods: list[dict[str, Any]] = []
        self._customer_info: dict[str, Any] = {}
        self._store_credit_avail_paisa = 0
        self._khata_receivable_paisa = 0
        self._open_shift: dict[str, Any] | None = None

        self._tenders: list[TenderInput] = []

        self.setWindowTitle("Checkout & Payment Tenders (S11)")
        self.setModal(True)
        self.setMinimumSize(820, 620)

        self._load_context()
        self._build_ui()
        self._seed_initial_tender()
        self._refresh_totals()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=self._currency_symbol,
            decimals=self._currency_decimals,
        )

    def _load_context(self) -> None:
        with self.sales_service.db.read_only() as conn:
            methods = self.sales_service.repo.list_payment_methods(conn, active_only=True)
            order_setting = self.settings_service.get("pay.tender_order") or []
            order_map = {str(code).upper(): idx for idx, code in enumerate(order_setting)}
            methods.sort(key=lambda m: (order_map.get(str(m["code"]).upper(), 999), int(m["id"])))
            self._payment_methods = methods

            cid = self.cart.customer_id or 1
            self._customer_info = self.sales_service.repo.get_customer(conn, cid)
            if int(self._customer_info["is_walkin"]) == 0:
                self._store_credit_avail_paisa = self.sales_service.repo.get_available_store_credit_paisa(conn, cid)
                self._khata_receivable_paisa = self.sales_service.repo.get_customer_receivable_paisa(conn, cid)

            self._open_shift = self.sales_service.repo.get_open_shift_for_workstation(
                conn, self.sales_service.workstation.workstation_id
            )

    def _has_method(self, method_code: str) -> bool:
        target = method_code.upper()
        return any(str(pm.get("code", "")).upper() == target for pm in self._payment_methods)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Summary Header Card
        summary_box = QGroupBox("Bill Summary")
        summary_layout = QHBoxLayout(summary_box)

        is_walkin = int(self._customer_info.get("is_walkin", 1)) == 1
        left_form = QFormLayout()
        left_form.addRow(
            "Customer:",
            QLabel(f"{self._customer_info.get('name', 'Walk-In Customer')} ({self.cart.price_tier})"),
        )
        left_form.addRow("Lines:", QLabel(str(len(self.calc.lines))))
        if not is_walkin:
            limit_p = int(self._customer_info.get("credit_limit_paisa") or 0)
            left_form.addRow(
                "Khata Due / Limit:",
                QLabel(f"{self._fmt(self._khata_receivable_paisa)} / {self._fmt(limit_p)}"),
            )
            left_form.addRow("Store Credit Avail:", QLabel(self._fmt(self._store_credit_avail_paisa)))
        summary_layout.addLayout(left_form, 1)

        right_form = QFormLayout()
        right_form.addRow("Subtotal:", QLabel(self._fmt(self.calc.subtotal_paisa)))
        right_form.addRow("Discounts:", QLabel(self._fmt(self.calc.line_disc_paisa + self.calc.order_disc_paisa)))
        right_form.addRow("Tax:", QLabel(self._fmt(self.calc.tax_paisa)))
        self.grand_total_lbl = QLabel(self._fmt(self.calc.grand_total_paisa))
        self.grand_total_lbl.setStyleSheet("font-size: 20px; font-weight: 700; color: #0F172A;")
        right_form.addRow("GRAND TOTAL:", self.grand_total_lbl)
        summary_layout.addLayout(right_form, 1)

        root.addWidget(summary_box)

        # Quick Cash / Tender Entry Row
        entry_box = QGroupBox("Add / Update Tender")
        entry_vbox = QVBoxLayout(entry_box)

        entry_row = QHBoxLayout()
        self.method_combo = QComboBox()
        for pm in self._payment_methods:
            self.method_combo.addItem(f"{pm['name']} ({pm['code']})", pm)
        self.method_combo.currentIndexChanged.connect(self._on_method_changed)
        entry_row.addWidget(self.method_combo, 2)

        self.amount_edit = QLineEdit()
        self.amount_edit.setPlaceholderText("Amount (PKR)")
        self.amount_edit.installEventFilter(self._auto_select_filter)
        self.amount_edit.returnPressed.connect(self._on_amount_enter)
        entry_row.addWidget(self.amount_edit, 1)

        self.ref_edit = QLineEdit()
        self.ref_edit.setPlaceholderText("Reference / Txn ID (if required)")
        self.ref_edit.installEventFilter(self._auto_select_filter)
        self.ref_edit.returnPressed.connect(self._on_add_tender)
        entry_row.addWidget(self.ref_edit, 2)

        self.add_tender_btn = QPushButton("Add Tender")
        self.add_tender_btn.setStyleSheet(primary_button_style())
        self.add_tender_btn.clicked.connect(self._on_add_tender)
        entry_row.addWidget(self.add_tender_btn)
        entry_vbox.addLayout(entry_row)

        quick_row = QHBoxLayout()
        quick_row.addWidget(QLabel("Quick Cash:"))
        exact_btn = QPushButton(f"Exact ({self._fmt(self.calc.grand_total_paisa)})")
        exact_btn.setStyleSheet(secondary_button_style())
        exact_btn.clicked.connect(lambda: self._apply_quick_cash(self.calc.grand_total_paisa))
        quick_row.addWidget(exact_btn)
        for pkr_note in (500, 1000, 2000, 5000, 10000):
            note_btn = QPushButton(f"Rs. {pkr_note:,}")
            note_btn.setStyleSheet(secondary_button_style())
            note_btn.clicked.connect(lambda _c=False, p=pkr_note * 100: self._apply_quick_cash(p))
            quick_row.addWidget(note_btn)

        # 1-Click Store Credit button
        self.use_credit_btn = QPushButton("Use Store Credit")
        self.use_credit_btn.setStyleSheet(secondary_button_style())
        self.use_credit_btn.clicked.connect(self._apply_store_credit_remainder)
        can_sc = (not is_walkin) and self._store_credit_avail_paisa > 0 and self._has_method("STORE_CREDIT")
        self.use_credit_btn.setEnabled(can_sc)
        if can_sc:
            self.use_credit_btn.setToolTip(f"Apply up to {self._fmt(self._store_credit_avail_paisa)} active store credit")
        quick_row.addWidget(self.use_credit_btn)

        # 1-Click Remainder to Khata button
        self.khata_btn = QPushButton("Remainder to Khata")
        self.khata_btn.setStyleSheet(secondary_button_style())
        self.khata_btn.clicked.connect(self._apply_khata_remainder)
        can_khata = (
            ((not is_walkin) or self._allow_walkin_credit)
            and self.actor_ctx.has_permission("pos.credit_sale")
            and self._has_method("CUSTOMER_CREDIT")
        )
        self.khata_btn.setEnabled(can_khata)
        if not can_khata:
            if is_walkin and not self._allow_walkin_credit:
                self.khata_btn.setToolTip("Select a named customer first for Khata credit sale.")
            elif not self.actor_ctx.has_permission("pos.credit_sale"):
                self.khata_btn.setToolTip("Requires pos.credit_sale permission.")
        quick_row.addWidget(self.khata_btn)

        quick_row.addStretch(1)
        entry_vbox.addLayout(quick_row)

        root.addWidget(entry_box)

        # Split Tenders Table
        self.tenders_table = QTableWidget(0, 4)
        self.tenders_table.setHorizontalHeaderLabels(["Payment Method", "Code", "Amount", "Reference No"])
        hdr = self.tenders_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tenders_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tenders_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tenders_table.itemDoubleClicked.connect(lambda _it: self._on_remove_selected())
        root.addWidget(self.tenders_table, 1)

        table_actions = QHBoxLayout()
        self.remove_btn = QPushButton("Remove Selected Tender (Del)")
        self.remove_btn.setStyleSheet(secondary_button_style())
        self.remove_btn.clicked.connect(self._on_remove_selected)
        table_actions.addWidget(self.remove_btn)
        self.clear_tenders_btn = QPushButton("Clear All")
        self.clear_tenders_btn.setStyleSheet(danger_button_style())
        self.clear_tenders_btn.clicked.connect(self._on_clear_tenders)
        table_actions.addWidget(self.clear_tenders_btn)
        table_actions.addStretch(1)

        self.preview_print_chk = QCheckBox("Preview Receipt First")
        self.preview_print_chk.setChecked(self._preview_before_print)
        self.preview_print_chk.setEnabled(self.print_manager is not None)
        table_actions.addWidget(self.preview_print_chk)

        self.auto_print_chk = QCheckBox("Print Receipt after Posting")
        self.auto_print_chk.setChecked(self._auto_print_default)
        self.auto_print_chk.setEnabled(self.print_manager is not None)
        if self.print_manager is None:
            self.auto_print_chk.setToolTip("Receipt printing handled by workstation shell.")
        table_actions.addWidget(self.auto_print_chk)
        root.addLayout(table_actions)

        # Live Balance / Change Bar
        status_row = QHBoxLayout()
        self.tendered_lbl = QLabel("Tendered: Rs. 0")
        self.balance_lbl = QLabel("Balance Due: Rs. 0")
        self.change_lbl = QLabel("Change Due: Rs. 0")
        self.balance_lbl.setStyleSheet("font-weight: 700; color: #B91C1C;")
        self.change_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #15803D;")
        status_row.addWidget(self.tendered_lbl)
        status_row.addSpacing(24)
        status_row.addWidget(self.balance_lbl)
        status_row.addSpacing(24)
        status_row.addWidget(self.change_lbl)
        status_row.addStretch(1)
        root.addLayout(status_row)

        # Action Footer
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.cancel_btn = QPushButton("Cancel (Esc)")
        self.cancel_btn.setStyleSheet(secondary_button_style() + "QPushButton { min-height: 40px; padding: 7px 18px; }")
        self.cancel_btn.clicked.connect(self.reject)
        self.confirm_btn = QPushButton("Complete Sale & Post Invoice (F10)")
        self.confirm_btn.setDefault(True)
        self.confirm_btn.setStyleSheet(success_button_style() + "QPushButton { font-weight: 700; font-size: 14px; min-height: 40px; padding: 8px 24px; }")
        self.confirm_btn.clicked.connect(self._on_confirm)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.confirm_btn)
        root.addLayout(footer)

        QShortcut(QKeySequence("F10"), self, activated=self._on_confirm)
        QShortcut(QKeySequence("Escape"), self, activated=self.reject)
        QShortcut(QKeySequence("Delete"), self.tenders_table, activated=self._on_remove_selected)

    def _select_method_by_code(self, code: str) -> None:
        target = code.upper()
        for i in range(self.method_combo.count()):
            pm = self.method_combo.itemData(i) or {}
            if str(pm.get("code", "")).upper() == target:
                self.method_combo.setCurrentIndex(i)
                break

    def _seed_initial_tender(self) -> None:
        """Default fast-checkout amount pre-filled cleanly in amount box (auto-selected on focus)."""
        self._select_method_by_code("CASH")
        if self.calc.grand_total_paisa > 0:
            dec = paisa_to_decimal_pkr(self.calc.grand_total_paisa)
            text = str(int(dec)) if self._currency_decimals == 0 and dec == dec.to_integral_value() else f"{dec:.2f}"
            self.amount_edit.setText(text)
            self.amount_edit.setFocus()
            self.amount_edit.selectAll()
        self._on_method_changed()

    def _on_method_changed(self) -> None:
        pm = self.method_combo.currentData() or {}
        req = self._require_ref and int(pm.get("requires_reference", 0)) == 1
        self.ref_edit.setEnabled(str(pm.get("code", "")).upper() not in ("CASH", "STORE_CREDIT", "CUSTOMER_CREDIT"))
        self.ref_edit.setPlaceholderText("Reference No (REQUIRED)" if req else "Reference No (optional)")

    def _remaining_due_paisa(self) -> int:
        return max(0, self.calc.grand_total_paisa - sum(t.amount_paisa for t in self._tenders))

    def _apply_quick_cash(self, amount_paisa: int) -> None:
        self._select_method_by_code("CASH")
        self._tenders = [t for t in self._tenders if t.method_code != "CASH"]
        if amount_paisa > 0:
            self._tenders.append(TenderInput(method_code="CASH", amount_paisa=amount_paisa, reference_no=""))
        self.amount_edit.setText(str(paisa_to_decimal_pkr(amount_paisa)))
        self._refresh_totals()

    def _apply_store_credit_remainder(self) -> None:
        due = self._remaining_due_paisa()
        already_sc = sum(t.amount_paisa for t in self._tenders if t.method_code == "STORE_CREDIT")
        avail_left = max(0, self._store_credit_avail_paisa - already_sc)
        take = min(due, avail_left)
        if take <= 0:
            QMessageBox.information(self, "Store Credit", "No remaining due or active store credit left to apply.")
            return
        self._select_method_by_code("STORE_CREDIT")
        self._tenders.append(TenderInput(method_code="STORE_CREDIT", amount_paisa=take, reference_no=""))
        self._refresh_totals()
        rem = self._remaining_due_paisa()
        self.amount_edit.setText(str(paisa_to_decimal_pkr(rem)) if rem > 0 else "0")

    def _apply_khata_remainder(self) -> None:
        rem = self._remaining_due_paisa()
        if rem <= 0:
            QMessageBox.information(self, "Khata Credit", "Bill is already fully covered by entered tenders.")
            return
        self._select_method_by_code("CUSTOMER_CREDIT")
        self._tenders = [t for t in self._tenders if t.method_code != "CUSTOMER_CREDIT"]
        # Recompute due after stripping old Khata row
        rem = self._remaining_due_paisa()
        if rem > 0:
            self._tenders.append(TenderInput(method_code="CUSTOMER_CREDIT", amount_paisa=rem, reference_no=""))
        self._refresh_totals()
        self.amount_edit.setText("0")

    def _parse_amount_input(self) -> int:
        raw = self.amount_edit.text().strip()
        if not raw:
            raise ValidationError("Enter a tender amount.")
        paisa = pkr_to_paisa(raw)
        if paisa <= 0:
            raise ValidationError("Tender amount must be greater than zero.")
        return paisa

    def _on_amount_enter(self) -> None:
        """Fast single-tender keyboard path: if no split tenders added yet and amount covers total, add & post."""
        if not self._tenders:
            try:
                amt = self._parse_amount_input()
                pm = self.method_combo.currentData() or {}
                code = str(pm.get("code", "CASH")).upper()
                ref = self.ref_edit.text().strip()
                if self._require_ref and int(pm.get("requires_reference", 0)) == 1 and not ref:
                    self.ref_edit.setFocus()
                    return
                self._tenders.append(TenderInput(method_code=code, amount_paisa=amt, reference_no=ref))
                self._refresh_totals()
                if amt >= self.calc.grand_total_paisa:
                    self._on_confirm()
                else:
                    rem = max(0, self.calc.grand_total_paisa - amt)
                    self.amount_edit.setText(str(paisa_to_decimal_pkr(rem)))
                    self.amount_edit.selectAll()
            except BedsheetPOSError as exc:
                show_error_dialog(self, exc, title="Tender Entry")
        else:
            self._on_add_tender()

    def _on_add_tender(self) -> None:
        try:
            amt = self._parse_amount_input()
            pm = self.method_combo.currentData() or {}
            code = str(pm.get("code", "")).upper()
            ref = self.ref_edit.text().strip()
            if self._require_ref and int(pm.get("requires_reference", 0)) == 1 and not ref:
                raise PaymentError(f"Transaction reference number is required for {pm.get('name', code)}.")
            self._tenders.append(TenderInput(method_code=code, amount_paisa=amt, reference_no=ref))
            self._refresh_totals()
            self.ref_edit.clear()
            rem = self._remaining_due_paisa()
            self.amount_edit.setText(str(paisa_to_decimal_pkr(rem)) if rem > 0 else "0")
            self.amount_edit.setFocus()
            self.amount_edit.selectAll()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Invalid Tender")

    def _on_remove_selected(self) -> None:
        row = self.tenders_table.currentRow()
        if 0 <= row < len(self._tenders):
            del self._tenders[row]
            self._refresh_totals()
            rem = self._remaining_due_paisa()
            self.amount_edit.setText(str(paisa_to_decimal_pkr(rem)) if rem > 0 else "0")

    def _on_clear_tenders(self) -> None:
        self._tenders.clear()
        self._refresh_totals()
        self._seed_initial_tender()

    def _refresh_totals(self) -> None:
        pm_names = {str(m["code"]).upper(): str(m["name"]) for m in self._payment_methods}
        self.tenders_table.setRowCount(len(self._tenders))
        for idx, t in enumerate(self._tenders):
            self.tenders_table.setItem(idx, 0, QTableWidgetItem(pm_names.get(t.method_code, t.method_code)))
            self.tenders_table.setItem(idx, 1, QTableWidgetItem(t.method_code))
            amt_item = QTableWidgetItem(self._fmt(t.amount_paisa))
            amt_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tenders_table.setItem(idx, 2, amt_item)
            self.tenders_table.setItem(idx, 3, QTableWidgetItem(t.reference_no))

        tendered = sum(t.amount_paisa for t in self._tenders)
        due = max(0, self.calc.grand_total_paisa - tendered)
        change = max(0, tendered - self.calc.grand_total_paisa)
        self.tendered_lbl.setText(f"Tendered: {self._fmt(tendered)}")
        self.balance_lbl.setText(f"Balance Due: {self._fmt(due)}")
        self.change_lbl.setText(f"Change Due: {self._fmt(change)}")

    def _gather_pin_creds(self, action_label: str, permission: str) -> tuple[str, str] | None:
        dlg = ManagerPinDialog(
            self.auth_service,
            action_label=action_label,
            required_permission=permission,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.approver_ctx is not None:
            return (dlg.username_edit.text().strip(), dlg.pin_edit.text().strip())
        return None

    def _dispatch_receipt_offline_safe(self, result: CheckoutResult) -> None:
        """Dispatch POS receipt (or true preview) if print_manager was supplied; never roll back committed sales."""
        if self.print_manager is None or not self.auto_print_chk.isChecked():
            return

        def _do_physical_print() -> None:
            try:
                dispatch_res = self.print_manager.print_document(
                    self.actor_ctx,
                    document_type="POS_RECEIPT",
                    source_type="SALE",
                    source_id=result.sale_id,
                    async_dispatch=False,
                )
                if isinstance(dispatch_res, PrintDispatchResult):
                    self.print_dispatch_result = dispatch_res
                    if dispatch_res.status == "FAILED":
                        self.print_warning = dispatch_res.error_code or "Printer dispatch failed."
            except Exception as exc:  # noqa: BLE001
                self.print_warning = str(exc)

        if self.preview_print_chk.isChecked():
            try:
                _, preview = self.print_manager.preview_document(
                    document_type="POS_RECEIPT",
                    source_type="SALE",
                    source_id=result.sale_id,
                )
                PrintPreviewDialog(preview, on_print_callback=_do_physical_print, parent=self).exec()
            except Exception as pexc:  # noqa: BLE001
                self.print_warning = str(pexc)
        else:
            _do_physical_print()

        if self.print_warning:
            # Non-blocking graceful printer offline handling: recorded in self.print_warning
            # and surfaced smoothly on POS screen without blocking counter flow
            pass

    def _on_confirm(self) -> None:
        tenders_to_post = list(self._tenders)
        if not tenders_to_post and self.calc.grand_total_paisa > 0:
            try:
                amt = self._parse_amount_input()
                pm = self.method_combo.currentData() or {}
                tenders_to_post.append(
                    TenderInput(
                        method_code=str(pm.get("code", "CASH")).upper(),
                        amount_paisa=amt,
                        reference_no=self.ref_edit.text().strip(),
                    )
                )
            except BedsheetPOSError as exc:
                show_error_dialog(self, exc, title="Payment Required")
                return

        override_creds: tuple[str, str] | None = None
        discount_creds: tuple[str, str] | None = None
        credit_creds: tuple[str, str] | None = None

        if self.calc.requires_min_price_pin and not self.actor_ctx.has_permission("pos.override_price"):
            override_creds = self._gather_pin_creds("Selling below Minimum Price", "pos.override_price")
            if override_creds is None:
                return

        if self.calc.requires_discount_pin and not self.actor_ctx.has_permission("pos.approve_discount"):
            discount_creds = self._gather_pin_creds("Discount exceeding Cashier Cap", "pos.approve_discount")
            if discount_creds is None:
                return

        try:
            self.checkout_result = self.sales_service.checkout(
                self.actor_ctx,
                self.cart,
                tenders_to_post,
                idempotency_key=self.idempotency_key,
                override_pin_creds=override_creds,
                discount_pin_creds=discount_creds,
                credit_override_pin_creds=credit_creds,
            )
            self._dispatch_receipt_offline_safe(self.checkout_result)
            self.accept()
        except PaymentError as exc:
            msg = str(exc).lower()
            if "credit" in msg and ("exceed" in msg or "overdue" in msg):
                credit_creds = self._gather_pin_creds(
                    "Override Customer Credit Limit / Overdue Hold",
                    "customers.override_credit_limit",
                )
                if credit_creds is None:
                    return
                try:
                    self.checkout_result = self.sales_service.checkout(
                        self.actor_ctx,
                        self.cart,
                        tenders_to_post,
                        idempotency_key=self.idempotency_key,
                        override_pin_creds=override_creds,
                        discount_pin_creds=discount_creds,
                        credit_override_pin_creds=credit_creds,
                    )
                    self._dispatch_receipt_offline_safe(self.checkout_result)
                    self.accept()
                    return
                except BedsheetPOSError as retry_exc:
                    show_error_dialog(self, retry_exc, title="Checkout Failed")
                    return
            show_error_dialog(self, exc, title="Payment Error")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Checkout Failed")
