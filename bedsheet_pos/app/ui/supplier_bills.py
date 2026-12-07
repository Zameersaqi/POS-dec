"""SCR-12: Supplier Bills (Purchase Invoices) & Payment Allocation Screen."""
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


class SupplierBillsScreen(QWidget):
    """SCR-12: Post supplier purchase invoices linked to GRNs, track unpaid balances, and record payments."""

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
        post_btn = QPushButton("+ Post Supplier Bill")
        post_btn.clicked.connect(self._on_post_bill)
        pay_btn = QPushButton("Pay Selected Bill")
        pay_btn.setVisible(self.actor_ctx.has_permission("purchases.pay"))
        pay_btn.clicked.connect(self._on_pay_selected_bill)
        top.addWidget(post_btn)
        top.addWidget(pay_btn)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search PINV #, Vendor Bill #, or Supplier...")
        self.search_edit.textChanged.connect(self._render_bills)
        top.addWidget(self.search_edit, 1)

        self.balance_filter = QComboBox()
        self.balance_filter.addItems(["All Bills", "Unpaid / Balance Due", "Settled"])
        self.balance_filter.currentIndexChanged.connect(self._render_bills)
        top.addWidget(self.balance_filter)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["PINV No", "Supplier", "Vendor Bill #", "Date", "Total", "Paid", "Balance Due", "Status"]
        )
        th = self.table.horizontalHeader()
        for col in (0, 2, 3, 4, 5, 6, 7):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        try:
            self._bills = self.ps.list_purchase_invoices(self.actor_ctx)
            self._render_bills()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Supplier Bills")

    def _render_bills(self) -> None:
        q = self.search_edit.text().strip().lower()
        mode = self.balance_filter.currentText()
        filtered = []
        for b in self._bills:
            bal = max(0, int(b["total_paisa"]) - int(b["paid_paisa"]))
            if mode == "Unpaid / Balance Due" and bal <= 0:
                continue
            if mode == "Settled" and bal > 0:
                continue
            if q and not (
                q in str(b["pinv_no"]).lower()
                or q in str(b["supplier_name"]).lower()
                or q in str(b["supplier_bill_no"]).lower()
            ):
                continue
            filtered.append(b)

        self.table.setRowCount(len(filtered))
        for idx, b in enumerate(filtered):
            bal = max(0, int(b["total_paisa"]) - int(b["paid_paisa"]))
            item = QTableWidgetItem(str(b["pinv_no"]))
            item.setData(Qt.ItemDataRole.UserRole, b)
            self.table.setItem(idx, 0, item)
            self.table.setItem(idx, 1, QTableWidgetItem(str(b["supplier_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(b["supplier_bill_no"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(b["bill_date"])))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(b["total_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(b["paid_paisa"]))))
            bal_item = QTableWidgetItem(self._fmt(bal))
            if bal > 0:
                bal_item.setForeground(Qt.GlobalColor.darkRed)
            self.table.setItem(idx, 6, bal_item)
            self.table.setItem(idx, 7, QTableWidgetItem(str(b["status"])))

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
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Post Bill Failed")

    def _on_pay_selected_bill(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        b = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if not b:
            return
        sup_id = int(b["supplier_id"])
        bill_bal = max(0, int(b["total_paisa"]) - int(b["paid_paisa"]))
        total_sup_payable = self.ps.get_supplier_payable(self.actor_ctx, sup_id)

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Pay Supplier — {b['supplier_name']} ({b['pinv_no']})")
        dlg.setMinimumWidth(420)
        form = QFormLayout(dlg)
        form.addRow("Bill Balance:", QLabel(self._fmt(bill_bal)))
        form.addRow("Total Supplier Payable:", QLabel(self._fmt(total_sup_payable)))
        default_pkr = paisa_to_decimal_pkr(bill_bal or total_sup_payable)
        amt_edit = QLineEdit(str(default_pkr))
        src_combo = QComboBox()
        src_combo.addItems(["CASH", "BANK"])
        ref_edit = QLineEdit(f"Payment against {b['pinv_no']}")
        form.addRow("Payment Amount (PKR) *:", amt_edit)
        form.addRow("Source:", src_combo)
        form.addRow("Reference / Slip:", ref_edit)
        ok_btn = QPushButton("Post Payment & Allocate FIFO")
        ok_btn.clicked.connect(dlg.accept)
        form.addRow(ok_btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, pay_no = self.ps.pay_supplier(
                self.actor_ctx,
                supplier_id=sup_id,
                amount_paisa=pkr_to_paisa(amt_edit.text() or "0"),
                source=src_combo.currentText(),
                reference_no=ref_edit.text(),
            )
            self.reload()
            QMessageBox.information(self, "Supplier Paid", f"Posted payment {pay_no}.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Supplier Payment Failed")
