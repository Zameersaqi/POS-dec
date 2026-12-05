"""Operational Expenses Screen (SCR-24)."""
from __future__ import annotations

from datetime import date

from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.services.auth_service import AuthService, SecurityContext
from app.services.cash_service import CashAndStocktakeService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog


class ExpensesScreen(QWidget):
    """SCR-24: Record and filter daily operational expenses from Cash Drawer or Bank."""

    def __init__(
        self,
        *,
        cash_service: CashAndStocktakeService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cash_service = cash_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("Operational Expenses (SCR-24)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        entry_box = QGroupBox("Record New Expense")
        ev = QVBoxLayout(entry_box)
        form = QFormLayout()

        self.cat_combo = QComboBox()
        cat_row = QHBoxLayout()
        cat_row.addWidget(self.cat_combo, 1)
        add_cat_btn = QPushButton("+ Category")
        add_cat_btn.clicked.connect(self._on_add_category)
        cat_row.addWidget(add_cat_btn)
        form.addRow("Category:", cat_row)

        self.amount_edit = QLineEdit()
        self.amount_edit.setPlaceholderText("PKR e.g. 1500")
        self.source_combo = QComboBox()
        self.source_combo.addItems(["CASH", "BANK"])
        self.date_edit = QLineEdit(date.today().isoformat())
        self.ref_edit = QLineEdit()
        self.desc_edit = QLineEdit()

        form.addRow("Amount (PKR):", self.amount_edit)
        form.addRow("Paid From:", self.source_combo)
        form.addRow("Expense Date:", self.date_edit)
        form.addRow("Reference / Slip No:", self.ref_edit)
        form.addRow("Description:", self.desc_edit)
        ev.addLayout(form)

        save_btn = QPushButton("Post Expense")
        save_btn.setVisible(self.actor_ctx.has_permission("expenses.create"))
        save_btn.clicked.connect(self._on_save_expense)
        ev.addWidget(save_btn)
        layout.addWidget(entry_box)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Expense No", "Date", "Category", "Source", "Amount", "Reference", "Description"]
        )
        layout.addWidget(self.table, 1)

    def _load_categories(self) -> None:
        self.cat_combo.clear()
        for c in self.cash_service.list_expense_categories(self.actor_ctx):
            self.cat_combo.addItem(c["name"], int(c["id"]))

    def refresh(self) -> None:
        try:
            self._load_categories()
            sym = str(self.settings_service.get("reg.currency_symbol"))
            dec = int(self.settings_service.get("reg.currency_decimals"))
            rows = self.cash_service.list_expenses(self.actor_ctx)
            self.table.setRowCount(0)
            for e in rows:
                r = self.table.rowCount()
                self.table.insertRow(r)
                self.table.setItem(r, 0, QTableWidgetItem(e["expense_no"]))
                self.table.setItem(r, 1, QTableWidgetItem(e["expense_date"]))
                self.table.setItem(r, 2, QTableWidgetItem(e["category_name"]))
                self.table.setItem(r, 3, QTableWidgetItem(e["source"]))
                self.table.setItem(r, 4, QTableWidgetItem(format_money_pkr(e["amount_paisa"], symbol=sym, decimals=dec)))
                self.table.setItem(r, 5, QTableWidgetItem(e["reference_no"]))
                self.table.setItem(r, 6, QTableWidgetItem(e["description"]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_add_category(self) -> None:
        name, ok = QInputDialog.getText(self, "New Expense Category", "Category Name:")
        if not ok or not name.strip():
            return
        try:
            self.cash_service.create_expense_category(self.actor_ctx, name.strip())
            self._load_categories()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_save_expense(self) -> None:
        cid = self.cat_combo.currentData()
        if cid is None:
            return
        try:
            amt = pkr_to_paisa(self.amount_edit.text().strip() or "0")
            thresh = int(self.settings_service.get("exp.manager_approval_above_paisa"))
            approver: SecurityContext | None = None
            if thresh > 0 and amt > thresh and not self.actor_ctx.has_permission("cash.approve_variance"):
                dlg = ManagerPinDialog(
                    self.auth_service,
                    action_label="Approve Expense Above Threshold",
                    required_permission="cash.approve_variance",
                    parent=self,
                )
                if dlg.exec() != ManagerPinDialog.DialogCode.Accepted or dlg.approver_ctx is None:
                    return
                approver = dlg.approver_ctx

            exp = self.cash_service.record_expense(
                self.actor_ctx,
                category_id=int(cid),
                amount_paisa=amt,
                source=self.source_combo.currentText(),
                expense_date=self.date_edit.text().strip() or None,
                reference_no=self.ref_edit.text().strip(),
                description=self.desc_edit.text().strip(),
                approver_ctx=approver,
            )
            QMessageBox.information(self, "Expense Posted", f"Posted {exp['expense_no']}.")
            self.amount_edit.clear()
            self.ref_edit.clear()
            self.desc_edit.clear()
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)
