"""SCR-17: Customers Directory & Credit Master Screen."""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QSpinBox,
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


class _CustomerDialog(QDialog):
    def __init__(self, *, customer: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Customer" if customer else "Add Customer")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(str(customer.get("name", "")) if customer else "")
        self.phone_edit = QLineEdit(str(customer.get("phone", "")) if customer else "")
        self.city_edit = QLineEdit(str(customer.get("city", "")) if customer else "")
        self.limit_edit = QLineEdit(
            str(int(customer.get("credit_limit_paisa", 0)) // 100) if customer else "0"
        )
        self.terms_spin = QSpinBox()
        self.terms_spin.setRange(0, 180)
        self.terms_spin.setValue(int(customer.get("payment_terms_days", 0)) if customer else 0)
        form.addRow("Full Name*:", self.name_edit)
        form.addRow("Phone:", self.phone_edit)
        form.addRow("City:", self.city_edit)
        form.addRow("Credit Limit (PKR):", self.limit_edit)
        form.addRow("Payment Terms (Days):", self.terms_spin)
        layout.addLayout(form)
        btns = QHBoxLayout()
        btns.addStretch(1)
        ok_btn = QPushButton("Save Customer")
        ok_btn.clicked.connect(self.accept)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)


class CustomersScreen(QWidget):
    """SCR-17: Customers Master & Khata Receivables summary."""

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
        self._customers: list[dict[str, Any]] = []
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
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search customer by name, phone, or city...")
        self.search_edit.textChanged.connect(lambda _t: self.reload())
        top.addWidget(self.search_edit, 1)
        add_btn = QPushButton("Add Customer")
        add_btn.clicked.connect(self._on_add)
        edit_btn = QPushButton("Edit Selected")
        edit_btn.clicked.connect(self._on_edit)
        top.addWidget(add_btn)
        top.addWidget(edit_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["ID", "Customer Name", "Phone", "City", "Credit Limit", "Khata Receivable"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

    def reload(self) -> None:
        self._customers = self.os.list_customers(self.actor_ctx, query=self.search_edit.text())
        self.table.setRowCount(len(self._customers))
        for idx, c in enumerate(self._customers):
            self.table.setItem(idx, 0, QTableWidgetItem(str(c["id"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(c["name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(c["phone"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(c["city"])))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(c["credit_limit_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(c.get("receivable_paisa") or 0))))

    def _on_add(self) -> None:
        dlg = _CustomerDialog(parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.os.create_customer(
                self.actor_ctx,
                name=dlg.name_edit.text(),
                phone=dlg.phone_edit.text(),
                city=dlg.city_edit.text(),
                credit_limit_paisa=pkr_to_paisa(dlg.limit_edit.text() or "0"),
                payment_terms_days=dlg.terms_spin.value(),
            )
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Add Customer Failed")

    def _on_edit(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._customers)):
            return
        c = self._customers[row]
        dlg = _CustomerDialog(customer=c, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.os.update_customer(
                self.actor_ctx,
                int(c["id"]),
                name=dlg.name_edit.text(),
                phone=dlg.phone_edit.text(),
                city=dlg.city_edit.text(),
                credit_limit_paisa=pkr_to_paisa(dlg.limit_edit.text() or "0"),
                payment_terms_days=dlg.terms_spin.value(),
            )
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Update Customer Failed")
