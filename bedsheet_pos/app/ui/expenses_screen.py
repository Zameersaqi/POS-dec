"""Operational Expenses Screen (SCR-24)."""
from __future__ import annotations

from datetime import date

from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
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

        # Filter bar
        filt_bar = QHBoxLayout()
        filt_bar.addWidget(QLabel("From (YYYY-MM-DD):"))
        self.from_edit = QLineEdit()
        self.from_edit.setPlaceholderText("YYYY-MM-DD (optional)")
        self.from_edit.setMaximumWidth(140)
        filt_bar.addWidget(self.from_edit)

        filt_bar.addWidget(QLabel("To:"))
        self.to_edit = QLineEdit()
        self.to_edit.setPlaceholderText("YYYY-MM-DD (optional)")
        self.to_edit.setMaximumWidth(140)
        filt_bar.addWidget(self.to_edit)

        filt_bar.addWidget(QLabel("Category:"))
        self.filter_cat_combo = QComboBox()
        self.filter_cat_combo.currentIndexChanged.connect(self._apply_list)
        filt_bar.addWidget(self.filter_cat_combo)

        apply_btn = QPushButton("Filter")
        apply_btn.clicked.connect(self._apply_list)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self._on_clear_filters)
        filt_bar.addWidget(apply_btn)
        filt_bar.addWidget(clear_btn)
        filt_bar.addStretch(1)

        self.total_lbl = QLabel("Filtered Total: Rs. 0 (0 entries)")
        self.total_lbl.setStyleSheet("font-weight: bold;")
        filt_bar.addWidget(self.total_lbl)
        layout.addLayout(filt_bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Expense No", "Date", "Category", "Source", "Amount", "Reference", "Description"]
        )
        hdr = self.table.horizontalHeader()
        for col in (0, 1, 2, 3, 4, 5):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)

    def _load_categories(self) -> None:
        cats = self.cash_service.list_expense_categories(self.actor_ctx)
        prev_entry = self.cat_combo.currentData()
        prev_filt = self.filter_cat_combo.currentData()

        self.cat_combo.clear()
        self.filter_cat_combo.blockSignals(True)
        self.filter_cat_combo.clear()
        self.filter_cat_combo.addItem("All Categories", None)
        for c in cats:
            cid = int(c["id"])
            self.cat_combo.addItem(c["name"], cid)
            self.filter_cat_combo.addItem(c["name"], cid)
        if prev_entry is not None:
            idx = self.cat_combo.findData(prev_entry)
            if idx >= 0:
                self.cat_combo.setCurrentIndex(idx)
        if prev_filt is not None:
            idx = self.filter_cat_combo.findData(prev_filt)
            if idx >= 0:
                self.filter_cat_combo.setCurrentIndex(idx)
        self.filter_cat_combo.blockSignals(False)

    def _on_clear_filters(self) -> None:
        self.from_edit.clear()
        self.to_edit.clear()
        self.filter_cat_combo.setCurrentIndex(0)
        self._apply_list()

    def _apply_list(self) -> None:
        try:
            sym = str(self.settings_service.get("reg.currency_symbol"))
            dec = int(self.settings_service.get("reg.currency_decimals"))
            d_from = self.from_edit.text().strip() or None
            d_to = self.to_edit.text().strip() or None
            cat_id = self.filter_cat_combo.currentData()
            rows = self.cash_service.list_expenses(
                self.actor_ctx,
                date_from=d_from,
                date_to=d_to,
                category_id=int(cat_id) if cat_id is not None else None,
            )
            self.table.setRowCount(0)
            total_paisa = 0
            for e in rows:
                total_paisa += int(e["amount_paisa"])
                r = self.table.rowCount()
                self.table.insertRow(r)
                self.table.setItem(r, 0, QTableWidgetItem(e["expense_no"]))
                self.table.setItem(r, 1, QTableWidgetItem(e["expense_date"]))
                self.table.setItem(r, 2, QTableWidgetItem(e["category_name"]))
                self.table.setItem(r, 3, QTableWidgetItem(e["source"]))
                self.table.setItem(r, 4, QTableWidgetItem(format_money_pkr(e["amount_paisa"], symbol=sym, decimals=dec)))
                self.table.setItem(r, 5, QTableWidgetItem(e["reference_no"]))
                self.table.setItem(r, 6, QTableWidgetItem(e["description"]))
            self.total_lbl.setText(
                f"Filtered Total: {format_money_pkr(total_paisa, symbol=sym, decimals=dec)} ({len(rows)} entries)"
            )
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Filter Expenses Failed")

    def refresh(self) -> None:
        try:
            self._load_categories()
            self._apply_list()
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
