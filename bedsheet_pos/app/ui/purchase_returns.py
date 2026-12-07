"""SCR-15: Purchase Returns & Supplier Debit Notes Screen."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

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
        hdr = QLabel("Purchase Returns & Supplier Debit Notes (SCR-15)")
        hdr.setStyleSheet("font-size: 16px; font-weight: bold;")
        root.addWidget(hdr)

        form = QFormLayout()
        self.sup_combo = QComboBox()
        self.sup_combo.currentIndexChanged.connect(self._refresh_refs)
        self.grn_combo = QComboBox()
        self.pinv_combo = QComboBox()
        self.var_combo = QComboBox()
        self.qty_edit = QLineEdit("1")
        self.cost_edit = QLineEdit("1000")
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["DEBIT_NOTE", "CASH_REFUND", "BANK_REFUND"])
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("Mandatory return reason (e.g., Weaving defect)")
        form.addRow("Supplier *:", self.sup_combo)
        form.addRow("Linked GRN (optional):", self.grn_combo)
        form.addRow("Linked Supplier Bill (optional):", self.pinv_combo)
        form.addRow("Variant *:", self.var_combo)
        form.addRow("Return Qty *:", self.qty_edit)
        form.addRow("Unit Cost (PKR) *:", self.cost_edit)
        form.addRow("Settlement Mode:", self.mode_combo)
        form.addRow("Reason *:", self.reason_edit)
        root.addLayout(form)

        submit_btn = QPushButton("Post Purchase Return")
        submit_btn.clicked.connect(self._on_submit)
        root.addWidget(submit_btn)
        root.addStretch(1)

    def _refresh_refs(self) -> None:
        sid = self.sup_combo.currentData()
        self.grn_combo.clear()
        self.grn_combo.addItem("(None)", None)
        self.pinv_combo.clear()
        self.pinv_combo.addItem("(None)", None)
        if sid is None:
            return
        try:
            for g in self.ps.list_grns(self.actor_ctx):
                if int(g["supplier_id"]) == int(sid):
                    self.grn_combo.addItem(f"{g['grn_no']} ({g['received_date']})", int(g["id"]))
            for b in self.ps.list_purchase_invoices(self.actor_ctx, supplier_id=int(sid)):
                self.pinv_combo.addItem(f"{b['pinv_no']} — {b['supplier_bill_no']}", int(b["id"]))
        except Exception:  # noqa: BLE001
            pass

    def reload(self) -> None:
        try:
            self.sup_combo.blockSignals(True)
            self.sup_combo.clear()
            for s in self.ps.list_suppliers(self.actor_ctx):
                self.sup_combo.addItem(str(s["name"]), int(s["id"]))
            self.sup_combo.blockSignals(False)
            self._refresh_refs()

            self.var_combo.clear()
            for v in self.prod_service.search_variants(self.actor_ctx, query="", limit=1000):
                self.var_combo.addItem(f"{v['sku']} — {v['name_en']}", int(v["id"]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Purchase Returns")

    def _on_submit(self) -> None:
        if self.sup_combo.count() == 0 or self.var_combo.count() == 0:
            return
        try:
            grn_id = self.grn_combo.currentData()
            pinv_id = self.pinv_combo.currentData()
            _, pr_no = self.ps.create_purchase_return(
                self.actor_ctx,
                supplier_id=int(self.sup_combo.currentData()),
                original_grn_id=int(grn_id) if grn_id is not None else None,
                original_pinv_id=int(pinv_id) if pinv_id is not None else None,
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
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Purchase Return Failed")
