"""SCR-16: Suppliers Master & Khata Payable Accounts Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QComboBox,
)

from app.config.errors import BedsheetPOSError
from app.domain.money import format_money_pkr, pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.purchase_service import PurchaseService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class _SupplierFormDialog(QDialog):
    def __init__(self, *, supplier: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Supplier" if supplier else "Add Supplier")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(str(supplier.get("name", "")) if supplier else "")
        self.contact_edit = QLineEdit(str(supplier.get("contact_person", "")) if supplier else "")
        self.phone_edit = QLineEdit(str(supplier.get("phone", "")) if supplier else "")
        self.addr_edit = QLineEdit(str(supplier.get("address", "")) if supplier else "")
        self.ntn_edit = QLineEdit(str(supplier.get("ntn_number", "")) if supplier else "")
        self.terms_spin = QSpinBox()
        self.terms_spin.setRange(0, 365)
        self.terms_spin.setValue(int(supplier.get("payment_terms_days", 0)) if supplier else 0)
        self.opening_edit = QLineEdit("0")
        self.opening_edit.setEnabled(supplier is None)

        form.addRow("Supplier / Mill Name*:", self.name_edit)
        form.addRow("Contact Person:", self.contact_edit)
        form.addRow("Phone:", self.phone_edit)
        form.addRow("Address:", self.addr_edit)
        form.addRow("NTN:", self.ntn_edit)
        form.addRow("Payment Terms (Days):", self.terms_spin)
        form.addRow("Opening Payable (PKR):", self.opening_edit)
        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Supplier")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)


class SuppliersScreen(QWidget):
    """SCR-16: Suppliers directory, Khata payables, and direct supplier payments."""

    def __init__(
        self,
        *,
        purchase_service: PurchaseService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ps = purchase_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._suppliers: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search supplier by name, contact, or phone...")
        self.search_edit.textChanged.connect(lambda _t: self.reload())
        top.addWidget(self.search_edit, 1)

        add_btn = QPushButton("Add Supplier")
        add_btn.clicked.connect(self._on_add)
        edit_btn = QPushButton("Edit Selected")
        edit_btn.clicked.connect(self._on_edit)
        pay_btn = QPushButton("Record Payment")
        pay_btn.clicked.connect(self._on_pay)
        top.addWidget(add_btn)
        top.addWidget(edit_btn)
        top.addWidget(pay_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["ID", "Supplier Name", "Contact", "Phone", "Terms", "Payable Balance"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._suppliers = self.ps.list_suppliers(self.actor_ctx, query=self.search_edit.text(), active_only=True)
        self.table.setRowCount(len(self._suppliers))
        for idx, s in enumerate(self._suppliers):
            self.table.setItem(idx, 0, QTableWidgetItem(str(s["id"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(s["name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(s["contact_person"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(s["phone"])))
            self.table.setItem(idx, 4, QTableWidgetItem(f"{s['payment_terms_days']}d"))
            self.table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(s.get("payable_paisa") or 0))))

    def _on_add(self) -> None:
        dlg = _SupplierFormDialog(parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ps.create_supplier(
                self.actor_ctx,
                name=dlg.name_edit.text(),
                contact_person=dlg.contact_edit.text(),
                phone=dlg.phone_edit.text(),
                address=dlg.addr_edit.text(),
                ntn_number=dlg.ntn_edit.text(),
                payment_terms_days=dlg.terms_spin.value(),
                opening_payable_paisa=pkr_to_paisa(dlg.opening_edit.text() or "0"),
            )
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Add Supplier Failed")

    def _on_edit(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._suppliers)):
            return
        s = self._suppliers[row]
        dlg = _SupplierFormDialog(supplier=s, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ps.update_supplier(
                self.actor_ctx,
                int(s["id"]),
                name=dlg.name_edit.text(),
                contact_person=dlg.contact_edit.text(),
                phone=dlg.phone_edit.text(),
                address=dlg.addr_edit.text(),
                ntn_number=dlg.ntn_edit.text(),
                payment_terms_days=dlg.terms_spin.value(),
            )
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Update Supplier Failed")

    def _on_pay(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._suppliers)):
            return
        s = self._suppliers[row]
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Pay Supplier — {s['name']}")
        form = QFormLayout(dlg)
        amt_edit = QLineEdit()
        src_combo = QComboBox()
        src_combo.addItems(["CASH", "BANK"])
        ref_edit = QLineEdit()
        form.addRow("Current Payable:", QLabel(self._fmt(int(s.get("payable_paisa") or 0))))
        form.addRow("Payment Amount (PKR):", amt_edit)
        form.addRow("Source:", src_combo)
        form.addRow("Reference No:", ref_edit)
        ok_btn = QPushButton("Post Payment")
        ok_btn.clicked.connect(dlg.accept)
        form.addRow(ok_btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, pay_no = self.ps.pay_supplier(
                self.actor_ctx,
                supplier_id=int(s["id"]),
                amount_paisa=pkr_to_paisa(amt_edit.text() or "0"),
                source=src_combo.currentText(),
                reference_no=ref_edit.text(),
            )
            self.reload()
            QMessageBox.information(self, "Supplier Payment", f"Payment {pay_no} posted.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Payment Failed")
