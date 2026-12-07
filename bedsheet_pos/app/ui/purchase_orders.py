"""SCR-10: Purchase Orders Management Screen."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from PySide6.QtCore import Qt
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
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.domain.quantity import format_qty_milli
from app.services.auth_service import SecurityContext
from app.services.product_service import ProductService
from app.services.purchase_service import PurchaseOrderLineInput, PurchaseService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class CreatePurchaseOrderDialog(QDialog):
    """Multi-line Purchase Order builder dialog."""

    def __init__(
        self,
        *,
        suppliers: list[dict[str, Any]],
        variants: list[dict[str, Any]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.suppliers = suppliers
        self.variants = variants
        self.lines_input: list[PurchaseOrderLineInput] = []
        self._line_rows: list[tuple[int, str, str, int]] = []
        self.setWindowTitle("New Multi-Line Purchase Order")
        self.setMinimumSize(700, 480)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        hdr = QFormLayout()
        self.sup_combo = QComboBox()
        for s in self.suppliers:
            self.sup_combo.addItem(str(s["name"]), int(s["id"]))
        hdr.addRow("Supplier *:", self.sup_combo)

        self.expected_edit = QLineEdit((date.today() + timedelta(days=7)).isoformat())
        self.expected_edit.setPlaceholderText("YYYY-MM-DD (optional)")
        hdr.addRow("Expected Delivery Date:", self.expected_edit)

        self.auto_approve_chk = QCheckBox("Immediately Mark PO as APPROVED")
        self.auto_approve_chk.setChecked(True)
        hdr.addRow("", self.auto_approve_chk)
        layout.addLayout(hdr)

        add_box = QGroupBox("Add Line Item")
        af = QHBoxLayout(add_box)
        self.var_combo = QComboBox()
        for v in self.variants:
            self.var_combo.addItem(
                f"{v['sku']} — {v['name_en']} ({v['attribute_signature'] or 'Std'})",
                v,
            )
        self.qty_edit = QLineEdit("10")
        self.qty_edit.setMaximumWidth(90)
        self.cost_edit = QLineEdit("1000")
        self.cost_edit.setMaximumWidth(110)
        add_btn = QPushButton("+ Add Line")
        add_btn.clicked.connect(self._on_add_line)
        af.addWidget(self.var_combo, 3)
        af.addWidget(QLabel("Qty:"))
        af.addWidget(self.qty_edit)
        af.addWidget(QLabel("Cost (PKR):"))
        af.addWidget(self.cost_edit)
        af.addWidget(add_btn)
        layout.addWidget(add_box)

        self.lines_table = QTableWidget(0, 4)
        self.lines_table.setHorizontalHeaderLabels(["SKU / Product", "Ordered Qty", "Expected Cost (PKR)", "Unit Cost (Paisa)"])
        lh = self.lines_table.horizontalHeader()
        lh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.lines_table, 1)

        btns = QHBoxLayout()
        rem_btn = QPushButton("Remove Selected Line")
        rem_btn.clicked.connect(self._on_remove_line)
        btns.addWidget(rem_btn)
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Create Purchase Order")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_submit)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _on_add_line(self) -> None:
        v = self.var_combo.currentData()
        if not v:
            return
        qty_s = self.qty_edit.text().strip()
        cost_s = self.cost_edit.text().strip() or "0"
        if not qty_s:
            QMessageBox.warning(self, "Invalid Qty", "Enter ordered quantity.")
            return
        try:
            cost_p = pkr_to_paisa(cost_s)
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Invalid Cost")
            return
        label = f"{v['sku']} — {v['name_en']}"
        self._line_rows.append((int(v["id"]), label, qty_s, cost_p))
        r = self.lines_table.rowCount()
        self.lines_table.insertRow(r)
        self.lines_table.setItem(r, 0, QTableWidgetItem(label))
        self.lines_table.setItem(r, 1, QTableWidgetItem(qty_s))
        self.lines_table.setItem(r, 2, QTableWidgetItem(cost_s))
        self.lines_table.setItem(r, 3, QTableWidgetItem(str(cost_p)))

    def _on_remove_line(self) -> None:
        row = self.lines_table.currentRow()
        if 0 <= row < len(self._line_rows):
            del self._line_rows[row]
            self.lines_table.removeRow(row)

    def _on_submit(self) -> None:
        if not self._line_rows:
            self._on_add_line()
        if not self._line_rows:
            QMessageBox.warning(self, "Empty PO", "Add at least one line item.")
            return
        self.lines_input = [
            PurchaseOrderLineInput(
                variant_id=vid,
                ordered_qty=qty_s,
                expected_unit_cost_paisa=cost_p,
            )
            for vid, _lbl, qty_s, cost_p in self._line_rows
        ]
        self.accept()


class PurchaseOrdersScreen(QWidget):
    """SCR-10: Create, approve, inspect multi-line Purchase Orders (PO-1001+)."""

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

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        new_btn = QPushButton("+ Create Purchase Order")
        new_btn.clicked.connect(self._on_create_po)
        approve_btn = QPushButton("Approve Selected PO")
        approve_btn.clicked.connect(self._on_approve_po)
        top.addWidget(new_btn)
        top.addWidget(approve_btn)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter PO # or Supplier...")
        self.search_edit.textChanged.connect(self._render_orders)
        top.addWidget(self.search_edit, 1)

        self.status_filter = QComboBox()
        self.status_filter.addItems(["ALL", "DRAFT", "APPROVED", "PARTIALLY_RECEIVED", "RECEIVED"])
        self.status_filter.currentIndexChanged.connect(self._render_orders)
        top.addWidget(self.status_filter)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        split = QSplitter(Qt.Orientation.Vertical)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["PO No", "Supplier", "Order Date", "Expected Date", "Status"])
        th = self.table.horizontalHeader()
        for col in (0, 2, 3, 4):
            th.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._refresh_lines)
        split.addWidget(self.table)

        detail_w = QWidget()
        dl = QVBoxLayout(detail_w)
        dl.setContentsMargins(0, 4, 0, 0)
        self.lines_title = QLabel("PO Line Items (Select a PO above)")
        self.lines_title.setStyleSheet("font-weight: 600;")
        dl.addWidget(self.lines_title)
        self.lines_table = QTableWidget(0, 7)
        self.lines_table.setHorizontalHeaderLabels(
            ["SKU", "Product", "Unit", "Ordered Qty", "Received Qty", "Pending Qty", "Expected Cost"]
        )
        lh = self.lines_table.horizontalHeader()
        for col in (0, 2, 3, 4, 5, 6):
            lh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        dl.addWidget(self.lines_table)
        split.addWidget(detail_w)

        split.setSizes([380, 260])
        root.addWidget(split, 1)

    def reload(self) -> None:
        try:
            self._orders = self.ps.list_purchase_orders(self.actor_ctx)
            self._render_orders()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Purchase Orders")

    def _render_orders(self) -> None:
        q = self.search_edit.text().strip().lower()
        st = self.status_filter.currentText()
        filtered = [
            po
            for po in self._orders
            if (st == "ALL" or str(po["status"]).upper() == st)
            and (not q or q in str(po["po_no"]).lower() or q in str(po["supplier_name"]).lower())
        ]
        self.table.setRowCount(len(filtered))
        for idx, po in enumerate(filtered):
            item = QTableWidgetItem(str(po["po_no"]))
            item.setData(Qt.ItemDataRole.UserRole, int(po["id"]))
            self.table.setItem(idx, 0, item)
            self.table.setItem(idx, 1, QTableWidgetItem(str(po["supplier_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(po["order_date"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(po.get("expected_date") or "")))
            self.table.setItem(idx, 4, QTableWidgetItem(str(po["status"])))
        self._refresh_lines()

    def _selected_po_id(self) -> int | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return int(it.data(Qt.ItemDataRole.UserRole)) if it else None

    def _refresh_lines(self) -> None:
        pid = self._selected_po_id()
        if pid is None:
            self.lines_title.setText("PO Line Items (Select a PO above)")
            self.lines_table.setRowCount(0)
            return
        try:
            po = self.ps.get_purchase_order(self.actor_ctx, pid)
            self.lines_title.setText(f"Lines for {po['po_no']} ({po['supplier_name']}) — {po['status']}")
            lines = po.get("lines", [])
            self.lines_table.setRowCount(len(lines))
            for idx, ln in enumerate(lines):
                ord_m = int(ln["ordered_qty_milli"])
                rec_m = int(ln["received_qty_milli"])
                rem_m = max(0, ord_m - rec_m)
                self.lines_table.setItem(idx, 0, QTableWidgetItem(str(ln["sku"])))
                self.lines_table.setItem(idx, 1, QTableWidgetItem(str(ln["name_en"])))
                self.lines_table.setItem(idx, 2, QTableWidgetItem(str(ln["unit_code"])))
                self.lines_table.setItem(idx, 3, QTableWidgetItem(format_qty_milli(ord_m)))
                self.lines_table.setItem(idx, 4, QTableWidgetItem(format_qty_milli(rec_m)))
                self.lines_table.setItem(idx, 5, QTableWidgetItem(format_qty_milli(rem_m)))
                self.lines_table.setItem(idx, 6, QTableWidgetItem(self._fmt(int(ln["expected_unit_cost_paisa"]))))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Inspect PO Lines")

    def _on_create_po(self) -> None:
        suppliers = self.ps.list_suppliers(self.actor_ctx)
        variants = self.prod_service.search_variants(self.actor_ctx, query="", limit=1000)
        if not suppliers or not variants:
            QMessageBox.information(self, "Prerequisites Missing", "Create at least one Supplier and Product first.")
            return
        dlg = CreatePurchaseOrderDialog(suppliers=suppliers, variants=variants, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, po_no = self.ps.create_purchase_order(
                self.actor_ctx,
                supplier_id=int(dlg.sup_combo.currentData()),
                lines=dlg.lines_input,
                expected_date=dlg.expected_edit.text().strip() or None,
                auto_approve=dlg.auto_approve_chk.isChecked(),
            )
            self.reload()
            QMessageBox.information(self, "PO Created", f"Purchase Order {po_no} created.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Create PO Failed")

    def _on_approve_po(self) -> None:
        pid = self._selected_po_id()
        if pid is None:
            return
        try:
            self.ps.approve_purchase_order(self.actor_ctx, pid)
            self.reload()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Approve PO Failed")
