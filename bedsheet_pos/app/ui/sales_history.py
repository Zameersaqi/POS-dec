"""SCR-13: Posted Sales Invoices History, Details, Void & Reprint Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.domain.money import format_money_pkr
from app.printing.print_manager import PrintManager
from app.services.auth_service import AuthService, SecurityContext
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog


class SalesHistoryScreen(QWidget):
    """SCR-13: Search posted invoices, inspect lines, reprint receipt/A4 PDF, or void with Manager PIN."""

    def __init__(
        self,
        *,
        sales_service: SalesService,
        auth_service: AuthService,
        settings_service: SettingsService,
        print_manager: PrintManager | None = None,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.sales_service = sales_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.pm = print_manager
        self.actor_ctx = actor_ctx
        self._sales: list[dict[str, Any]] = []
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
        self.search_edit.setPlaceholderText("Search by Invoice No, Customer, or Phone...")
        self.search_edit.textChanged.connect(lambda _t: self.reload())
        top.addWidget(self.search_edit, 1)

        reprint_btn = QPushButton("Reprint Receipt")
        reprint_btn.clicked.connect(lambda: self._on_reprint("POS_RECEIPT"))
        a4_btn = QPushButton("Print A4 Invoice")
        a4_btn.clicked.connect(lambda: self._on_reprint("FULL_INVOICE_A4A5"))
        void_btn = QPushButton("Void Selected Sale")
        void_btn.clicked.connect(self._on_void)
        top.addWidget(reprint_btn)
        top.addWidget(a4_btn)
        top.addWidget(void_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Invoice No", "Customer", "Cashier", "Grand Total", "Paid", "Balance", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._sales = self.sales_service.list_sales(self.actor_ctx, query=self.search_edit.text())
        self.table.setRowCount(len(self._sales))
        for idx, s in enumerate(self._sales):
            self.table.setItem(idx, 0, QTableWidgetItem(str(s["invoice_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(s.get("customer_name") or "Walk-In")))
            self.table.setItem(idx, 2, QTableWidgetItem(str(s.get("cashier_username") or "")))
            self.table.setItem(idx, 3, QTableWidgetItem(self._fmt(int(s["grand_total_paisa"]))))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(s["paid_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(s["balance_paisa"]))))
            self.table.setItem(idx, 6, QTableWidgetItem(str(s["status"])))

    def _on_reprint(self, doc_type: str) -> None:
        if self.pm is None:
            return
        row = self.table.currentRow()
        if not (0 <= row < len(self._sales)):
            return
        try:
            res = self.pm.print_document(
                self.actor_ctx,
                document_type=doc_type,
                source_type="SALE",
                source_id=int(self._sales[row]["id"]),
                reprint=True,
            )
            QMessageBox.information(self, "Reprint Dispatched", f"Print Job #{res.job_id}: {res.status}")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Reprint Failed")

    def _on_void(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._sales)):
            return
        s = self._sales[row]
        reason, ok = QInputDialog.getText(self, "Void Invoice", f"Enter mandatory void reason for {s['invoice_no']}:")
        if not ok or not reason.strip():
            return
        creds = None
        if not self.actor_ctx.has_permission("pos.void_sale"):
            pin_dlg = ManagerPinDialog(
                self.auth_service, action_label=f"Void Invoice {s['invoice_no']}", required_permission="pos.void_sale", parent=self
            )
            if pin_dlg.exec() != pin_dlg.DialogCode.Accepted:
                return
            creds = (pin_dlg.username_edit.text().strip(), pin_dlg.pin_edit.text().strip())
        try:
            self.sales_service.void_sale(self.actor_ctx, sale_id=int(s["id"]), reason=reason, approver_pin_creds=creds)
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Void Failed")
