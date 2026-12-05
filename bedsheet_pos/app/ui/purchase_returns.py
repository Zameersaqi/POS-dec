"""SCR-15: Purchase Returns & Supplier Debit Notes Screen."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.domain.money import pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.product_service import ProductService
from app.services.purchase_service import PurchaseReturnLineInput, PurchaseService
from app.ui.error_dialog import show_error_dialog


class PurchaseReturnsScreen(QWidget):
    """SCR-15: Return damaged or rejected supplier goods via Debit Note or Refund."""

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
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()
        self.sup_combo = QComboBox()
        self.var_combo = QComboBox()
        self.qty_edit = QLineEdit("1")
        self.cost_edit = QLineEdit("1000")
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["DEBIT_NOTE", "CASH_REFUND", "BANK_REFUND"])
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("Mandatory return reason (e.g., Weaving defect)")
        form.addRow("Supplier:", self.sup_combo)
        form.addRow("Variant:", self.var_combo)
        form.addRow("Return Qty:", self.qty_edit)
        form.addRow("Unit Cost (PKR):", self.cost_edit)
        form.addRow("Settlement Mode:", self.mode_combo)
        form.addRow("Reason*:", self.reason_edit)
        root.addLayout(form)

        submit_btn = QPushButton("Post Purchase Return")
        submit_btn.clicked.connect(self._on_submit)
        root.addWidget(submit_btn)
        root.addStretch(1)

    def reload(self) -> None:
        self.sup_combo.clear()
        for s in self.ps.list_suppliers(self.actor_ctx):
            self.sup_combo.addItem(str(s["name"]), int(s["id"]))
        self.var_combo.clear()
        for v in self.prod_service.search_variants(self.actor_ctx, query=""):
            self.var_combo.addItem(f"{v['sku']} — {v['name_en']}", int(v["id"]))

    def _on_submit(self) -> None:
        if self.sup_combo.count() == 0 or self.var_combo.count() == 0:
            return
        try:
            _, pr_no = self.ps.create_purchase_return(
                self.actor_ctx,
                supplier_id=int(self.sup_combo.currentData()),
                lines=[
                    PurchaseReturnLineInput(
                        variant_id=int(self.var_combo.currentData()),
                        qty=self.qty_edit.text(),
                        unit_cost_paisa=pkr_to_paisa(self.cost_edit.text() or "0"),
                    )
                ],
                settlement_mode=self.mode_combo.currentText(),
                reason=self.reason_edit.text(),
            )
            self.reason_edit.clear()
            QMessageBox.information(self, "Return Posted", f"Purchase Return {pr_no} posted.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Purchase Return Failed")
