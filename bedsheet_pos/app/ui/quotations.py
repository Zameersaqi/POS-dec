"""SCR-19: Quotations Management & Convert-to-Sale Screen."""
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
from app.domain.money import pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.order_service import OrderService, QuoteLineInput
from app.services.product_service import ProductService
from app.services.sales_service import TenderInput
from app.ui.error_dialog import show_error_dialog


class QuotationsScreen(QWidget):
    """SCR-19: Issue quotations (QT-1001+) and convert active quotations into sales invoices."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        product_service: ProductService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.prod_service = product_service
        self.actor_ctx = actor_ctx
        self._quotes: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        new_btn = QPushButton("Create Quotation")
        new_btn.clicked.connect(self._on_create)
        conv_btn = QPushButton("Convert Selected to Sale")
        conv_btn.clicked.connect(self._on_convert)
        top.addWidget(new_btn)
        top.addWidget(conv_btn)
        top.addStretch(1)
        root.addLayout(top)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Quote No", "Customer", "Valid Until", "Status", "Terms"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._quotes = self.os.list_quotations(self.actor_ctx)
        self.table.setRowCount(len(self._quotes))
        for idx, q in enumerate(self._quotes):
            self.table.setItem(idx, 0, QTableWidgetItem(str(q["quote_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(q.get("customer_name") or "Walk-In")))
            self.table.setItem(idx, 2, QTableWidgetItem(str(q["valid_until"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(q["status"])))
            self.table.setItem(idx, 4, QTableWidgetItem(str(q["terms_note"])))

    def _on_create(self) -> None:
        variants = self.prod_service.search_variants(self.actor_ctx, query="")
        customers = self.os.list_customers(self.actor_ctx)
        if not variants:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("New Quotation")
        form = QFormLayout(dlg)
        cust_combo = QComboBox()
        for c in customers:
            cust_combo.addItem(str(c["name"]), int(c["id"]))
        var_combo = QComboBox()
        for v in variants:
            var_combo.addItem(f"{v['sku']} — {v['name_en']}", int(v["id"]))
        qty_edit = QLineEdit("1")
        rate_edit = QLineEdit("3000")
        terms_edit = QLineEdit()
        form.addRow("Customer:", cust_combo)
        form.addRow("Variant:", var_combo)
        form.addRow("Quantity:", qty_edit)
        form.addRow("Proposed Rate (PKR):", rate_edit)
        form.addRow("Terms:", terms_edit)
        ok_btn = QPushButton("Save Quotation")
        ok_btn.clicked.connect(dlg.accept)
        form.addRow(ok_btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, qno = self.os.create_quotation(
                self.actor_ctx,
                customer_id=int(cust_combo.currentData()),
                lines=[
                    QuoteLineInput(
                        variant_id=int(var_combo.currentData()),
                        qty=qty_edit.text(),
                        proposed_rate_paisa=pkr_to_paisa(rate_edit.text() or "0"),
                    )
                ],
                terms_note=terms_edit.text(),
            )
            self.reload()
            QMessageBox.information(self, "Quotation Created", f"{qno} created.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Create Quote Failed")

    def _on_convert(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._quotes)):
            return
        q = self._quotes[row]
        with self.os.db.read_only() as conn:
            full_q = self.os.repo.get_quotation(conn, int(q["id"]))
        if full_q is None:
            return
        total = sum(
            int((int(ln["qty_milli"]) * int(ln["proposed_rate_paisa"])) // 1000) - int(ln["discount_paisa"])
            for ln in full_q["lines"]
        )
        try:
            res = self.os.convert_quotation_to_sale(
                self.actor_ctx,
                quotation_id=int(q["id"]),
                tenders=[TenderInput(method_code="CASH", amount_paisa=max(0, total))],
            )
            self.reload()
            QMessageBox.information(self, "Converted", f"Quotation converted to {res.invoice_no}.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Convert Quotation Failed")
