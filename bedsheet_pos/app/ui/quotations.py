"""SCR-19: Quotations Management & Convert-to-Sale Screen."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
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
from app.services.order_service import OrderService, QuoteLineInput
from app.services.product_service import ProductService
from app.services.sales_service import TenderInput
from app.ui.error_dialog import show_error_dialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class CreateQuotationDialog(QDialog):
    """Multi-line Quotation builder dialog with auto-price fill and validity date picker."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        product_service: ProductService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.prod_service = product_service
        self.actor_ctx = actor_ctx
        self.created_quote_no: str = ""
        self._variants = self.prod_service.search_variants(self.actor_ctx, query="", include_inactive=False)
        self._customers = self.os.list_customers(self.actor_ctx, active_only=True)
        self._lines: list[dict[str, Any]] = []
        self.setWindowTitle("Create Multi-Line Quotation")
        self.setMinimumSize(780, 560)
        self._build_ui()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.os.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.os.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()

        self.cust_combo = QComboBox()
        for c in self._customers:
            phone = f" ({c['phone']})" if c.get("phone") else ""
            self.cust_combo.addItem(f"{c['name']}{phone}", int(c["id"]))
        form.addRow("Customer *:", self.cust_combo)

        val_days = int(self.os.settings_service.get("quote.validity_days") or 15)
        default_valid = date.today() + timedelta(days=val_days)
        self.valid_edit = QDateEdit()
        self.valid_edit.setCalendarPopup(True)
        self.valid_edit.setDisplayFormat("yyyy-MM-dd")
        self.valid_edit.setDate(QDate(default_valid.year, default_valid.month, default_valid.day))
        form.addRow("Valid Until:", self.valid_edit)

        self.terms_edit = QLineEdit()
        self.terms_edit.setPlaceholderText("e.g., Prices valid 15 days; subject to stock availability")
        form.addRow("Terms / Notes:", self.terms_edit)
        root.addLayout(form)

        # Line Adder
        add_box = QGroupBox("Add Item to Quotation")
        add_lay = QHBoxLayout(add_box)

        self.var_combo = QComboBox()
        for v in self._variants:
            self.var_combo.addItem(f"{v['sku']} — {v['name_en']} ({v.get('attribute_signature') or 'Std'})", v)
        self.var_combo.currentIndexChanged.connect(self._on_variant_changed)
        add_lay.addWidget(self.var_combo, 3)

        self.qty_edit = QLineEdit("1")
        self.qty_edit.setPlaceholderText("Qty")
        self.qty_edit.setMaximumWidth(80)
        add_lay.addWidget(QLabel("Qty:"))
        add_lay.addWidget(self.qty_edit)

        self.rate_edit = QLineEdit("0")
        self.rate_edit.setPlaceholderText("Rate PKR")
        self.rate_edit.setMaximumWidth(110)
        add_lay.addWidget(QLabel("Rate (PKR):"))
        add_lay.addWidget(self.rate_edit)

        self.disc_edit = QLineEdit("0")
        self.disc_edit.setPlaceholderText("Disc PKR")
        self.disc_edit.setMaximumWidth(95)
        add_lay.addWidget(QLabel("Disc (PKR):"))
        add_lay.addWidget(self.disc_edit)

        add_btn = QPushButton("+ Add Line")
        add_btn.clicked.connect(self._on_add_line)
        add_lay.addWidget(add_btn)
        root.addWidget(add_box)

        self._on_variant_changed()

        # Draft Lines Table
        self.lines_table = QTableWidget(0, 6)
        self.lines_table.setHorizontalHeaderLabels(["SKU", "Product", "Qty", "Proposed Rate", "Discount", "Est. Line Total"])
        hdr = self.lines_table.horizontalHeader()
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (0, 2, 3, 4, 5):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.lines_table, 1)

        bottom = QHBoxLayout()
        rem_btn = QPushButton("Remove Selected Line")
        rem_btn.clicked.connect(self._on_remove_line)
        bottom.addWidget(rem_btn)
        self.total_lbl = QLabel("Estimated Quote Total: Rs. 0")
        self.total_lbl.setStyleSheet("font-weight: bold; font-size: 14px;")
        bottom.addWidget(self.total_lbl)
        bottom.addStretch(1)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Issue Quotation")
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
                QMessageBox.warning(self, "Invalid Quantity", "Quantity must be greater than zero.")
                return
            rate_p = pkr_to_paisa(self.rate_edit.text().strip() or "0")
            disc_p = pkr_to_paisa(self.disc_edit.text().strip() or "0")
            line_total = max(0, int((qty_dec * Decimal(rate_p)).to_integral_value()) - disc_p)
            self._lines.append(
                {
                    "variant_id": int(v["id"]),
                    "sku": str(v["sku"]),
                    "name": str(v["name_en"]),
                    "qty_str": self.qty_edit.text().strip(),
                    "rate_paisa": rate_p,
                    "discount_paisa": disc_p,
                    "line_total_paisa": line_total,
                }
            )
            self._render_lines()
            self.qty_edit.setText("1")
            self.disc_edit.setText("0")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Add Quotation Line")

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
            self.lines_table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(ln["discount_paisa"]))))
            self.lines_table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(ln["line_total_paisa"]))))
        self.total_lbl.setText(f"Estimated Quote Total: {self._fmt(grand)}")

    def _on_save(self) -> None:
        if not self._lines:
            QMessageBox.warning(self, "Lines Required", "Add at least one item to the quotation before saving.")
            return
        try:
            q_inputs = [
                QuoteLineInput(
                    variant_id=int(ln["variant_id"]),
                    qty=ln["qty_str"],
                    proposed_rate_paisa=int(ln["rate_paisa"]),
                    discount_paisa=int(ln["discount_paisa"]),
                )
                for ln in self._lines
            ]
            _, qno = self.os.create_quotation(
                self.actor_ctx,
                customer_id=int(self.cust_combo.currentData()),
                lines=q_inputs,
                valid_until=self.valid_edit.date().toString("yyyy-MM-dd"),
                terms_note=self.terms_edit.text().strip(),
            )
            self.created_quote_no = qno
            self.accept()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Create Quote Failed")


class ConvertQuoteDialog(QDialog):
    """Select settlement tender method & reference before converting Quotation into a Sale."""

    TENDERS = (
        ("CASH", "Cash"),
        ("BANK_TRANSFER", "Bank Transfer"),
        ("MANUAL_CARD", "Card (POS Terminal)"),
        ("MOBILE_WALLET", "Mobile Wallet (JazzCash/EasyPaisa)"),
        ("CUSTOMER_CREDIT", "Customer Credit (Khata)"),
        ("STORE_CREDIT", "Store Credit Voucher"),
    )

    def __init__(self, *, quote_no: str, est_total_paisa: int, fmt_fn: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Convert Quotation {quote_no} to Sale")
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Quotation:", QLabel(f"{quote_no} (Est. Total: {fmt_fn(est_total_paisa)})"))

        self.method_combo = QComboBox()
        for code, label in self.TENDERS:
            self.method_combo.addItem(label, code)
        form.addRow("Payment Method *:", self.method_combo)

        pkr_default = f"{Decimal(est_total_paisa) / Decimal('100'):.2f}".rstrip("0").rstrip(".")
        self.amount_edit = QLineEdit(pkr_default or "0")
        form.addRow("Tender Amount (PKR) *:", self.amount_edit)

        self.ref_edit = QLineEdit()
        self.ref_edit.setPlaceholderText("Required for Bank Transfer / Card / Wallet")
        form.addRow("Reference No:", self.ref_edit)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Post Sale Invoice")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)


class QuotationsScreen(QWidget):
    """SCR-19: Issue multi-line quotations (QT-1001+), inspect lines, print/preview, and convert to sales."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        product_service: ProductService,
        actor_ctx: SecurityContext,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.prod_service = product_service
        self.actor_ctx = actor_ctx
        self.print_manager = print_manager
        self._quotes: list[dict[str, Any]] = []
        self._filtered_quotes: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.os.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.os.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search Quote No or Customer...")
        self.search_edit.textChanged.connect(self._render_table)
        top.addWidget(self.search_edit, 2)

        top.addWidget(QLabel("Status:"))
        self.status_combo = QComboBox()
        self.status_combo.addItems(["ALL", "DRAFT", "CONVERTED", "EXPIRED"])
        self.status_combo.currentIndexChanged.connect(self._render_table)
        top.addWidget(self.status_combo)

        new_btn = QPushButton("+ Create Quotation")
        new_btn.clicked.connect(self._on_create)
        top.addWidget(new_btn)

        conv_btn = QPushButton("Convert Selected to Sale")
        conv_btn.clicked.connect(self._on_convert)
        top.addWidget(conv_btn)

        if self.print_manager is not None:
            print_btn = QPushButton("Print / Preview Quote")
            print_btn.clicked.connect(self._on_print_quote)
            top.addWidget(print_btn)

        ref_btn = QPushButton("Refresh")
        ref_btn.clicked.connect(self.reload)
        top.addWidget(ref_btn)
        root.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Vertical)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Quote No", "Customer", "Valid Until", "Status", "Converted Sale ID", "Terms"])
        hdr = self.table.horizontalHeader()
        for col in (0, 2, 3, 4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._load_selected_lines)
        splitter.addWidget(self.table)

        detail_box = QGroupBox("Selected Quotation Line Items")
        dl = QVBoxLayout(detail_box)
        self.detail_lbl = QLabel("Select a quotation above to inspect line items.")
        self.detail_lbl.setStyleSheet("font-weight: 600;")
        dl.addWidget(self.detail_lbl)

        self.lines_table = QTableWidget(0, 7)
        self.lines_table.setHorizontalHeaderLabels(["SKU", "Product", "Qty", "Unit", "Proposed Rate", "Discount", "Est. Total"])
        lh = self.lines_table.horizontalHeader()
        for col in (0, 2, 3, 4, 5, 6):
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
            self._quotes = self.os.list_quotations(self.actor_ctx)
            self._render_table()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Quotations Failed")

    def _render_table(self) -> None:
        q_txt = self.search_edit.text().strip().lower()
        st = self.status_combo.currentText()
        self._filtered_quotes = []
        for q in self._quotes:
            if st != "ALL" and str(q["status"]).upper() != st:
                continue
            if q_txt and (
                q_txt not in str(q["quote_no"]).lower()
                and q_txt not in str(q.get("customer_name") or "Walk-In").lower()
            ):
                continue
            self._filtered_quotes.append(q)

        self.table.setRowCount(len(self._filtered_quotes))
        for idx, q in enumerate(self._filtered_quotes):
            self.table.setItem(idx, 0, QTableWidgetItem(str(q["quote_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(q.get("customer_name") or "Walk-In")))
            self.table.setItem(idx, 2, QTableWidgetItem(str(q["valid_until"])))
            self.table.setItem(idx, 3, QTableWidgetItem(str(q["status"])))
            conv = str(q["converted_sale_id"]) if q.get("converted_sale_id") else "-"
            self.table.setItem(idx, 4, QTableWidgetItem(conv))
            self.table.setItem(idx, 5, QTableWidgetItem(str(q["terms_note"] or "")))

        if self._filtered_quotes:
            if self.table.currentRow() < 0:
                self.table.selectRow(0)
            self._load_selected_lines()
        else:
            self.lines_table.setRowCount(0)
            self.detail_lbl.setText("No matching quotations found.")

    def _current_quote(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered_quotes):
            return self._filtered_quotes[row]
        return None

    def _load_selected_lines(self) -> None:
        q = self._current_quote()
        if q is None:
            self.lines_table.setRowCount(0)
            return
        try:
            with self.os.db.read_only() as conn:
                full_q = self.os.repo.get_quotation(conn, int(q["id"]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Quotation Details")
            return
        if full_q is None:
            self.lines_table.setRowCount(0)
            return

        lines = full_q.get("lines") or []
        self.lines_table.setRowCount(len(lines))
        grand = 0
        for idx, ln in enumerate(lines):
            lt = max(0, int((int(ln["qty_milli"]) * int(ln["proposed_rate_paisa"])) // 1000) - int(ln["discount_paisa"]))
            grand += lt
            self.lines_table.setItem(idx, 0, QTableWidgetItem(str(ln["sku"])))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(str(ln["name_en"])))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(format_qty_milli(int(ln["qty_milli"]))))
            self.lines_table.setItem(idx, 3, QTableWidgetItem(str(ln["unit_code"])))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(ln["proposed_rate_paisa"]))))
            self.lines_table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(ln["discount_paisa"]))))
            self.lines_table.setItem(idx, 6, QTableWidgetItem(self._fmt(lt)))

        self.detail_lbl.setText(
            f"{full_q['quote_no']} | Customer: {full_q.get('customer_name') or 'Walk-In'} | "
            f"Valid Until: {full_q['valid_until']} | Estimated Total: {self._fmt(grand)}"
        )

    def _on_create(self) -> None:
        try:
            variants = self.prod_service.search_variants(self.actor_ctx, query="", include_inactive=False)
            if not variants:
                QMessageBox.information(self, "No Products", "Add at least one active product variant before creating a quotation.")
                return
            dlg = CreateQuotationDialog(
                order_service=self.os,
                product_service=self.prod_service,
                actor_ctx=self.actor_ctx,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.reload()
                QMessageBox.information(self, "Quotation Created", f"{dlg.created_quote_no} created.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Create Quote Failed")

    def _on_convert(self) -> None:
        q = self._current_quote()
        if q is None:
            return
        with self.os.db.read_only() as conn:
            full_q = self.os.repo.get_quotation(conn, int(q["id"]))
        if full_q is None:
            return
        total = max(
            0,
            sum(
                int((int(ln["qty_milli"]) * int(ln["proposed_rate_paisa"])) // 1000) - int(ln["discount_paisa"])
                for ln in full_q["lines"]
            ),
        )
        dlg = ConvertQuoteDialog(
            quote_no=str(full_q["quote_no"]),
            est_total_paisa=total,
            fmt_fn=self._fmt,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            tender_amt = pkr_to_paisa(dlg.amount_edit.text().strip() or "0")
            res = self.os.convert_quotation_to_sale(
                self.actor_ctx,
                quotation_id=int(q["id"]),
                tenders=[
                    TenderInput(
                        method_code=str(dlg.method_combo.currentData()),
                        amount_paisa=tender_amt,
                        reference_no=dlg.ref_edit.text().strip(),
                    )
                ],
            )
            self.reload()
            QMessageBox.information(self, "Converted", f"Quotation converted to {res.invoice_no}.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Convert Quotation Failed")

    def _on_print_quote(self) -> None:
        if self.print_manager is None:
            return
        q = self._current_quote()
        if q is None:
            return
        try:
            with self.os.db.read_only() as conn:
                full_q = self.os.repo.get_quotation(conn, int(q["id"]))
            if full_q is None:
                return
            extra: list[tuple[str, str]] = [
                ("Quotation No:", str(full_q["quote_no"])),
                ("Customer:", str(full_q.get("customer_name") or "Walk-In")),
                ("Valid Until:", str(full_q["valid_until"])),
                ("Status:", str(full_q["status"])),
            ]
            grand = 0
            for ln in full_q.get("lines") or []:
                lt = max(0, int((int(ln["qty_milli"]) * int(ln["proposed_rate_paisa"])) // 1000) - int(ln["discount_paisa"]))
                grand += lt
                extra.append(
                    (
                        f"{ln['sku']} ({format_qty_milli(int(ln['qty_milli']))} {ln['unit_code']})",
                        self._fmt(lt),
                    )
                )
            extra.append(("ESTIMATED TOTAL:", self._fmt(grand)))
            if full_q.get("terms_note"):
                extra.append(("Terms:", str(full_q["terms_note"])))

            qid = int(full_q["id"])
            _, preview = self.print_manager.preview_document(
                document_type="QUOTATION",
                source_type="QUOTATION",
                source_id=qid,
                extra_lines=extra,
            )

            def _do_print() -> None:
                res = self.print_manager.print_document(
                    self.actor_ctx,
                    document_type="QUOTATION",
                    source_type="QUOTATION",
                    source_id=qid,
                    extra_lines=extra,
                    async_dispatch=False,
                )
                if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                    QMessageBox.warning(
                        self,
                        "Printer Offline",
                        f"Quote Print Job #{res.job_id} queued as FAILED ({res.error_code or 'Printer unreachable'}).",
                    )
                else:
                    QMessageBox.information(self, "Printed", f"Quote Print Job #{res.job_id}: {res.status}.")

            PrintPreviewDialog(preview, on_print_callback=_do_print, parent=self).exec()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Print Quotation Failed")
