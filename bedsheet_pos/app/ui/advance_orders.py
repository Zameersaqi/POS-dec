"""SCR-20: Advance Sales Orders & Bridal Bookings Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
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
from app.services.order_service import OrderService, SalesOrderLineInput
from app.services.product_service import ProductService
from app.services.sales_service import TenderInput
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class AdvanceOrdersScreen(QWidget):
    """SCR-20: Book advance orders (SO-1001+) with stock soft-reservation and deposit tracking."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        product_service: ProductService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.prod_service = product_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._orders: list[dict[str, Any]] = []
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
        new_btn = QPushButton("New Advance Booking")
        new_btn.clicked.connect(self._on_create)
        complete_btn = QPushButton("Complete & Bill Selected")
        complete_btn.clicked.connect(self._on_complete)
        cancel_btn = QPushButton("Cancel Selected")
        cancel_btn.clicked.connect(self._on_cancel)
        top.addWidget(new_btn)
        top.addWidget(complete_btn)
        top.addWidget(cancel_btn)
        top.addStretch(1)
        root.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Order No", "Customer", "Promised Date", "Reserved?", "Deposit", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._orders = self.os.list_sales_orders(self.actor_ctx)
        self.table.setRowCount(len(self._orders))
        for idx, o in enumerate(self._orders):
            self.table.setItem(idx, 0, QTableWidgetItem(str(o["order_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(o["customer_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(o.get("promised_date") or "")))
            self.table.setItem(idx, 3, QTableWidgetItem("YES" if int(o["reserve_stock"]) == 1 else "NO"))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(o["deposit_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(str(o["status"])))

    def _on_create(self) -> None:
        variants = self.prod_service.search_variants(self.actor_ctx, query="")
        customers = self.os.list_customers(self.actor_ctx)
        if not variants or not customers:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("New Advance Order")
        form = QFormLayout(dlg)
        cust_combo = QComboBox()
        for c in customers:
            cust_combo.addItem(str(c["name"]), int(c["id"]))
        var_combo = QComboBox()
        for v in variants:
            var_combo.addItem(f"{v['sku']} — {v['name_en']}", int(v["id"]))
        qty_edit = QLineEdit("1")
        rate_edit = QLineEdit("5000")
        dep_edit = QLineEdit("1000")
        res_chk = QCheckBox("Soft-reserve Sellable Stock")
        res_chk.setChecked(True)
        form.addRow("Customer:", cust_combo)
        form.addRow("Variant:", var_combo)
        form.addRow("Quantity:", qty_edit)
        form.addRow("Agreed Rate (PKR):", rate_edit)
        form.addRow("Advance Deposit (PKR):", dep_edit)
        form.addRow("", res_chk)
        ok_btn = QPushButton("Book Advance Order")
        ok_btn.clicked.connect(dlg.accept)
        form.addRow(ok_btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, ono = self.os.create_sales_order(
                self.actor_ctx,
                customer_id=int(cust_combo.currentData()),
                lines=[
                    SalesOrderLineInput(
                        variant_id=int(var_combo.currentData()),
                        qty=qty_edit.text(),
                        agreed_rate_paisa=pkr_to_paisa(rate_edit.text() or "0"),
                    )
                ],
                reserve_stock=res_chk.isChecked(),
                deposit_paisa=pkr_to_paisa(dep_edit.text() or "0"),
            )
            self.reload()
            QMessageBox.information(self, "Booked", f"Order {ono} created.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Booking Failed")

    def _on_complete(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._orders)):
            return
        o = self._orders[row]
        with self.os.db.read_only() as conn:
            full = self.os.repo.get_sales_order(conn, int(o["id"]))
        if full is None:
            return
        total = sum(int((int(ln["qty_milli"]) * int(ln["agreed_rate_paisa"])) // 1000) for ln in full["lines"])
        try:
            res = self.os.complete_sales_order(
                self.actor_ctx,
                order_id=int(o["id"]),
                tenders=[TenderInput(method_code="CASH", amount_paisa=max(0, total))],
            )
            self.reload()
            QMessageBox.information(self, "Order Completed", f"Invoice {res.invoice_no} posted.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Complete Failed")

    def _on_cancel(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._orders)):
            return
        try:
            self.os.cancel_sales_order(self.actor_ctx, int(self._orders[row]["id"]), reason="Customer cancelled")
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Cancel Failed")
