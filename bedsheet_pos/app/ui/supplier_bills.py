"""SCR-12: Supplier Bills (Purchase Invoices) & Payment Allocation Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.domain.money import format_money_pkr, pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.purchase_service import PurchaseService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class SupplierBillsScreen(QWidget):
    """SCR-12: Post supplier purchase invoices linked to GRNs and track unpaid balances."""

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
        self._bills: list[dict[str, Any]] = []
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
        post_btn = QPushButton("Post Supplier Bill")
        post_btn.clicked.connect(self._on_post_bill)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(post_btn)
        top.addStretch(1)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["PINV No", "Supplier", "Vendor Bill #", "Date", "Total", "Paid", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._bills = self.ps.list_purchase_invoices(self.actor_ctx)
        self.table.setRowCount(len(self._bills))
        for idx, b in enumerate(self._bills):
            self.table.setItem(idx, 0, QTableWidgetItem(str(b["pinv_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(b["supplier_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(b["supplier_bill_no"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(b["bill_date"])))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(b["total_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(b["paid_paisa"]))))
            self.table.setItem(idx, 6, QTableWidgetItem(str(b["status"])))

    def _on_post_bill(self) -> None:
        suppliers = self.ps.list_suppliers(self.actor_ctx)
        grns = self.ps.list_grns(self.actor_ctx)
        if not suppliers:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Post Supplier Invoice")
        dlg.setMinimumWidth(460)
        form = QFormLayout(dlg)
        sup_combo = QComboBox()
        for s in suppliers:
            sup_combo.addItem(str(s["name"]), int(s["id"]))
        grn_combo = QComboBox()
        grn_combo.addItem("(No GRN)", None)
        for g in grns:
            grn_combo.addItem(f"{g['grn_no']} — {g['supplier_name']}", int(g["id"]))
        bill_no_edit = QLineEdit()
        sub_edit = QLineEdit("10000")
        tax_edit = QLineEdit("0")
        freight_edit = QLineEdit("0")
        load_edit = QLineEdit("0")
        form.addRow("Supplier:", sup_combo)
        form.addRow("Linked GRN:", grn_combo)
        form.addRow("Supplier Bill #*:", bill_no_edit)
        form.addRow("Subtotal (PKR):", sub_edit)
        form.addRow("Tax (PKR):", tax_edit)
        form.addRow("Freight (PKR):", freight_edit)
        form.addRow("Loading (PKR):", load_edit)
        btn = QPushButton("Post Immutable Supplier Bill")
        btn.clicked.connect(dlg.accept)
        form.addRow(btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, pinv_no = self.ps.post_purchase_invoice(
                self.actor_ctx,
                supplier_id=int(sup_combo.currentData()),
                supplier_bill_no=bill_no_edit.text(),
                grn_id=grn_combo.currentData(),
                subtotal_paisa=pkr_to_paisa(sub_edit.text() or "0"),
                tax_paisa=pkr_to_paisa(tax_edit.text() or "0"),
                freight_paisa=pkr_to_paisa(freight_edit.text() or "0"),
                loading_paisa=pkr_to_paisa(load_edit.text() or "0"),
            )
            self.reload()
            QMessageBox.information(self, "Supplier Bill Posted", f"Posted {pinv_no}.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Post Bill Failed")
