"""SCR-21: Custom Stitching & Tailoring Work Orders Board."""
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
from app.services.order_service import OrderService, StitchingLineInput
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class StitchingScreen(QWidget):
    """SCR-21: Manage tailoring jobs (STCH-1001+), fabric issuance, and stage progression."""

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
        self._jobs: list[dict[str, Any]] = []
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
        new_btn = QPushButton("Create Stitching Job")
        new_btn.clicked.connect(self._on_create)
        prog_btn = QPushButton("Mark In Progress")
        prog_btn.clicked.connect(lambda: self._on_status("IN_PROGRESS"))
        ready_btn = QPushButton("Mark Ready")
        ready_btn.clicked.connect(lambda: self._on_status("READY"))
        deliv_btn = QPushButton("Mark Delivered")
        deliv_btn.clicked.connect(lambda: self._on_status("DELIVERED"))
        top.addWidget(new_btn)
        top.addWidget(prog_btn)
        top.addWidget(ready_btn)
        top.addWidget(deliv_btn)
        top.addStretch(1)
        root.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Job No", "Customer", "Due Date", "Labour Charge", "Advance Paid", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._jobs = self.os.list_stitching_orders(self.actor_ctx)
        self.table.setRowCount(len(self._jobs))
        for idx, j in enumerate(self._jobs):
            self.table.setItem(idx, 0, QTableWidgetItem(str(j["job_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(j["customer_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(j.get("due_date") or "")))
            self.table.setItem(idx, 3, QTableWidgetItem(self._fmt(int(j["labour_charge_paisa"]))))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(j["advance_paid_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(str(j["status"])))

    def _on_create(self) -> None:
        customers = [c for c in self.os.list_customers(self.actor_ctx) if int(c["is_walkin"]) == 0]
        if not customers:
            QMessageBox.information(self, "Customer Needed", "Create a named customer before opening a tailoring job.")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("New Stitching Job")
        form = QFormLayout(dlg)
        cust_combo = QComboBox()
        for c in customers:
            cust_combo.addItem(str(c["name"]), int(c["id"]))
        labour_edit = QLineEdit("1500")
        adv_edit = QLineEdit("500")
        form.addRow("Customer:", cust_combo)
        form.addRow("Labour Charge (PKR):", labour_edit)
        form.addRow("Advance Paid (PKR):", adv_edit)
        ok_btn = QPushButton("Create Job")
        ok_btn.clicked.connect(dlg.accept)
        form.addRow(ok_btn)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            labour_p = pkr_to_paisa(labour_edit.text() or "0")
            _, jno = self.os.create_stitching_order(
                self.actor_ctx,
                customer_id=int(cust_combo.currentData()),
                lines=[StitchingLineInput(line_kind="LABOUR", rate_paisa=labour_p)],
                labour_charge_paisa=labour_p,
                advance_paid_paisa=pkr_to_paisa(adv_edit.text() or "0"),
            )
            self.reload()
            QMessageBox.information(self, "Job Created", f"Stitching Job {jno} opened.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Create Job Failed")

    def _on_status(self, st: str) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._jobs)):
            return
        try:
            self.os.update_stitching_status(self.actor_ctx, int(self._jobs[row]["id"]), st)
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Status Update Failed")
