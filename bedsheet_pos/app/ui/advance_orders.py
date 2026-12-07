"""SCR-20: Advance Sales Orders & Bridal Bookings Screen."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.domain.quantity import format_qty_milli
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.services.auth_service import SecurityContext
from app.services.order_service import OrderService, SalesOrderLineInput
from app.services.product_service import ProductService
from app.services.sales_service import TenderInput
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class CreateAdvanceOrderDialog(QDialog):
    """Multi-line Advance Booking / Bridal Order dialog with promised date & deposit options."""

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
        self.created_order_no: str = ""
        self._variants = self.prod_service.search_variants(self.actor_ctx, query="", include_inactive=False)
        self._customers = self.os.list_customers(self.actor_ctx, active_only=True)
        self._lines: list[dict[str, Any]] = []
        self.setWindowTitle("New Multi-Line Advance Booking")
        self.setMinimumSize(760, 560)
        self._build_ui()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()

        self.cust_combo = QComboBox()
        for c in self._customers:
            phone = f" ({c['phone']})" if c.get("phone") else ""
            self.cust_combo.addItem(f"{c['name']}{phone}", int(c["id"]))
        form.addRow("Customer *:", self.cust_combo)

        default_prom = date.today() + timedelta(days=7)
        self.promised_edit = QDateEdit()
        self.promised_edit.setCalendarPopup(True)
        self.promised_edit.setDisplayFormat("yyyy-MM-dd")
        self.promised_edit.setDate(QDate(default_prom.year, default_prom.month, default_prom.day))
        form.addRow("Promised Delivery Date:", self.promised_edit)

        self.dep_edit = QLineEdit("0")
        form.addRow("Advance Deposit (PKR):", self.dep_edit)

        self.cash_dep_chk = QCheckBox("Record Advance Deposit in Open Cash Drawer Shift")
        self.cash_dep_chk.setChecked(True)
        form.addRow("", self.cash_dep_chk)

        self.res_chk = QCheckBox("Soft-reserve Sellable Stock on Booking")
        self.res_chk.setChecked(bool(self.settings_service.get("orders.reserve_stock_default")))
        form.addRow("", self.res_chk)
        root.addLayout(form)

        # Item adder row
        add_box = QGroupBox("Add Booking Item")
        add_lay = QHBoxLayout(add_box)

        self.var_combo = QComboBox()
        for v in self._variants:
            self.var_combo.addItem(f"{v['sku']} — {v['name_en']} ({v.get('attribute_signature') or 'Std'})", v)
        self.var_combo.currentIndexChanged.connect(self._on_variant_changed)
        add_lay.addWidget(self.var_combo, 3)

        self.qty_edit = QLineEdit("1")
        self.qty_edit.setMaximumWidth(80)
        add_lay.addWidget(QLabel("Qty:"))
        add_lay.addWidget(self.qty_edit)

        self.rate_edit = QLineEdit("0")
        self.rate_edit.setMaximumWidth(110)
        add_lay.addWidget(QLabel("Agreed Rate (PKR):"))
        add_lay.addWidget(self.rate_edit)

        add_btn = QPushButton("+ Add Item")
        add_btn.clicked.connect(self._on_add_line)
        add_lay.addWidget(add_btn)
        root.addWidget(add_box)

        self._on_variant_changed()

        self.lines_table = QTableWidget(0, 5)
        self.lines_table.setHorizontalHeaderLabels(["SKU", "Product", "Qty", "Agreed Rate", "Line Total"])
        hdr = self.lines_table.horizontalHeader()
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (0, 2, 3, 4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.lines_table, 1)

        bottom = QHBoxLayout()
        rem_btn = QPushButton("Remove Selected Line")
        rem_btn.clicked.connect(self._on_remove_line)
        bottom.addWidget(rem_btn)

        self.total_lbl = QLabel("Order Total: Rs. 0")
        self.total_lbl.setStyleSheet("font-weight: bold; font-size: 14px;")
        bottom.addWidget(self.total_lbl)
        bottom.addStretch(1)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Book Advance Order")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_save)
        bottom.addWidget(cancel_btn)
        bottom.addWidget(save_btn)
        root.addLayout(bottom)

    def _on_variant_changed(self) -> None:
        v = self.var_combo.currentData()
        if isinstance(v, dict):
            rate_p = int(v.get("retail_price_paisa") or 0)
            self.rate_edit.setText(f"{Decimal(rate_p) / Decimal('100'):.2f}".rstrip("0").rstrip("."))

    def _on_add_line(self) -> None:
        v = self.var_combo.currentData()
        if not isinstance(v, dict):
            return
        try:
            qty_dec = Decimal(self.qty_edit.text().strip() or "0")
            if qty_dec <= 0:
                QMessageBox.warning(self, "Invalid Quantity", "Quantity must be positive.")
                return
            rate_p = pkr_to_paisa(self.rate_edit.text().strip() or "0")
            lt = max(0, int((qty_dec * Decimal(rate_p)).to_integral_value()))
            self._lines.append(
                {
                    "variant_id": int(v["id"]),
                    "sku": str(v["sku"]),
                    "name": str(v["name_en"]),
                    "qty_str": self.qty_edit.text().strip(),
                    "rate_paisa": rate_p,
                    "line_total_paisa": lt,
                }
            )
            self._render_lines()
            self.qty_edit.setText("1")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Add Order Item")

    def _on_remove_line(self) -> None:
        row = self.lines_table.currentRow()
        if 0 <= row < len(self._lines):
            self._lines.pop(row)
            self._render_lines()

    def _render_lines(self) -> None:
        self.lines_table.setRowCount(len(self._lines))
        grand = 0
        for idx, ln in enumerate(self._lines):
            grand += int(ln["line_total_paisa"])
            self.lines_table.setItem(idx, 0, QTableWidgetItem(ln["sku"]))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(ln["name"]))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(ln["qty_str"]))
            self.lines_table.setItem(idx, 3, QTableWidgetItem(self._fmt(int(ln["rate_paisa"]))))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(ln["line_total_paisa"]))))
        self.total_lbl.setText(f"Order Total: {self._fmt(grand)}")

    def _on_save(self) -> None:
        if not self._lines:
            QMessageBox.warning(self, "Items Required", "Add at least one item before booking.")
            return
        try:
            line_inputs = [
                SalesOrderLineInput(
                    variant_id=int(ln["variant_id"]),
                    qty=ln["qty_str"],
                    agreed_rate_paisa=int(ln["rate_paisa"]),
                )
                for ln in self._lines
            ]
            _, ono = self.os.create_sales_order(
                self.actor_ctx,
                customer_id=int(self.cust_combo.currentData()),
                lines=line_inputs,
                promised_date=self.promised_edit.date().toString("yyyy-MM-dd"),
                reserve_stock=self.res_chk.isChecked(),
                deposit_paisa=pkr_to_paisa(self.dep_edit.text().strip() or "0"),
                deposit_is_cash=self.cash_dep_chk.isChecked(),
            )
            self.created_order_no = ono
            self.accept()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Booking Failed")


class CompleteAdvanceOrderDialog(QDialog):
    """Collect settlement tender and show Order Total vs Prior Deposit before billing."""

    TENDERS = (
        ("CASH", "Cash"),
        ("BANK_TRANSFER", "Bank Transfer"),
        ("MANUAL_CARD", "Card (POS Terminal)"),
        ("MOBILE_WALLET", "Mobile Wallet (JazzCash/EasyPaisa)"),
        ("CUSTOMER_CREDIT", "Customer Credit (Khata)"),
        ("STORE_CREDIT", "Store Credit Voucher"),
    )

    def __init__(
        self,
        *,
        order_no: str,
        order_total_paisa: int,
        deposit_paisa: int,
        fmt_fn: Any,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Complete & Bill Order {order_no}")
        self.setMinimumWidth(450)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Order Number:", QLabel(order_no))
        form.addRow("Full Order Invoice Total:", QLabel(fmt_fn(order_total_paisa)))
        form.addRow("Prior Advance Deposit Recorded:", QLabel(fmt_fn(deposit_paisa)))
        net_due = max(0, order_total_paisa - deposit_paisa)
        form.addRow("Net Balance Reference:", QLabel(fmt_fn(net_due)))

        info = QLabel(
            "Note: Completing the advance order posts a full sales invoice for the Order Total above. "
            "Adjust the settlement tender method below before posting."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #475569; font-size: 11px;")
        lay.addLayout(form)
        lay.addWidget(info)

        t_form = QFormLayout()
        self.method_combo = QComboBox()
        for code, label in self.TENDERS:
            self.method_combo.addItem(label, code)
        t_form.addRow("Settlement Method *:", self.method_combo)

        pkr_default = f"{Decimal(order_total_paisa) / Decimal('100'):.2f}".rstrip("0").rstrip(".")
        self.amount_edit = QLineEdit(pkr_default or "0")
        t_form.addRow("Invoice Tender Amount (PKR) *:", self.amount_edit)

        self.ref_edit = QLineEdit()
        self.ref_edit.setPlaceholderText("Required for Bank Transfer / Card / Wallet")
        t_form.addRow("Reference No:", self.ref_edit)
        lay.addLayout(t_form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Complete Order & Post Invoice")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)


class AdvanceOrdersScreen(QWidget):
    """SCR-20: Book multi-line advance orders (SO-1001+), inspect items, print slips, and settle/bill."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        product_service: ProductService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.prod_service = product_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.print_manager = print_manager
        self._orders: list[dict[str, Any]] = []
        self._filtered_orders: list[dict[str, Any]] = []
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
        self.search_edit.setPlaceholderText("Search Order No or Customer...")
        self.search_edit.textChanged.connect(self._render_table)
        top.addWidget(self.search_edit, 2)

        top.addWidget(QLabel("Status:"))
        self.status_combo = QComboBox()
        self.status_combo.addItems(["ALL", "BOOKED", "COMPLETED", "CANCELLED"])
        self.status_combo.currentIndexChanged.connect(self._render_table)
        top.addWidget(self.status_combo)

        new_btn = QPushButton("+ New Advance Booking")
        new_btn.clicked.connect(self._on_create)
        complete_btn = QPushButton("Complete & Bill Selected")
        complete_btn.clicked.connect(self._on_complete)
        cancel_btn = QPushButton("Cancel Selected")
        cancel_btn.clicked.connect(self._on_cancel)
        top.addWidget(new_btn)
        top.addWidget(complete_btn)
        top.addWidget(cancel_btn)

        if self.print_manager is not None:
            print_btn = QPushButton("Print / Preview Slip")
            print_btn.clicked.connect(self._on_print_slip)
            top.addWidget(print_btn)

        ref_btn = QPushButton("Refresh")
        ref_btn.clicked.connect(self.reload)
        top.addWidget(ref_btn)
        root.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Vertical)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Order No", "Customer", "Promised Date", "Reserved?", "Deposit", "Status"])
        hdr = self.table.horizontalHeader()
        for col in (0, 2, 3, 4, 5):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._load_selected_lines)
        splitter.addWidget(self.table)

        detail_box = QGroupBox("Selected Advance Order Line Items")
        dl = QVBoxLayout(detail_box)
        self.detail_lbl = QLabel("Select an advance order above to inspect booked items and balance.")
        self.detail_lbl.setStyleSheet("font-weight: 600;")
        dl.addWidget(self.detail_lbl)

        self.lines_table = QTableWidget(0, 6)
        self.lines_table.setHorizontalHeaderLabels(["SKU", "Product", "Qty", "Unit", "Agreed Rate", "Line Total"])
        lh = self.lines_table.horizontalHeader()
        for col in (0, 2, 3, 4, 5):
            lh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        dl.addWidget(self.lines_table)

        splitter.addWidget(detail_box)
        splitter.setSizes([380, 240])
        root.addWidget(splitter, 1)

    def refresh(self) -> None:
        self.reload()

    def reload(self) -> None:
        try:
            self._orders = self.os.list_sales_orders(self.actor_ctx)
            self._render_table()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Advance Orders")

    def _render_table(self) -> None:
        q_txt = self.search_edit.text().strip().lower()
        st = self.status_combo.currentText()
        self._filtered_orders = []
        for o in self._orders:
            if st != "ALL" and str(o["status"]).upper() != st:
                continue
            if q_txt and (
                q_txt not in str(o["order_no"]).lower()
                and q_txt not in str(o.get("customer_name") or "").lower()
            ):
                continue
            self._filtered_orders.append(o)

        self.table.setRowCount(len(self._filtered_orders))
        for idx, o in enumerate(self._filtered_orders):
            self.table.setItem(idx, 0, QTableWidgetItem(str(o["order_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(o["customer_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(o.get("promised_date") or "")))
            self.table.setItem(idx, 3, QTableWidgetItem("YES" if int(o["reserve_stock"]) == 1 else "NO"))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(o["deposit_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(str(o["status"])))

        if self._filtered_orders:
            if self.table.currentRow() < 0:
                self.table.selectRow(0)
            self._load_selected_lines()
        else:
            self.lines_table.setRowCount(0)
            self.detail_lbl.setText("No matching advance orders found.")

    def _current_order(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered_orders):
            return self._filtered_orders[row]
        return None

    def _load_selected_lines(self) -> None:
        o = self._current_order()
        if o is None:
            self.lines_table.setRowCount(0)
            return
        try:
            with self.os.db.read_only() as conn:
                full = self.os.repo.get_sales_order(conn, int(o["id"]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Order Items")
            return
        if full is None:
            self.lines_table.setRowCount(0)
            return

        lines = full.get("lines") or []
        self.lines_table.setRowCount(len(lines))
        order_total = 0
        for idx, ln in enumerate(lines):
            lt = int((int(ln["qty_milli"]) * int(ln["agreed_rate_paisa"])) // 1000)
            order_total += lt
            self.lines_table.setItem(idx, 0, QTableWidgetItem(str(ln["sku"])))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(str(ln["name_en"])))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(format_qty_milli(int(ln["qty_milli"]))))
            self.lines_table.setItem(idx, 3, QTableWidgetItem(str(ln["unit_code"])))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(ln["agreed_rate_paisa"]))))
            self.lines_table.setItem(idx, 5, QTableWidgetItem(self._fmt(lt)))

        dep = int(full["deposit_paisa"])
        rem = max(0, order_total - dep)
        self.detail_lbl.setText(
            f"{full['order_no']} | Customer: {full['customer_name']} | Order Total: {self._fmt(order_total)} | "
            f"Deposit Paid: {self._fmt(dep)} | Net Remaining Ref: {self._fmt(rem)}"
        )

    def _on_create(self) -> None:
        try:
            variants = self.prod_service.search_variants(self.actor_ctx, query="", include_inactive=False)
            customers = self.os.list_customers(self.actor_ctx, active_only=True)
            if not variants or not customers:
                QMessageBox.information(self, "Missing Data", "Ensure at least one active product variant and customer exist.")
                return
            dlg = CreateAdvanceOrderDialog(
                order_service=self.os,
                product_service=self.prod_service,
                settings_service=self.settings_service,
                actor_ctx=self.actor_ctx,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.reload()
                QMessageBox.information(self, "Booked", f"Order {dlg.created_order_no} created.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Booking Failed")

    def _on_complete(self) -> None:
        o = self._current_order()
        if o is None:
            return
        try:
            with self.os.db.read_only() as conn:
                full = self.os.repo.get_sales_order(conn, int(o["id"]))
            if full is None:
                return
            total = max(0, sum(int((int(ln["qty_milli"]) * int(ln["agreed_rate_paisa"])) // 1000) for ln in full["lines"]))
            dlg = CompleteAdvanceOrderDialog(
                order_no=str(full["order_no"]),
                order_total_paisa=total,
                deposit_paisa=int(full["deposit_paisa"]),
                fmt_fn=self._fmt,
                parent=self,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            tender_amt = pkr_to_paisa(dlg.amount_edit.text().strip() or "0")
            res = self.os.complete_sales_order(
                self.actor_ctx,
                order_id=int(o["id"]),
                tenders=[
                    TenderInput(
                        method_code=str(dlg.method_combo.currentData()),
                        amount_paisa=tender_amt,
                        reference_no=dlg.ref_edit.text().strip(),
                    )
                ],
            )
            self.reload()
            QMessageBox.information(self, "Order Completed", f"Invoice {res.invoice_no} posted.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Complete Failed")

    def _on_cancel(self) -> None:
        o = self._current_order()
        if o is None:
            return
        confirm = QMessageBox.question(
            self,
            "Cancel Advance Order",
            f"Cancel order {o['order_no']} for {o['customer_name']}?\nAny soft-reserved sellable stock will be released.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        reason, ok = QInputDialog.getText(
            self, "Cancellation Reason", f"Reason for cancelling {o['order_no']}:", text="Customer cancelled"
        )
        if not ok:
            return
        try:
            self.os.cancel_sales_order(self.actor_ctx, int(o["id"]), reason=reason.strip() or "Customer cancelled")
            self.reload()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Cancel Failed")

    def _on_print_slip(self) -> None:
        if self.print_manager is None:
            return
        o = self._current_order()
        if o is None:
            return
        try:
            with self.os.db.read_only() as conn:
                full = self.os.repo.get_sales_order(conn, int(o["id"]))
            if full is None:
                return
            order_total = 0
            extra: list[tuple[str, str]] = [
                ("Order No:", str(full["order_no"])),
                ("Customer:", str(full["customer_name"])),
                ("Promised Date:", str(full.get("promised_date") or "-")),
                ("Stock Reserved:", "YES" if int(full["reserve_stock"]) == 1 else "NO"),
                ("Status:", str(full["status"])),
            ]
            for ln in full.get("lines") or []:
                lt = int((int(ln["qty_milli"]) * int(ln["agreed_rate_paisa"])) // 1000)
                order_total += lt
                extra.append(
                    (f"{ln['sku']} x {format_qty_milli(int(ln['qty_milli']))} {ln['unit_code']}", self._fmt(lt))
                )
            dep = int(full["deposit_paisa"])
            extra.append(("ORDER TOTAL:", self._fmt(order_total)))
            extra.append(("ADVANCE DEPOSIT:", self._fmt(dep)))
            extra.append(("REMAINING DUE:", self._fmt(max(0, order_total - dep))))

            oid = int(full["id"])
            _, preview = self.print_manager.preview_document(
                document_type="SALES_ORDER_SLIP",
                source_type="SALES_ORDER",
                source_id=oid,
                extra_lines=extra,
            )

            def _do_print() -> None:
                res = self.print_manager.print_document(
                    self.actor_ctx,
                    document_type="SALES_ORDER_SLIP",
                    source_type="SALES_ORDER",
                    source_id=oid,
                    extra_lines=extra,
                    async_dispatch=False,
                )
                if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                    QMessageBox.warning(
                        self,
                        "Printer Offline",
                        f"Order Slip Print Job #{res.job_id} queued as FAILED ({res.error_code or 'Printer unreachable'}).",
                    )
                else:
                    QMessageBox.information(self, "Printed", f"Order Slip Job #{res.job_id}: {res.status}.")

            PrintPreviewDialog(preview, on_print_callback=_do_print, parent=self).exec()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Print Order Slip Failed")
