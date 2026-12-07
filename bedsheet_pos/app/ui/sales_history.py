"""SCR-13: Posted Sales Invoices History, Master-Detail Inspector, True Preview, Reprint, Return Link & Void."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QKeySequence, QShortcut, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.domain.money import format_money_pkr
from app.domain.quantity import format_qty_milli
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.services.auth_service import AuthService, SecurityContext
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class SalesHistoryScreen(QWidget):
    """SCR-13: Search/filter posted & voided invoices, inspect lines/tenders/returns, preview/reprint, or void."""

    def __init__(
        self,
        *,
        sales_service: SalesService,
        auth_service: AuthService,
        settings_service: SettingsService,
        print_manager: PrintManager | None = None,
        actor_ctx: SecurityContext,
        on_open_return: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.sales_service = sales_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.pm = print_manager
        self.actor_ctx = actor_ctx
        self.on_open_return = on_open_return
        self._all_sales: list[dict[str, Any]] = []
        self._filtered_sales: list[dict[str, Any]] = []
        self._selected_sale_detail: dict[str, Any] | None = None

        self._build_ui()
        self.reload()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.reload()

    def refresh(self) -> None:
        self.reload()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Filter & Action Toolbar
        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search by Invoice No (INV-...), Customer Name, or Phone...")
        self.search_edit.textChanged.connect(lambda _t: self.reload())
        top.addWidget(self.search_edit, 2)

        top.addWidget(QLabel("Status:"))
        self.status_combo = QComboBox()
        self.status_combo.addItems(["ALL", "POSTED", "VOIDED"])
        self.status_combo.currentTextChanged.connect(lambda _t: self._apply_filters())
        top.addWidget(self.status_combo)

        refresh_btn = QPushButton("Refresh (F5)")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(refresh_btn)

        self.preview_btn = QPushButton("True Preview [DUPLICATE]")
        self.preview_btn.clicked.connect(lambda: self._on_preview("POS_RECEIPT"))
        self.reprint_btn = QPushButton("Reprint Receipt")
        self.reprint_btn.clicked.connect(lambda: self._on_reprint("POS_RECEIPT"))
        self.a4_btn = QPushButton("A4 Invoice Preview/Print")
        self.a4_btn.clicked.connect(self._on_a4_action)
        self.return_btn = QPushButton("Process Return ->")
        self.return_btn.clicked.connect(self._on_process_return)
        self.void_btn = QPushButton("Void Sale")
        self.void_btn.setStyleSheet("color: #B91C1C; font-weight: 600;")
        self.void_btn.clicked.connect(self._on_void)

        top.addWidget(self.preview_btn)
        top.addWidget(self.reprint_btn)
        top.addWidget(self.a4_btn)
        if self.on_open_return is not None:
            top.addWidget(self.return_btn)
        top.addWidget(self.void_btn)
        root.addLayout(top)

        # Master-Detail Vertical Splitter
        splitter = QSplitter(Qt.Orientation.Vertical)

        # Master Table: Invoices
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "Invoice No",
            "Customer",
            "Tier",
            "Cashier",
            "Subtotal",
            "Grand Total",
            "Paid",
            "Balance",
            "Status",
        ])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3, 4, 5, 6, 7, 8):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemDoubleClicked.connect(lambda _it: self._on_preview("POS_RECEIPT"))
        splitter.addWidget(self.table)

        # Detail Inspector Box
        detail_box = QGroupBox("Selected Invoice Breakdown")
        dlay = QVBoxLayout(detail_box)
        self.detail_header_lbl = QLabel("Select an invoice above to inspect line items, split payments, and return history.")
        self.detail_header_lbl.setWordWrap(True)
        self.detail_header_lbl.setStyleSheet("font-weight: 600; color: #334155;")
        dlay.addWidget(self.detail_header_lbl)

        self.detail_tabs = QTabWidget()

        self.lines_table = QTableWidget(0, 8)
        self.lines_table.setHorizontalHeaderLabels([
            "SKU",
            "Item Description",
            "Qty",
            "Rate",
            "Line Disc",
            "Order Disc",
            "Tax",
            "Line Total",
        ])
        lhdr = self.lines_table.horizontalHeader()
        lhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3, 4, 5, 6, 7):
            lhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.detail_tabs.addTab(self.lines_table, "Line Items")

        self.payments_table = QTableWidget(0, 4)
        self.payments_table.setHorizontalHeaderLabels(["Method", "Code", "Amount", "Reference No"])
        phdr = self.payments_table.horizontalHeader()
        phdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        phdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.payments_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.detail_tabs.addTab(self.payments_table, "Payment Tenders")

        self.returns_table = QTableWidget(0, 4)
        self.returns_table.setHorizontalHeaderLabels(["Return No", "Return Date", "Settlement Mode", "Created At"])
        rhdr = self.returns_table.horizontalHeader()
        rhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        rhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        rhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        rhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.returns_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.detail_tabs.addTab(self.returns_table, "Linked Returns")

        dlay.addWidget(self.detail_tabs, 1)
        splitter.addWidget(detail_box)
        splitter.setSizes([380, 260])
        root.addWidget(splitter, 1)

        QShortcut(QKeySequence("F5"), self, activated=self.reload)
        QShortcut(QKeySequence("Ctrl+P"), self, activated=lambda: self._on_preview("POS_RECEIPT"))

    def reload(self) -> None:
        self._all_sales = self.sales_service.list_sales(self.actor_ctx, query=self.search_edit.text(), limit=300)
        self._apply_filters()

    def _apply_filters(self) -> None:
        st_filter = self.status_combo.currentText()
        if st_filter == "ALL":
            self._filtered_sales = list(self._all_sales)
        else:
            self._filtered_sales = [s for s in self._all_sales if str(s["status"]).upper() == st_filter]

        self.table.setRowCount(len(self._filtered_sales))
        for idx, s in enumerate(self._filtered_sales):
            self.table.setItem(idx, 0, QTableWidgetItem(str(s["invoice_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(s.get("customer_name") or "Walk-In")))
            self.table.setItem(idx, 2, QTableWidgetItem(str(s.get("price_tier") or "RETAIL")))
            self.table.setItem(idx, 3, QTableWidgetItem(str(s.get("cashier_username") or "")))
            for col, key in (
                (4, "subtotal_paisa"),
                (5, "grand_total_paisa"),
                (6, "paid_paisa"),
                (7, "balance_paisa"),
            ):
                it = QTableWidgetItem(self._fmt(int(s[key])))
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(idx, col, it)
            st_item = QTableWidgetItem(str(s["status"]))
            if s["status"] == "VOIDED":
                st_item.setForeground(QColor("#B91C1C"))
            else:
                st_item.setForeground(QColor("#15803D"))
            self.table.setItem(idx, 8, st_item)

        if self._filtered_sales:
            if self.table.currentRow() < 0:
                self.table.selectRow(0)
        else:
            self._clear_details()

    def _clear_details(self) -> None:
        self._selected_sale_detail = None
        self.detail_header_lbl.setText("No matching invoices found.")
        self.lines_table.setRowCount(0)
        self.payments_table.setRowCount(0)
        self.returns_table.setRowCount(0)
        self._update_action_buttons(None)

    def _current_sale_summary(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered_sales):
            return self._filtered_sales[row]
        return None

    def _update_action_buttons(self, sale: dict[str, Any] | None) -> None:
        has_sale = sale is not None
        is_posted = has_sale and str(sale.get("status")) == "POSTED"
        has_pm = self.pm is not None
        self.preview_btn.setEnabled(has_sale and has_pm)
        self.reprint_btn.setEnabled(has_sale and has_pm)
        self.a4_btn.setEnabled(has_sale and has_pm)
        self.void_btn.setEnabled(is_posted)
        self.return_btn.setEnabled(is_posted)

    def _on_selection_changed(self) -> None:
        sale_row = self._current_sale_summary()
        if sale_row is None:
            self._clear_details()
            return
        sale_id = int(sale_row["id"])
        try:
            detail = self.sales_service.get_sale_details(self.actor_ctx, sale_id)
            with self.sales_service.db.read_only() as conn:
                rets = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM sale_returns WHERE sale_id = ? ORDER BY id DESC;",
                        (sale_id,),
                    ).fetchall()
                ]
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Invoice Details")
            return

        self._selected_sale_detail = detail
        self._update_action_buttons(detail)
        self.detail_header_lbl.setText(
            f"Invoice {detail['invoice_no']}  |  Posted: {str(detail['posted_at'])[:19].replace('T', ' ')}  |  "
            f"WS: {detail['workstation_id']}  |  Status: {detail['status']}  |  "
            f"Total Discounts: {self._fmt(int(detail['line_disc_paisa']) + int(detail['order_disc_paisa']))}  |  "
            f"Tax: {self._fmt(int(detail['tax_paisa']))}"
        )

        lines = detail.get("lines") or []
        self.lines_table.setRowCount(len(lines))
        for idx, ln in enumerate(lines):
            desc = f"{ln['name_en']}"
            if ln.get("attribute_signature"):
                desc += f" ({ln['attribute_signature']})"
            if ln.get("roll_code"):
                desc += f" [Roll {ln['roll_code']}]"
            if int(ln.get("price_override") or 0) == 1:
                desc += " *Override"
            qty_txt = f"{format_qty_milli(int(ln['qty_milli']), is_continuous=str(ln['item_type']) == 'ROLL_FABRIC')} {ln['unit_code']}"

            self.lines_table.setItem(idx, 0, QTableWidgetItem(str(ln["sku"])))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(desc))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(qty_txt))
            self.lines_table.setItem(idx, 3, QTableWidgetItem(self._fmt(int(ln["unit_rate_paisa"]))))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(ln["line_disc_paisa"]))))
            self.lines_table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(ln["order_disc_alloc_paisa"]))))
            self.lines_table.setItem(idx, 6, QTableWidgetItem(self._fmt(int(ln["tax_paisa"]))))
            self.lines_table.setItem(idx, 7, QTableWidgetItem(self._fmt(int(ln["line_total_paisa"]))))

        pays = detail.get("payments") or []
        self.payments_table.setRowCount(len(pays))
        for idx, p in enumerate(pays):
            self.payments_table.setItem(idx, 0, QTableWidgetItem(str(p["method_name"])))
            self.payments_table.setItem(idx, 1, QTableWidgetItem(str(p["method_code"])))
            self.payments_table.setItem(idx, 2, QTableWidgetItem(self._fmt(int(p["amount_paisa"]))))
            self.payments_table.setItem(idx, 3, QTableWidgetItem(str(p.get("reference_no") or "")))

        self.returns_table.setRowCount(len(rets))
        for idx, r in enumerate(rets):
            self.returns_table.setItem(idx, 0, QTableWidgetItem(str(r["return_no"])))
            self.returns_table.setItem(idx, 1, QTableWidgetItem(str(r["return_date"])))
            self.returns_table.setItem(idx, 2, QTableWidgetItem(str(r["settlement_mode"])))
            self.returns_table.setItem(idx, 3, QTableWidgetItem(str(r["created_at"])[:19].replace("T", " ")))

    def _on_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if not (0 <= row < len(self._filtered_sales)):
            return
        sale = self._filtered_sales[row]
        menu = QMenu(self)

        if self.pm is not None:
            act_prev = QAction("True Print Preview [DUPLICATE Receipt]", self)
            act_prev.triggered.connect(lambda: self._on_preview("POS_RECEIPT"))
            act_rep = QAction("Reprint POS Receipt", self)
            act_rep.triggered.connect(lambda: self._on_reprint("POS_RECEIPT"))
            act_a4 = QAction("True Preview A4 Invoice", self)
            act_a4.triggered.connect(lambda: self._on_preview("FULL_INVOICE_A4A5"))
            menu.addAction(act_prev)
            menu.addAction(act_rep)
            menu.addAction(act_a4)
            menu.addSeparator()

        if str(sale["status"]) == "POSTED":
            if self.on_open_return is not None:
                act_ret = QAction("Open in Sales Returns (SCR-14)...", self)
                act_ret.triggered.connect(self._on_process_return)
                menu.addAction(act_ret)
            act_void = QAction("Void This Invoice (Manager PIN)...", self)
            act_void.triggered.connect(self._on_void)
            menu.addAction(act_void)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_preview(self, doc_type: str) -> None:
        if self.pm is None:
            QMessageBox.information(self, "Unavailable", "Print Manager is not attached.")
            return
        sale = self._current_sale_summary()
        if sale is None:
            return
        if not self.actor_ctx.has_permission("pos.reprint"):
            QMessageBox.warning(self, "Permission Denied", "Requires 'pos.reprint' permission.")
            return
        try:
            _, preview = self.pm.preview_document(
                document_type=doc_type,
                source_type="SALE",
                source_id=int(sale["id"]),
                reprint=True,
            )
            dlg = PrintPreviewDialog(
                preview,
                on_print_callback=lambda: self._on_reprint(doc_type),
                parent=self,
            )
            dlg.exec()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Preview Failed")

    def _on_a4_action(self) -> None:
        self._on_preview("FULL_INVOICE_A4A5")

    def _on_reprint(self, doc_type: str) -> None:
        if self.pm is None:
            return
        sale = self._current_sale_summary()
        if sale is None:
            return
        try:
            res = self.pm.print_document(
                self.actor_ctx,
                document_type=doc_type,
                source_type="SALE",
                source_id=int(sale["id"]),
                reprint=True,
                async_dispatch=False,
            )
            if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                QMessageBox.warning(
                    self,
                    "Printer Offline / Reprint Failed",
                    f"Print Job #{res.job_id} FAILED ({res.error_code or 'Printer unreachable'}).\n"
                    "You can retry this job later inside Printer Manager (SCR-28) -> Print Queue.",
                )
            else:
                out_note = f"\nSaved to: {res.output_path}" if isinstance(res, PrintDispatchResult) and res.output_path else ""
                QMessageBox.information(
                    self,
                    "Reprint Dispatched",
                    f"Print Job #{res.job_id}: {res.status} [DUPLICATE]{out_note}",
                )
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Reprint Failed")

    def _on_process_return(self) -> None:
        sale = self._current_sale_summary()
        if sale is None or self.on_open_return is None:
            return
        if str(sale["status"]) != "POSTED":
            QMessageBox.warning(self, "Cannot Return", "Returns can only be processed against POSTED invoices.")
            return
        self.on_open_return(str(sale["invoice_no"]))

    def _on_void(self) -> None:
        sale = self._current_sale_summary()
        if sale is None:
            return
        if str(sale["status"]) == "VOIDED":
            QMessageBox.information(self, "Already Voided", f"Invoice {sale['invoice_no']} is already VOIDED.")
            return

        confirm = QMessageBox.question(
            self,
            "Confirm Void Reversal",
            f"Void invoice {sale['invoice_no']} ({self._fmt(int(sale['grand_total_paisa']))})?\n\n"
            "This will permanently mark the invoice VOIDED and atomically reverse stock, fabric roll lengths, "
            "cash drawer movements, and customer loyalty points.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        reason, ok = QInputDialog.getText(
            self, "Void Invoice", f"Enter mandatory void reason for {sale['invoice_no']}:"
        )
        if not ok or not reason.strip():
            return

        creds = None
        if not self.actor_ctx.has_permission("pos.void_sale"):
            pin_dlg = ManagerPinDialog(
                self.auth_service,
                action_label=f"Void Invoice {sale['invoice_no']}",
                required_permission="pos.void_sale",
                parent=self,
            )
            if pin_dlg.exec() != pin_dlg.DialogCode.Accepted:
                return
            creds = (pin_dlg.username_edit.text().strip(), pin_dlg.pin_edit.text().strip())

        try:
            self.sales_service.void_sale(
                self.actor_ctx,
                sale_id=int(sale["id"]),
                reason=reason,
                approver_pin_creds=creds,
            )
            QMessageBox.information(self, "Invoice Voided", f"Invoice {sale['invoice_no']} has been voided cleanly.")
            self.reload()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Void Failed")
