"""SCR-17: Customers Directory, Price Lists, Credit Rules & Khata Receivables Master Screen."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QKeySequence, QShortcut, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError, ValidationError
from app.domain.money import format_money_pkr, paisa_to_decimal_pkr, pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.order_service import OrderService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class _CustomerDialog(QDialog):
    """Create or Edit complete customer master record including Urdu name, address, Price List, and Khata rules."""

    def __init__(
        self,
        *,
        price_lists: list[dict[str, Any]],
        default_credit_limit_paisa: int = 0,
        default_block_overdue: bool = True,
        customer: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.customer = customer
        self._is_edit = customer is not None
        self._is_walkin = bool(customer and int(customer.get("is_walkin") or 0) == 1)

        self.setWindowTitle(
            f"Edit Customer — {customer['name']}" if customer else "Add New Customer Account"
        )
        self.setModal(True)
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit(str(customer.get("name", "")) if customer else "")
        self.urdu_edit = QLineEdit(str(customer.get("urdu_name", "")) if customer else "")
        self.phone_edit = QLineEdit(str(customer.get("phone", "")) if customer else "")
        self.alt_phone_edit = QLineEdit(str(customer.get("alternate_phone", "")) if customer else "")
        self.address_edit = QLineEdit(str(customer.get("address", "")) if customer else "")
        self.city_edit = QLineEdit(str(customer.get("city", "")) if customer else "")

        self.price_list_combo = QComboBox()
        self.price_list_combo.addItem("Standard Pricing (None)", None)
        for pl in price_lists:
            self.price_list_combo.addItem(f"{pl['name']} (#{pl['id']})", int(pl["id"]))
        if customer and customer.get("price_list_id") is not None:
            target_pl = int(customer["price_list_id"])
            for i in range(self.price_list_combo.count()):
                if self.price_list_combo.itemData(i) == target_pl:
                    self.price_list_combo.setCurrentIndex(i)
                    break

        init_lim = int(customer.get("credit_limit_paisa", 0)) if customer else default_credit_limit_paisa
        self.limit_edit = QLineEdit(str(int(paisa_to_decimal_pkr(init_lim))))

        self.terms_spin = QSpinBox()
        self.terms_spin.setRange(0, 365)
        self.terms_spin.setValue(int(customer.get("payment_terms_days", 0)) if customer else 0)

        init_open = int(customer.get("opening_receivable_paisa", 0)) if customer else 0
        self.opening_edit = QLineEdit(str(int(paisa_to_decimal_pkr(init_open))))
        self.opening_edit.setEnabled(not self._is_edit)
        if self._is_edit:
            self.opening_edit.setToolTip("Opening receivable is locked after customer creation; post receipts in Khata Ledger.")

        self.block_overdue_chk = QCheckBox("Block credit sales when overdue invoices exist")
        self.block_overdue_chk.setChecked(
            bool(int(customer.get("block_overdue_credit", 1))) if customer else default_block_overdue
        )

        self.active_chk = QCheckBox("Account Active")
        self.active_chk.setChecked(bool(int(customer.get("is_active", 1))) if customer else True)
        self.active_chk.setEnabled(not self._is_walkin)

        form.addRow("Full Name*:", self.name_edit)
        form.addRow("Urdu Name:", self.urdu_edit)
        form.addRow("Phone:", self.phone_edit)
        form.addRow("Alternate Phone:", self.alt_phone_edit)
        form.addRow("Address:", self.address_edit)
        form.addRow("City:", self.city_edit)
        form.addRow("Price List Tier:", self.price_list_combo)
        form.addRow("Credit Limit (PKR):", self.limit_edit)
        form.addRow("Payment Terms (Days):", self.terms_spin)
        form.addRow("Opening Receivable (PKR):", self.opening_edit)
        form.addRow("", self.block_overdue_chk)
        if self._is_edit:
            form.addRow("", self.active_chk)
        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel (Esc)")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Save Customer")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)

    def _on_save(self) -> None:
        if not self.name_edit.text().strip():
            show_error_dialog(self, ValidationError("Customer Full Name is required."), title="Validation")
            self.name_edit.setFocus()
            return
        try:
            pkr_to_paisa(self.limit_edit.text().strip() or "0")
            if not self._is_edit:
                pkr_to_paisa(self.opening_edit.text().strip() or "0")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, ValidationError(f"Invalid PKR amount: {exc}"), title="Validation")
            return
        self.accept()


class CustomersScreen(QWidget):
    """SCR-17: Customers Master, Price Lists, Credit Limits & Khata Receivables summary."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        on_open_ledger: Callable[[int], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.on_open_ledger = on_open_ledger
        self._all_customers: list[dict[str, Any]] = []
        self._filtered_customers: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.reload()

    def refresh(self) -> None:
        self.reload()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _load_price_lists(self) -> list[dict[str, Any]]:
        with self.os.db.read_only() as conn:
            rows = conn.execute("SELECT id, name, priority FROM price_lists ORDER BY priority ASC, id ASC;").fetchall()
            return [dict(r) for r in rows]

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # KPI Strip
        self.kpi_lbl = QLabel("")
        self.kpi_lbl.setStyleSheet(
            "background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 6px; padding: 8px; font-weight: 600;"
        )
        root.addWidget(self.kpi_lbl)

        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search customer by name, Urdu name, phone, or city...")
        self.search_edit.textChanged.connect(lambda _t: self.reload())
        top.addWidget(self.search_edit, 2)

        self.only_due_chk = QCheckBox("With Khata Balance Only")
        self.only_due_chk.toggled.connect(lambda _b: self._apply_filters())
        top.addWidget(self.only_due_chk)

        self.show_inactive_chk = QCheckBox("Show Archived")
        self.show_inactive_chk.toggled.connect(lambda _b: self.reload())
        top.addWidget(self.show_inactive_chk)

        add_btn = QPushButton("Add Customer")
        add_btn.clicked.connect(self._on_add)
        edit_btn = QPushButton("Edit Selected")
        edit_btn.clicked.connect(self._on_edit)
        toggle_btn = QPushButton("Archive / Restore")
        toggle_btn.clicked.connect(self._on_toggle_active)
        top.addWidget(add_btn)
        top.addWidget(edit_btn)
        top.addWidget(toggle_btn)

        if self.on_open_ledger is not None:
            khata_btn = QPushButton("Open Khata Ledger ->")
            khata_btn.clicked.connect(self._on_open_selected_ledger)
            top.addWidget(khata_btn)

        refresh_btn = QPushButton("Refresh (F5)")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "ID",
            "Customer Name",
            "Phone",
            "City",
            "Price List",
            "Terms (d)",
            "Credit Limit",
            "Khata Due",
            "Status",
        ])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3, 4, 5, 6, 7, 8):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.table.itemDoubleClicked.connect(lambda _it: self._on_edit())
        root.addWidget(self.table, 1)

        QShortcut(QKeySequence("F5"), self, activated=self.reload)

    def reload(self) -> None:
        active_only = not self.show_inactive_chk.isChecked()
        q = self.search_edit.text().strip()
        # Query directly for matching name/urdu_name/phone/city cleanly via order_service + urdu fallback
        self._all_customers = self.os.list_customers(self.actor_ctx, query=q, active_only=active_only)
        self._pl_map = {int(p["id"]): str(p["name"]) for p in self._load_price_lists()}
        self._apply_filters()

    def _apply_filters(self) -> None:
        only_due = self.only_due_chk.isChecked()
        if only_due:
            self._filtered_customers = [
                c for c in self._all_customers if int(c.get("receivable_paisa") or 0) > 0
            ]
        else:
            self._filtered_customers = list(self._all_customers)

        total_rec = sum(int(c.get("receivable_paisa") or 0) for c in self._all_customers)
        over_lim = sum(
            1
            for c in self._all_customers
            if int(c.get("is_walkin") or 0) == 0
            and int(c.get("credit_limit_paisa") or 0) > 0
            and int(c.get("receivable_paisa") or 0) >= int(c.get("credit_limit_paisa") or 0)
        )
        self.kpi_lbl.setText(
            f"Customers Loaded: {len(self._all_customers)}  |  Showing: {len(self._filtered_customers)}  |  "
            f"Total Khata Receivable: {self._fmt(total_rec)}  |  At/Over Credit Limit: {over_lim}"
        )

        self.table.setRowCount(len(self._filtered_customers))
        for idx, c in enumerate(self._filtered_customers):
            rec = int(c.get("receivable_paisa") or 0)
            lim = int(c.get("credit_limit_paisa") or 0)
            disp_name = str(c["name"])
            if c.get("urdu_name"):
                disp_name += f" ({c['urdu_name']})"
            if int(c.get("is_walkin") or 0) == 1:
                disp_name += " [Walk-In]"

            self.table.setItem(idx, 0, QTableWidgetItem(str(c["id"])))
            self.table.setItem(idx, 1, QTableWidgetItem(disp_name))
            self.table.setItem(idx, 2, QTableWidgetItem(str(c.get("phone") or "")))
            self.table.setItem(idx, 3, QTableWidgetItem(str(c.get("city") or "")))
            pl_id = c.get("price_list_id")
            self.table.setItem(idx, 4, QTableWidgetItem(self._pl_map.get(int(pl_id), f"PL #{pl_id}") if pl_id else "-"))
            self.table.setItem(idx, 5, QTableWidgetItem(str(c.get("payment_terms_days") or 0)))

            lim_it = QTableWidgetItem(self._fmt(lim))
            lim_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(idx, 6, lim_it)

            rec_it = QTableWidgetItem(self._fmt(rec))
            rec_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if rec > 0 and lim > 0 and rec >= lim:
                rec_it.setForeground(QColor("#B91C1C"))
            elif rec > 0:
                rec_it.setForeground(QColor("#B45309"))
            self.table.setItem(idx, 7, rec_it)

            active = int(c.get("is_active") or 1) == 1
            st_it = QTableWidgetItem("ACTIVE" if active else "ARCHIVED")
            st_it.setForeground(QColor("#15803D") if active else QColor("#64748B"))
            self.table.setItem(idx, 8, st_it)

    def _current_customer(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered_customers):
            return self._filtered_customers[row]
        return None

    def _on_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if not (0 <= row < len(self._filtered_customers)):
            return
        c = self._filtered_customers[row]
        menu = QMenu(self)
        act_edit = QAction("Edit Customer Details...", self)
        act_edit.triggered.connect(self._on_edit)
        menu.addAction(act_edit)

        if self.on_open_ledger is not None and int(c.get("is_walkin") or 0) == 0:
            act_k = QAction("Open Khata Ledger & Payments ->", self)
            act_k.triggered.connect(self._on_open_selected_ledger)
            menu.addAction(act_k)

        if int(c.get("is_walkin") or 0) == 0:
            is_act = int(c.get("is_active") or 1) == 1
            act_arch = QAction("Archive Customer" if is_act else "Restore Customer", self)
            act_arch.triggered.connect(self._on_toggle_active)
            menu.addSeparator()
            menu.addAction(act_arch)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_open_selected_ledger(self) -> None:
        c = self._current_customer()
        if c is None or self.on_open_ledger is None:
            return
        if int(c.get("is_walkin") or 0) == 1:
            QMessageBox.information(self, "Walk-In Account", "Khata Ledger applies to named customer accounts only.")
            return
        self.on_open_ledger(int(c["id"]))

    def _on_add(self) -> None:
        pls = self._load_price_lists()
        def_lim = int(self.settings_service.get("cust.default_credit_limit_paisa") or 0)
        def_blk = bool(self.settings_service.get("cust.block_overdue_credit_sales"))
        dlg = _CustomerDialog(
            price_lists=pls,
            default_credit_limit_paisa=def_lim,
            default_block_overdue=def_blk,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.os.create_customer(
                self.actor_ctx,
                name=dlg.name_edit.text().strip(),
                urdu_name=dlg.urdu_edit.text().strip(),
                phone=dlg.phone_edit.text().strip(),
                alternate_phone=dlg.alt_phone_edit.text().strip(),
                address=dlg.address_edit.text().strip(),
                city=dlg.city_edit.text().strip(),
                price_list_id=dlg.price_list_combo.currentData(),
                credit_limit_paisa=pkr_to_paisa(dlg.limit_edit.text().strip() or "0"),
                payment_terms_days=dlg.terms_spin.value(),
                opening_receivable_paisa=pkr_to_paisa(dlg.opening_edit.text().strip() or "0"),
                block_overdue_credit=dlg.block_overdue_chk.isChecked(),
            )
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Add Customer Failed")

    def _on_edit(self) -> None:
        c = self._current_customer()
        if c is None:
            return
        pls = self._load_price_lists()
        dlg = _CustomerDialog(price_lists=pls, customer=c, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.os.update_customer(
                self.actor_ctx,
                int(c["id"]),
                name=dlg.name_edit.text().strip(),
                urdu_name=dlg.urdu_edit.text().strip(),
                phone=dlg.phone_edit.text().strip(),
                alternate_phone=dlg.alt_phone_edit.text().strip(),
                address=dlg.address_edit.text().strip(),
                city=dlg.city_edit.text().strip(),
                price_list_id=dlg.price_list_combo.currentData(),
                credit_limit_paisa=pkr_to_paisa(dlg.limit_edit.text().strip() or "0"),
                payment_terms_days=dlg.terms_spin.value(),
                block_overdue_credit=dlg.block_overdue_chk.isChecked(),
                is_active=dlg.active_chk.isChecked(),
            )
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Update Customer Failed")

    def _on_toggle_active(self) -> None:
        c = self._current_customer()
        if c is None:
            return
        if int(c.get("is_walkin") or 0) == 1:
            QMessageBox.warning(self, "Protected Account", "Built-in Walk-In Customer cannot be archived.")
            return
        currently_active = int(c.get("is_active") or 1) == 1
        rec = int(c.get("receivable_paisa") or 0)
        if currently_active and rec > 0:
            ans = QMessageBox.question(
                self,
                "Customer Has Open Balance",
                f"{c['name']} still owes {self._fmt(rec)} in Khata.\nArchive account anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        try:
            self.os.update_customer(
                self.actor_ctx,
                int(c["id"]),
                name=str(c["name"]),
                urdu_name=str(c.get("urdu_name") or ""),
                phone=str(c.get("phone") or ""),
                alternate_phone=str(c.get("alternate_phone") or ""),
                address=str(c.get("address") or ""),
                city=str(c.get("city") or ""),
                price_list_id=int(c["price_list_id"]) if c.get("price_list_id") is not None else None,
                credit_limit_paisa=int(c.get("credit_limit_paisa") or 0),
                payment_terms_days=int(c.get("payment_terms_days") or 0),
                block_overdue_credit=bool(int(c.get("block_overdue_credit") or 1)),
                is_active=not currently_active,
            )
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Customer Status Update Failed")
