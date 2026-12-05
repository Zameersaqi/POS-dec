"""SCR-18: Customer Khata Ledger, Versioned Measurements & Receipts Screen."""
from __future__ import annotations

import json

from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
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
from app.services.order_service import OrderService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class CustomerLedgerScreen(QWidget):
    """SCR-18: View customer balance/measurements and record Khata payment receipts (RCP-1001+)."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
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
        top.addWidget(QLabel("Customer:"))
        self.cust_combo = QComboBox()
        self.cust_combo.currentIndexChanged.connect(self._on_customer_changed)
        top.addWidget(self.cust_combo, 1)
        self.bal_lbl = QLabel("Receivable: Rs. 0")
        self.bal_lbl.setStyleSheet("font-weight: 700;")
        top.addWidget(self.bal_lbl)
        root.addLayout(top)

        pay_form = QFormLayout()
        self.amt_edit = QLineEdit()
        self.src_combo = QComboBox()
        self.src_combo.addItems(["CASH", "BANK", "WALLET"])
        self.ref_edit = QLineEdit()
        pay_btn = QPushButton("Record Khata Receipt")
        pay_btn.clicked.connect(self._on_receive_payment)
        pay_form.addRow("Payment Amount (PKR):", self.amt_edit)
        pay_form.addRow("Source:", self.src_combo)
        pay_form.addRow("Reference:", self.ref_edit)
        pay_form.addRow(pay_btn)
        root.addLayout(pay_form)

        self.meas_table = QTableWidget(0, 4)
        self.meas_table.setHorizontalHeaderLabels(["ID", "Template", "Version", "Measurements"])
        root.addWidget(self.meas_table, 1)

    def reload(self) -> None:
        self.cust_combo.clear()
        for c in self.os.list_customers(self.actor_ctx):
            if int(c["is_walkin"]) == 0:
                self.cust_combo.addItem(f"{c['name']} ({c['phone']})", int(c["id"]))
        self._on_customer_changed()

    def _on_customer_changed(self) -> None:
        cid = self.cust_combo.currentData()
        if cid is None:
            self.bal_lbl.setText("Receivable: Rs. 0")
            self.meas_table.setRowCount(0)
            return
        cust = self.os.get_customer(self.actor_ctx, int(cid))
        self.bal_lbl.setText(f"Receivable: {self._fmt(int(cust.get('receivable_paisa') or 0))} | Points: {cust.get('loyalty_points', 0)}")
        meas = self.os.list_measurements(self.actor_ctx, int(cid))
        self.meas_table.setRowCount(len(meas))
        for idx, m in enumerate(meas):
            self.meas_table.setItem(idx, 0, QTableWidgetItem(str(m["id"])))
            self.meas_table.setItem(idx, 1, QTableWidgetItem(str(m["template_type"])))
            self.meas_table.setItem(idx, 2, QTableWidgetItem(f"v{m['version']}"))
            self.meas_table.setItem(idx, 3, QTableWidgetItem(json.dumps(m["measurements"])))

    def _on_receive_payment(self) -> None:
        cid = self.cust_combo.currentData()
        if cid is None:
            return
        try:
            _, rcp = self.os.receive_customer_payment(
                self.actor_ctx,
                customer_id=int(cid),
                amount_paisa=pkr_to_paisa(self.amt_edit.text() or "0"),
                source=self.src_combo.currentText(),
                reference_no=self.ref_edit.text(),
            )
            self.amt_edit.clear()
            self.ref_edit.clear()
            self._on_customer_changed()
            QMessageBox.information(self, "Receipt Posted", f"Customer Receipt {rcp} posted.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Receipt Failed")
