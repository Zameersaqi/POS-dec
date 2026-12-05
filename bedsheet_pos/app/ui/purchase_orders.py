"""SCR-10: Purchase Orders Management Screen."""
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
from app.services.product_service import ProductService
from app.services.purchase_service import PurchaseOrderLineInput, PurchaseService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class PurchaseOrdersScreen(QWidget):
    """SCR-10: Create, approve, inspect, and track Purchase Orders (PO-1001+)."""

    def __init__(
        self,
        *,
        purchase_service: PurchaseService,
        product_service: ProductService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ps = purchase_service
        self.prod_service = product_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._orders: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        new_btn = QPushButton("Create Purchase Order")
        new_btn.clicked.connect(self._on_create_po)
        approve_btn = QPushButton("Approve Selected PO")
        approve_btn.clicked.connect(self._on_approve_po)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(new_btn)
        top.addWidget(approve_btn)
        top.addStretch(1)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["PO No", "Supplier", "Order Date", "Expected Date", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._orders = self.ps.list_purchase_orders(self.actor_ctx)
        self.table.setRowCount(len(self._orders))
        for idx, po in enumerate(self._orders):
            self.table.setItem(idx, 0, QTableWidgetItem(str(po["po_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(po["supplier_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(po["order_date"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(po.get("expected_date") or "")))
            self.table.setItem(idx, 4, QTableWidgetItem(str(po["status"])))

    def _on_create_po(self) -> None:
        suppliers = self.ps.list_suppliers(self.actor_ctx)
        variants = self.prod_service.search_variants(self.actor_ctx, query="")
        if not suppliers or not variants:
            QMessageBox.information(self, "Prerequisites Missing", "Create at least one Supplier and Product first.")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("New Purchase Order")
        dlg.setMinimumWidth(460)
        form = QFormLayout(dlg)
        sup_combo = QComboBox()
        for s in suppliers:
            sup_combo.addItem(str(s["name"]), int(s["id"]))
        var_combo = QComboBox()
        for v in variants:
            var_combo.addItem(f"{v['sku']} — {v['name_en']}", int(v["id"]))
        qty_edit = QLineEdit("10")
        cost_edit = QLineEdit("1000")
        form.addRow("Supplier:", sup_combo)
        form.addRow("Variant:", var_combo)
        form.addRow("Ordered Qty:", qty_edit)
        form.addRow("Expected Unit Cost (PKR):", cost_edit)
        btn = QPushButton("Create & Approve PO")
        btn.clicked.connect(dlg.accept)
        form.addRow(btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, po_no = self.ps.create_purchase_order(
                self.actor_ctx,
                supplier_id=int(sup_combo.currentData()),
                lines=[
                    PurchaseOrderLineInput(
                        variant_id=int(var_combo.currentData()),
                        ordered_qty=qty_edit.text(),
                        expected_unit_cost_paisa=pkr_to_paisa(cost_edit.text() or "0"),
                    )
                ],
                auto_approve=True,
            )
            self.reload()
            QMessageBox.information(self, "PO Created", f"Purchase Order {po_no} created.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Create PO Failed")

    def _on_approve_po(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._orders)):
            return
        try:
            self.ps.approve_purchase_order(self.actor_ctx, int(self._orders[row]["id"]))
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Approve PO Failed")
