"""SCR-11: Goods Receipt Note (GRN) Receiving & Moving WAC Screen."""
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
from app.services.product_service import ProductService
from app.services.purchase_service import GrnLineInput, PurchaseService
from app.ui.error_dialog import show_error_dialog


class GoodsReceiptsScreen(QWidget):
    """SCR-11: Receive supplier stock via GRN with landed costs and Moving WAC calculation."""

    def __init__(
        self,
        *,
        purchase_service: PurchaseService,
        product_service: ProductService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ps = purchase_service
        self.prod_service = product_service
        self.actor_ctx = actor_ctx
        self._grns: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        receive_btn = QPushButton("Receive Goods (New GRN)")
        receive_btn.clicked.connect(self._on_receive_grn)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(receive_btn)
        top.addStretch(1)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["GRN No", "Supplier", "Linked PO", "Received Date", "Created At"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._grns = self.ps.list_grns(self.actor_ctx)
        self.table.setRowCount(len(self._grns))
        for idx, g in enumerate(self._grns):
            self.table.setItem(idx, 0, QTableWidgetItem(str(g["grn_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(g["supplier_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(g.get("po_no") or "-")))
            self.table.setItem(idx, 3, QTableWidgetItem(str(g["received_date"])))
            self.table.setItem(idx, 4, QTableWidgetItem(str(g["created_at"])[:16]))

    def _on_receive_grn(self) -> None:
        suppliers = self.ps.list_suppliers(self.actor_ctx)
        variants = self.prod_service.search_variants(self.actor_ctx, query="")
        if not suppliers or not variants:
            QMessageBox.information(self, "Prerequisites Missing", "Create Supplier and Product first.")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Post Goods Receipt (GRN)")
        dlg.setMinimumWidth(480)
        form = QFormLayout(dlg)
        sup_combo = QComboBox()
        for s in suppliers:
            sup_combo.addItem(str(s["name"]), int(s["id"]))
        var_combo = QComboBox()
        for v in variants:
            var_combo.addItem(f"{v['sku']} — {v['name_en']}", int(v["id"]))
        acc_edit = QLineEdit("10")
        rej_edit = QLineEdit("0")
        cost_edit = QLineEdit("1000")
        landed_edit = QLineEdit("0")
        rolls_edit = QLineEdit()
        rolls_edit.setPlaceholderText("Optional roll lengths e.g. 20,20 for ROLL_FABRIC")

        form.addRow("Supplier:", sup_combo)
        form.addRow("Variant:", var_combo)
        form.addRow("Accepted Qty:", acc_edit)
        form.addRow("Rejected Qty:", rej_edit)
        form.addRow("Unit Cost (PKR):", cost_edit)
        form.addRow("Landed Extra Total (PKR):", landed_edit)
        form.addRow("Roll Lengths (optional):", rolls_edit)
        btn = QPushButton("Post GRN & Update WAC")
        btn.clicked.connect(dlg.accept)
        form.addRow(btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            roll_parts = tuple(x.strip() for x in rolls_edit.text().split(",") if x.strip())
            _, grn_no = self.ps.receive_grn(
                self.actor_ctx,
                supplier_id=int(sup_combo.currentData()),
                lines=[
                    GrnLineInput(
                        variant_id=int(var_combo.currentData()),
                        accepted_qty=acc_edit.text(),
                        rejected_qty=rej_edit.text() or "0",
                        unit_cost_paisa=pkr_to_paisa(cost_edit.text() or "0"),
                        landed_extra_paisa=pkr_to_paisa(landed_edit.text() or "0"),
                        roll_lengths=roll_parts,
                    )
                ],
            )
            self.reload()
            QMessageBox.information(self, "GRN Posted", f"{grn_no} posted and Moving WAC updated.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="GRN Failed")
