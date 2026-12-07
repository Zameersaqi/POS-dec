"""SCR-16: Suppliers Master & Khata Payable Accounts Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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
)

from app.domain.money import format_money_pkr, paisa_to_decimal_pkr, pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.purchase_service import PurchaseService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class _SupplierFormDialog(QDialog):
    def __init__(self, *, supplier: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Supplier" if supplier else "Add Supplier")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(str(supplier.get("name", "")) if supplier else "")
        self.contact_edit = QLineEdit(str(supplier.get("contact_person", "")) if supplier else "")
        self.phone_edit = QLineEdit(str(supplier.get("phone", "")) if supplier else "")
        self.addr_edit = QLineEdit(str(supplier.get("address", "")) if supplier else "")
        self.ntn_edit = QLineEdit(str(supplier.get("ntn_number", "")) if supplier else "")
        self.notes_edit = QLineEdit(str(supplier.get("notes", "")) if supplier else "")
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
        form.addRow("Notes:", self.notes_edit)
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
    """SCR-16: Suppliers directory, Khata payables, archive/restore, bill ledger & payments."""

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

        self.status_filter = QComboBox()
        self.status_filter.addItems(["Active Only", "Archived Only", "All Suppliers"])
        self.status_filter.currentIndexChanged.connect(lambda _i: self.reload())
        top.addWidget(self.status_filter)

        add_btn = QPushButton("+ Add Supplier")
        add_btn.clicked.connect(self._on_add)
        edit_btn = QPushButton("Edit Selected")
        edit_btn.clicked.connect(self._on_edit)
        bills_btn = QPushButton("View Bills")
        bills_btn.clicked.connect(self._on_view_bills)
        pay_btn = QPushButton("Record Payment")
        pay_btn.setVisible(self.actor_ctx.has_permission("purchases.pay"))
        pay_btn.clicked.connect(self._on_pay)
        arch_btn = QPushButton("Archive / Restore")
        arch_btn.clicked.connect(self._on_toggle_archive)
        top.addWidget(add_btn)
        top.addWidget(edit_btn)
        top.addWidget(bills_btn)
        top.addWidget(pay_btn)
        top.addWidget(arch_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["ID", "Supplier Name", "Contact", "Phone", "Terms", "Payable Balance", "Status"]
        )
        th = self.table.horizontalHeader()
        for col in (0, 2, 3, 4, 5, 6):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda _it: self._on_edit())
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        try:
            mode = self.status_filter.currentText()
            raw = self.ps.list_suppliers(
                self.actor_ctx,
                query=self.search_edit.text(),
                active_only=(mode == "Active Only"),
            )
            if mode == "Archived Only":
                self._suppliers = [s for s in raw if int(s["is_active"]) == 0]
            else:
                self._suppliers = raw

            self.table.setRowCount(len(self._suppliers))
            for idx, s in enumerate(self._suppliers):
                self.table.setItem(idx, 0, QTableWidgetItem(str(s["id"])))
                self.table.setItem(idx, 1, QTableWidgetItem(str(s["name"])))
                self.table.setItem(idx, 2, QTableWidgetItem(str(s["contact_person"])))
                self.table.setItem(idx, 3, QTableWidgetItem(str(s["phone"])))
                self.table.setItem(idx, 4, QTableWidgetItem(f"{s['payment_terms_days']}d"))
                self.table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(s.get("payable_paisa") or 0))))
                self.table.setItem(idx, 6, QTableWidgetItem("ACTIVE" if int(s["is_active"]) == 1 else "ARCHIVED"))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Suppliers")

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
                notes=dlg.notes_edit.text(),
                payment_terms_days=dlg.terms_spin.value(),
                opening_payable_paisa=pkr_to_paisa(dlg.opening_edit.text() or "0"),
            )
            self.reload()
        except Exception as exc:  # noqa: BLE001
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
                notes=dlg.notes_edit.text(),
                payment_terms_days=dlg.terms_spin.value(),
                is_active=bool(int(s["is_active"])),
            )
            self.reload()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Update Supplier Failed")

    def _on_toggle_archive(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._suppliers)):
            return
        s = self._suppliers[row]
        new_active = not bool(int(s["is_active"]))
        try:
            self.ps.update_supplier(
                self.actor_ctx,
                int(s["id"]),
                name=str(s["name"]),
                contact_person=str(s["contact_person"]),
                phone=str(s["phone"]),
                address=str(s["address"]),
                ntn_number=str(s["ntn_number"]),
                notes=str(s["notes"]),
                payment_terms_days=int(s["payment_terms_days"]),
                is_active=new_active,
            )
            self.reload()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Supplier Status Error")

    def _on_view_bills(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._suppliers)):
            return
        s = self._suppliers[row]
        try:
            bills = self.ps.list_purchase_invoices(self.actor_ctx, supplier_id=int(s["id"]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Supplier Bills")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Supplier Bills — {s['name']} (Total Payable: {self._fmt(int(s.get('payable_paisa') or 0))})")
        dlg.setMinimumSize(680, 400)
        vl = QVBoxLayout(dlg)
        tbl = QTableWidget(len(bills), 6)
        tbl.setHorizontalHeaderLabels(["PINV No", "Vendor Bill #", "Date", "Total", "Paid", "Balance"])
        th = tbl.horizontalHeader()
        for col in (0, 2, 3, 4, 5):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for idx, b in enumerate(bills):
            bal = max(0, int(b["total_paisa"]) - int(b["paid_paisa"]))
            tbl.setItem(idx, 0, QTableWidgetItem(str(b["pinv_no"])))
            tbl.setItem(idx, 1, QTableWidgetItem(str(b["supplier_bill_no"])))
            tbl.setItem(idx, 2, QTableWidgetItem(str(b["bill_date"])))
            tbl.setItem(idx, 3, QTableWidgetItem(self._fmt(int(b["total_paisa"]))))
            tbl.setItem(idx, 4, QTableWidgetItem(self._fmt(int(b["paid_paisa"]))))
            tbl.setItem(idx, 5, QTableWidgetItem(self._fmt(bal)))
        vl.addWidget(tbl)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        vl.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    def _on_pay(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._suppliers)):
            return
        s = self._suppliers[row]
        payable = int(s.get("payable_paisa") or 0)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Pay Supplier — {s['name']}")
        form = QFormLayout(dlg)
        amt_edit = QLineEdit(str(paisa_to_decimal_pkr(payable)) if payable > 0 else "")
        src_combo = QComboBox()
        src_combo.addItems(["CASH", "BANK"])
        ref_edit = QLineEdit()
        form.addRow("Current Payable:", QLabel(self._fmt(payable)))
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
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Payment Failed")
