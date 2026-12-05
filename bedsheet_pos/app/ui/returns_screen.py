"""SCR-14: Sales Returns & Exchanges Screen (AT-10 / E2E-03)."""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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
from app.domain.money import format_money_pkr
from app.services.auth_service import AuthService, SecurityContext
from app.services.return_service import ReturnService, SaleReturnLineInput
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog


class ReturnsScreen(QWidget):
    """SCR-14: Look up posted invoice, pick return quantities/disposition, and issue refund or store credit."""

    def __init__(
        self,
        *,
        sales_service: SalesService,
        return_service: ReturnService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.sales_service = sales_service
        self.return_service = return_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._loaded_sale: dict[str, Any] | None = None
        self._build_ui()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.inv_edit = QLineEdit()
        self.inv_edit.setPlaceholderText("Enter Invoice No (e.g. INV-1001)...")
        self.inv_edit.returnPressed.connect(self._on_load_invoice)
        load_btn = QPushButton("Load Invoice")
        load_btn.clicked.connect(self._on_load_invoice)
        top.addWidget(self.inv_edit, 1)
        top.addWidget(load_btn)
        root.addLayout(top)

        self.lines_table = QTableWidget(0, 6)
        self.lines_table.setHorizontalHeaderLabels(["Sale Line ID", "Item", "Sold Qty", "Return Qty", "Disposition", "Measured Len"])
        self.lines_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        root.addWidget(self.lines_table, 1)

        bottom = QFormLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["CASH_REFUND", "STORE_CREDIT", "ORIGINAL_MODE", "EXCHANGE"])
        self.reason_edit = QLineEdit()
        bottom.addRow("Settlement Mode:", self.mode_combo)
        bottom.addRow("Return Reason:", self.reason_edit)
        root.addLayout(bottom)

        submit_btn = QPushButton("Process Return")
        submit_btn.clicked.connect(self._on_process)
        root.addWidget(submit_btn)

    def _on_load_invoice(self) -> None:
        inv_no = self.inv_edit.text().strip()
        if not inv_no:
            return
        with self.sales_service.db.read_only() as conn:
            sale = self.sales_service.repo.get_sale_by_invoice_no(conn, inv_no)
        if sale is None:
            QMessageBox.warning(self, "Not Found", f"Invoice '{inv_no}' not found.")
            return
        self._loaded_sale = self.sales_service.get_sale_details(self.actor_ctx, int(sale["id"]))
        lines = self._loaded_sale["lines"]
        self.lines_table.setRowCount(len(lines))
        for idx, ln in enumerate(lines):
            self.lines_table.setItem(idx, 0, QTableWidgetItem(str(ln["id"])))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(f"{ln['sku']} — {ln['name_en']}"))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(f"{int(ln['qty_milli'])/1000:.3f} {ln['unit_code']}"))
            self.lines_table.setItem(idx, 3, QTableWidgetItem("0"))
            disp = QComboBox()
            disp.addItems(["RESTOCK", "DAMAGED"])
            self.lines_table.setCellWidget(idx, 4, disp)
            self.lines_table.setItem(idx, 5, QTableWidgetItem(""))

    def _on_process(self) -> None:
        if self._loaded_sale is None:
            return
        req_lines: list[SaleReturnLineInput] = []
        for idx in range(self.lines_table.rowCount()):
            qty_txt = self.lines_table.item(idx, 3).text().strip()
            if not qty_txt or qty_txt in ("0", "0.0", "0.000"):
                continue
            sl_id = int(self.lines_table.item(idx, 0).text())
            disp_w = self.lines_table.cellWidget(idx, 4)
            disp = disp_w.currentText() if isinstance(disp_w, QComboBox) else "RESTOCK"
            meas_txt = self.lines_table.item(idx, 5).text().strip()
            req_lines.append(
                SaleReturnLineInput(
                    sale_line_id=sl_id,
                    qty=qty_txt,
                    disposition=disp,
                    measured_length=meas_txt if meas_txt else None,
                )
            )
        creds = None
        try:
            res = self.return_service.create_sale_return(
                self.actor_ctx,
                sale_id=int(self._loaded_sale["id"]),
                lines=req_lines,
                settlement_mode=self.mode_combo.currentText(),
                reason=self.reason_edit.text(),
            )
            QMessageBox.information(
                self, "Return Posted", f"{res.return_no} posted. Refund: {self._fmt(res.refund_total_paisa)}"
            )
        except BedsheetPOSError as exc:
            if "Manager PIN" in str(exc):
                pin_dlg = ManagerPinDialog(
                    self.auth_service, action_label="Approve Restricted Sale Return", required_permission="pos.approve_return", parent=self
                )
                if pin_dlg.exec() == pin_dlg.DialogCode.Accepted:
                    creds = (pin_dlg.username_edit.text().strip(), pin_dlg.pin_edit.text().strip())
                    try:
                        res = self.return_service.create_sale_return(
                            self.actor_ctx,
                            sale_id=int(self._loaded_sale["id"]),
                            lines=req_lines,
                            settlement_mode=self.mode_combo.currentText(),
                            approver_pin_creds=creds,
                            reason=self.reason_edit.text(),
                        )
                        QMessageBox.information(
                            self, "Return Posted", f"{res.return_no} posted. Refund: {self._fmt(res.refund_total_paisa)}"
                        )
                        return
                    except BedsheetPOSError as exc2:
                        show_error_dialog(self, exc2, title="Return Failed")
                        return
            show_error_dialog(self, exc, title="Return Failed")
