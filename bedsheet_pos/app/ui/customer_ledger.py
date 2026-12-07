"""SCR-18: Customer Khata Statement, Payment Receipts, Versioned Measurements, Store Credits & Loyalty Ledger."""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError, ValidationError
from app.domain.money import format_money_pkr, paisa_to_decimal_pkr, pkr_to_paisa
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.repositories.sales_repo import SalesRepository
from app.services.auth_service import SecurityContext
from app.services.order_service import OrderService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.keyboard_workflow import AutoSelectEventFilter
from app.ui.printer_manager_dialog import PrintPreviewDialog

_MEASUREMENT_TEMPLATES: dict[str, list[str]] = {
    "CURTAIN": ["Width (inches)", "Height / Drop (inches)", "Panels", "Pleat Style", "Lining"],
    "SOFA_COVER": ["Seaters", "Back Height (inches)", "Seat Depth (inches)", "Arm Style", "Notes"],
    "LADIES_SUIT": ["Length", "Chest", "Waist", "Hip", "Sleeve", "Shalwar Length"],
    "GENTS_SUIT": ["Kameez Length", "Chest", "Shoulder", "Sleeve", "Collar", "Shalwar Length"],
    "CUSTOM": ["Length", "Width", "Height / Drop", "Notes"],
}


class _MeasurementProfileDialog(QDialog):
    """Create a new versioned tailoring measurement profile (T38)."""

    def __init__(self, customer_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"New Measurement Version — {customer_name}")
        self.setModal(True)
        self.setMinimumSize(500, 420)
        self.measurements: dict[str, str] = {}

        root = QVBoxLayout(self)
        form = QFormLayout()
        self.tpl_combo = QComboBox()
        self.tpl_combo.addItems(["CURTAIN", "SOFA_COVER", "LADIES_SUIT", "GENTS_SUIT", "CUSTOM"])
        self.tpl_combo.currentTextChanged.connect(self._load_template_rows)
        form.addRow("Template Type:", self.tpl_combo)
        root.addLayout(form)

        self.kv_table = QTableWidget(0, 2)
        self.kv_table.setHorizontalHeaderLabels(["Measurement Field", "Value"])
        hdr = self.kv_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.kv_table, 1)

        row_btns = QHBoxLayout()
        add_field_btn = QPushButton("+ Add Field")
        add_field_btn.clicked.connect(self._add_blank_row)
        del_field_btn = QPushButton("Remove Row")
        del_field_btn.clicked.connect(self._remove_selected_row)
        row_btns.addWidget(add_field_btn)
        row_btns.addWidget(del_field_btn)
        row_btns.addStretch(1)
        root.addLayout(row_btns)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Measurement Version")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        root.addLayout(btns)

        self._load_template_rows(self.tpl_combo.currentText())

    def _load_template_rows(self, tpl: str) -> None:
        fields = _MEASUREMENT_TEMPLATES.get(tpl, ["Spec", "Notes"])
        self.kv_table.setRowCount(len(fields))
        for idx, name in enumerate(fields):
            self.kv_table.setItem(idx, 0, QTableWidgetItem(name))
            self.kv_table.setItem(idx, 1, QTableWidgetItem(""))

    def _add_blank_row(self) -> None:
        r = self.kv_table.rowCount()
        self.kv_table.insertRow(r)
        self.kv_table.setItem(r, 0, QTableWidgetItem(""))
        self.kv_table.setItem(r, 1, QTableWidgetItem(""))

    def _remove_selected_row(self) -> None:
        r = self.kv_table.currentRow()
        if r >= 0:
            self.kv_table.removeRow(r)

    def _on_save(self) -> None:
        parsed: dict[str, str] = {}
        for r in range(self.kv_table.rowCount()):
            k_it = self.kv_table.item(r, 0)
            v_it = self.kv_table.item(r, 1)
            k = k_it.text().strip() if k_it else ""
            v = v_it.text().strip() if v_it else ""
            if k and v:
                parsed[k] = v
        if not parsed:
            show_error_dialog(self, ValidationError("Enter at least one non-empty measurement value."), title="Validation")
            return
        self.measurements = parsed
        self.accept()


class CustomerLedgerScreen(QWidget):
    """SCR-18: View chronological Khata statement, record receipts (RCP-1001+), measurements, store credit & loyalty."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.pm = print_manager
        self._customers: list[dict[str, Any]] = []
        self._current_customer: dict[str, Any] | None = None
        self._payments: list[dict[str, Any]] = []
        self._statement_entries: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.reload()

    def refresh(self) -> None:
        self.reload()

    def select_customer(self, customer_id: int) -> None:
        self.cust_filter_edit.clear()
        self.reload()
        for i in range(self.cust_combo.count()):
            if int(self.cust_combo.itemData(i)) == customer_id:
                self.cust_combo.setCurrentIndex(i)
                break

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Customer Selector & Search Filter
        top = QHBoxLayout()
        self.cust_filter_edit = QLineEdit()
        self.cust_filter_edit.setPlaceholderText("Filter customer list by name/phone...")
        self.cust_filter_edit.setMaximumWidth(230)
        self.cust_filter_edit.textChanged.connect(self._populate_combo)
        top.addWidget(self.cust_filter_edit)

        top.addWidget(QLabel("Customer:"))
        self.cust_combo = QComboBox()
        self.cust_combo.currentIndexChanged.connect(self._on_customer_changed)
        top.addWidget(self.cust_combo, 2)

        refresh_btn = QPushButton("Refresh (F5)")
        refresh_btn.clicked.connect(self.reload)
        top.addWidget(refresh_btn)

        if self.pm is not None:
            stmt_prev_btn = QPushButton("Preview Statement")
            stmt_prev_btn.clicked.connect(self._on_preview_statement)
            stmt_print_btn = QPushButton("Print Statement")
            stmt_print_btn.clicked.connect(self._on_print_statement)
            top.addWidget(stmt_prev_btn)
            top.addWidget(stmt_print_btn)
        root.addLayout(top)

        # Customer KPI Summary Card
        self.bal_lbl = QLabel("Select a customer account")
        self.bal_lbl.setWordWrap(True)
        self.bal_lbl.setStyleSheet(
            "background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 6px; padding: 8px; font-weight: 700;"
        )
        root.addWidget(self.bal_lbl)

        # Khata Receipt Form Box
        pay_box = QGroupBox("Record Khata Payment Receipt (RCP-1001+)")
        pay_v = QVBoxLayout(pay_box)
        pay_row = QHBoxLayout()

        pay_row.addWidget(QLabel("Amount (PKR):"))
        self.amt_edit = QLineEdit()
        self.amt_edit.setPlaceholderText("e.g. 5000")
        self.amt_edit.installEventFilter(AutoSelectEventFilter(parent=self))
        self.amt_edit.returnPressed.connect(self._on_receive_payment)
        pay_row.addWidget(self.amt_edit, 1)

        full_due_btn = QPushButton("Full Due")
        full_due_btn.clicked.connect(self._fill_full_due)
        pay_row.addWidget(full_due_btn)

        pay_row.addWidget(QLabel("Source:"))
        self.src_combo = QComboBox()
        self.src_combo.addItems(["CASH", "BANK", "WALLET"])
        self.src_combo.currentTextChanged.connect(lambda _t: self._update_payment_notice())
        pay_row.addWidget(self.src_combo)

        pay_row.addWidget(QLabel("Ref No:"))
        self.ref_edit = QLineEdit()
        self.ref_edit.setPlaceholderText("Bank / Wallet reference (optional)")
        pay_row.addWidget(self.ref_edit, 1)

        pay_btn = QPushButton("Post Khata Receipt")
        pay_btn.setStyleSheet("font-weight: 700;")
        pay_btn.clicked.connect(self._on_receive_payment)
        pay_row.addWidget(pay_btn)
        pay_v.addLayout(pay_row)

        self.pay_notice_lbl = QLabel("")
        self.pay_notice_lbl.setStyleSheet("color: #B45309; font-weight: 600;")
        pay_v.addWidget(self.pay_notice_lbl)
        root.addWidget(pay_box)

        # 4-Tab Ledger Workbench
        self.tabs = QTabWidget()

        # Tab 1: Chronological Khata Statement
        stmt_tab = QWidget()
        s_lay = QVBoxLayout(stmt_tab)
        self.stmt_table = QTableWidget(0, 6)
        self.stmt_table.setHorizontalHeaderLabels(["Date / Time", "Document No", "Type / Note", "Debit (+Due)", "Credit (-Paid)", "Running Balance"])
        shdr = self.stmt_table.horizontalHeader()
        shdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for c in (0, 1, 3, 4, 5):
            shdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.stmt_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.stmt_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        s_lay.addWidget(self.stmt_table, 1)
        self.tabs.addTab(stmt_tab, "Khata Statement")

        # Tab 2: Payment Receipts (T66)
        rcp_tab = QWidget()
        r_lay = QVBoxLayout(rcp_tab)
        self.rcp_table = QTableWidget(0, 5)
        self.rcp_table.setHorizontalHeaderLabels(["Receipt No", "Pay Date", "Source", "Reference No", "Amount"])
        rhdr = self.rcp_table.horizontalHeader()
        rhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for c in (0, 1, 2, 4):
            rhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.rcp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rcp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        r_lay.addWidget(self.rcp_table, 1)
        if self.pm is not None:
            rcp_btns = QHBoxLayout()
            rcp_btns.addStretch(1)
            reprint_rcp_btn = QPushButton("Print Selected Receipt Slip")
            reprint_rcp_btn.clicked.connect(self._on_print_selected_receipt)
            rcp_btns.addWidget(reprint_rcp_btn)
            r_lay.addLayout(rcp_btns)
        self.tabs.addTab(rcp_tab, "Payment Receipts (T66)")

        # Tab 3: Measurements (T38)
        meas_tab = QWidget()
        m_lay = QVBoxLayout(meas_tab)
        m_top = QHBoxLayout()
        m_top.addStretch(1)
        add_meas_btn = QPushButton("+ Add New Measurement Version")
        add_meas_btn.clicked.connect(self._on_add_measurement)
        m_top.addWidget(add_meas_btn)
        m_lay.addLayout(m_top)

        self.meas_table = QTableWidget(0, 5)
        self.meas_table.setHorizontalHeaderLabels(["ID", "Template", "Version", "Created At", "Measurements"])
        mhdr = self.meas_table.horizontalHeader()
        mhdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for c in (0, 1, 2, 3):
            mhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.meas_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        m_lay.addWidget(self.meas_table, 1)
        self.tabs.addTab(meas_tab, "Tailoring Measurements (T38)")

        # Tab 4: Store Credits & Loyalty
        extra_tab = QWidget()
        e_lay = QVBoxLayout(extra_tab)
        split = QSplitter(Qt.Orientation.Vertical)

        sc_box = QGroupBox("Store Credits (T65)")
        sc_l = QVBoxLayout(sc_box)
        self.sc_table = QTableWidget(0, 5)
        self.sc_table.setHorizontalHeaderLabels(["Credit ID", "Amount", "Redeemed", "Remaining", "Status / Expires"])
        schdr = self.sc_table.horizontalHeader()
        schdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for c in (0, 1, 2, 3):
            schdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.sc_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        sc_l.addWidget(self.sc_table)
        split.addWidget(sc_box)

        loy_box = QGroupBox("Loyalty Points Ledger (T39)")
        loy_l = QVBoxLayout(loy_box)
        self.loy_table = QTableWidget(0, 4)
        self.loy_table.setHorizontalHeaderLabels(["Date", "Sale ID", "Points Delta", "Reason"])
        lhdr = self.loy_table.horizontalHeader()
        lhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for c in (0, 1, 2):
            lhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.loy_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        loy_l.addWidget(self.loy_table)
        split.addWidget(loy_box)

        e_lay.addWidget(split, 1)
        self.tabs.addTab(extra_tab, "Store Credits & Loyalty")

        root.addWidget(self.tabs, 1)
        QShortcut(QKeySequence("F5"), self, activated=self.reload)

    def reload(self) -> None:
        current_cid = self.cust_combo.currentData()
        self._customers = [
            c for c in self.os.list_customers(self.actor_ctx, active_only=False) if int(c["is_walkin"]) == 0
        ]
        self._populate_combo()
        if current_cid is not None:
            for i in range(self.cust_combo.count()):
                if int(self.cust_combo.itemData(i)) == int(current_cid):
                    self.cust_combo.setCurrentIndex(i)
                    break
        self._on_customer_changed()

    def _populate_combo(self) -> None:
        q = self.cust_filter_edit.text().strip().lower()
        prev_cid = self.cust_combo.currentData()
        self.cust_combo.blockSignals(True)
        self.cust_combo.clear()
        for c in self._customers:
            if q and q not in str(c["name"]).lower() and q not in str(c.get("phone") or "").lower():
                continue
            due_txt = self._fmt(int(c.get("receivable_paisa") or 0))
            arch = " [ARCHIVED]" if int(c.get("is_active") or 1) == 0 else ""
            self.cust_combo.addItem(f"{c['name']} ({c.get('phone') or '-'}) — Due: {due_txt}{arch}", int(c["id"]))
        if prev_cid is not None:
            for i in range(self.cust_combo.count()):
                if int(self.cust_combo.itemData(i)) == int(prev_cid):
                    self.cust_combo.setCurrentIndex(i)
                    break
        self.cust_combo.blockSignals(False)
        if prev_cid != self.cust_combo.currentData():
            self._on_customer_changed()

    def _update_payment_notice(self) -> None:
        src = self.src_combo.currentText()
        req_ref = bool(self.settings_service.get("pay.require_ref_for_bank_wallet"))
        if src in ("BANK", "WALLET") and req_ref:
            self.ref_edit.setPlaceholderText("Transaction Reference No (REQUIRED)")
        else:
            self.ref_edit.setPlaceholderText("Reference No (optional)")

        if src == "CASH" and self.os.workstation is not None:
            with self.os.db.read_only() as conn:
                shift = SalesRepository().get_open_shift_for_workstation(conn, self.os.workstation.workstation_id)
            if shift is None:
                self.pay_notice_lbl.setText(
                    f"Warning: No OPEN cash shift on '{self.os.workstation.workstation_id}'. "
                    "CASH receipts require opening a shift in Cash Shifts (SCR-23)."
                )
                return
        self.pay_notice_lbl.setText("")

    def _on_customer_changed(self) -> None:
        self._update_payment_notice()
        cid = self.cust_combo.currentData()
        if cid is None:
            self._current_customer = None
            self.bal_lbl.setText("No named customer selected.")
            self.stmt_table.setRowCount(0)
            self.rcp_table.setRowCount(0)
            self.meas_table.setRowCount(0)
            self.sc_table.setRowCount(0)
            self.loy_table.setRowCount(0)
            return

        cust = self.os.get_customer(self.actor_ctx, int(cid))
        self._current_customer = cust
        rec = int(cust.get("receivable_paisa") or 0)
        lim = int(cust.get("credit_limit_paisa") or 0)
        avail_credit = max(0, lim - rec) if lim > 0 else 0
        pts = int(cust.get("loyalty_points") or 0)

        sales_repo = SalesRepository()
        with self.os.db.read_only() as conn:
            sc_avail = sales_repo.get_available_store_credit_paisa(conn, int(cid))
            overdue_cnt = sales_repo.get_overdue_invoice_count(
                conn, int(cid), payment_terms_days=int(cust.get("payment_terms_days") or 0)
            )
            credit_sales = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, invoice_no, posted_at, grand_total_paisa, paid_paisa, balance_paisa
                    FROM sales
                    WHERE customer_id = ? AND status = 'POSTED' AND balance_paisa > 0
                    ORDER BY posted_at ASC, id ASC;
                    """,
                    (int(cid),),
                ).fetchall()
            ]
            payments = self.os.party_repo.list_customer_payments(conn, int(cid))
            store_credits = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM store_credits WHERE customer_id = ? ORDER BY id DESC;", (int(cid),)
                ).fetchall()
            ]
            loyalty_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM loyalty_ledger WHERE customer_id = ? ORDER BY id DESC LIMIT 100;", (int(cid),)
                ).fetchall()
            ]

        self._payments = payments
        self.bal_lbl.setText(
            f"{cust['name']}  |  Khata Due: {self._fmt(rec)}  |  Credit Limit: {self._fmt(lim)}  |  "
            f"Avail Limit: {self._fmt(avail_credit)}  |  Overdue Invoices: {overdue_cnt}  |  "
            f"Store Credit: {self._fmt(sc_avail)}  |  Loyalty Points: {pts}"
        )

        # Build Chronological Statement reconciling exactly to get_receivable_paisa
        entries: list[dict[str, Any]] = []
        opening = int(cust.get("opening_receivable_paisa") or 0)
        if opening > 0:
            entries.append({
                "sort_ts": "0000-00-00",
                "date": "Opening",
                "doc_no": "OPEN-BAL",
                "desc": "Opening Receivable Balance",
                "debit": opening,
                "credit": 0,
            })
        for s in credit_sales:
            entries.append({
                "sort_ts": str(s["posted_at"]),
                "date": str(s["posted_at"])[:16].replace("T", " "),
                "doc_no": str(s["invoice_no"]),
                "desc": f"Credit Sale (Total {self._fmt(int(s['grand_total_paisa']))}, Paid {self._fmt(int(s['paid_paisa']))})",
                "debit": int(s["balance_paisa"]),
                "credit": 0,
            })
        for p in sorted(payments, key=lambda x: (str(x["pay_date"]), int(x["id"]))):
            entries.append({
                "sort_ts": f"{p['pay_date']}T99",
                "date": str(p["pay_date"]),
                "doc_no": str(p["receipt_no"]),
                "desc": f"Khata Receipt via {p['source']}" + (f" (Ref: {p['reference_no']})" if p.get("reference_no") else ""),
                "debit": 0,
                "credit": int(p["amount_paisa"]),
            })
        entries.sort(key=lambda e: e["sort_ts"])

        running = 0
        for e in entries:
            running = max(0, running + e["debit"] - e["credit"])
            e["balance"] = running
        self._statement_entries = entries

        self.stmt_table.setRowCount(len(entries))
        for idx, e in enumerate(entries):
            self.stmt_table.setItem(idx, 0, QTableWidgetItem(e["date"]))
            self.stmt_table.setItem(idx, 1, QTableWidgetItem(e["doc_no"]))
            self.stmt_table.setItem(idx, 2, QTableWidgetItem(e["desc"]))
            d_it = QTableWidgetItem(self._fmt(e["debit"]) if e["debit"] else "-")
            c_it = QTableWidgetItem(self._fmt(e["credit"]) if e["credit"] else "-")
            b_it = QTableWidgetItem(self._fmt(e["balance"]))
            for it in (d_it, c_it, b_it):
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if e["debit"]:
                d_it.setForeground(QColor("#B91C1C"))
            if e["credit"]:
                c_it.setForeground(QColor("#15803D"))
            self.stmt_table.setItem(idx, 3, d_it)
            self.stmt_table.setItem(idx, 4, c_it)
            self.stmt_table.setItem(idx, 5, b_it)

        # Receipts Table
        self.rcp_table.setRowCount(len(payments))
        for idx, p in enumerate(payments):
            self.rcp_table.setItem(idx, 0, QTableWidgetItem(str(p["receipt_no"])))
            self.rcp_table.setItem(idx, 1, QTableWidgetItem(str(p["pay_date"])))
            self.rcp_table.setItem(idx, 2, QTableWidgetItem(str(p["source"])))
            self.rcp_table.setItem(idx, 3, QTableWidgetItem(str(p.get("reference_no") or "")))
            a_it = QTableWidgetItem(self._fmt(int(p["amount_paisa"])))
            a_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.rcp_table.setItem(idx, 4, a_it)

        # Measurements Table
        meas = self.os.list_measurements(self.actor_ctx, int(cid))
        self.meas_table.setRowCount(len(meas))
        for idx, m in enumerate(meas):
            self.meas_table.setItem(idx, 0, QTableWidgetItem(str(m["id"])))
            self.meas_table.setItem(idx, 1, QTableWidgetItem(str(m["template_type"])))
            self.meas_table.setItem(idx, 2, QTableWidgetItem(f"v{m['version']}"))
            self.meas_table.setItem(idx, 3, QTableWidgetItem(str(m.get("created_at") or "")[:16].replace("T", " ")))
            self.meas_table.setItem(idx, 4, QTableWidgetItem(json.dumps(m["measurements"], ensure_ascii=False)))

        # Store Credits Table
        self.sc_table.setRowCount(len(store_credits))
        for idx, sc in enumerate(store_credits):
            amt = int(sc["amount_paisa"])
            red = int(sc["redeemed_paisa"])
            rem = max(0, amt - red)
            self.sc_table.setItem(idx, 0, QTableWidgetItem(str(sc["id"])))
            self.sc_table.setItem(idx, 1, QTableWidgetItem(self._fmt(amt)))
            self.sc_table.setItem(idx, 2, QTableWidgetItem(self._fmt(red)))
            self.sc_table.setItem(idx, 3, QTableWidgetItem(self._fmt(rem)))
            exp = str(sc.get("expires_at") or "-")[:10]
            self.sc_table.setItem(idx, 4, QTableWidgetItem(f"{sc['status']} (Exp: {exp})"))

        # Loyalty Table
        self.loy_table.setRowCount(len(loyalty_rows))
        for idx, ly in enumerate(loyalty_rows):
            self.loy_table.setItem(idx, 0, QTableWidgetItem(str(ly["created_at"])[:16].replace("T", " ")))
            self.loy_table.setItem(idx, 1, QTableWidgetItem(str(ly.get("sale_id") or "-")))
            delta = int(ly["points_delta"])
            d_item = QTableWidgetItem(f"+{delta}" if delta > 0 else str(delta))
            d_item.setForeground(QColor("#15803D") if delta > 0 else QColor("#B91C1C"))
            self.loy_table.setItem(idx, 2, d_item)
            self.loy_table.setItem(idx, 3, QTableWidgetItem(str(ly.get("reason") or "")))

    def _fill_full_due(self) -> None:
        if self._current_customer is None:
            return
        rec = int(self._current_customer.get("receivable_paisa") or 0)
        if rec <= 0:
            QMessageBox.information(self, "No Balance Due", "Customer Khata balance is already zero.")
            return
        self.amt_edit.setText(str(int(paisa_to_decimal_pkr(rec))))
        self.amt_edit.setFocus()

    def _on_receive_payment(self) -> None:
        cid = self.cust_combo.currentData()
        if cid is None:
            return
        try:
            amt_p = pkr_to_paisa(self.amt_edit.text().strip() or "0")
            pay_id, rcp = self.os.receive_customer_payment(
                self.actor_ctx,
                customer_id=int(cid),
                amount_paisa=amt_p,
                source=self.src_combo.currentText(),
                reference_no=self.ref_edit.text(),
            )
            self.amt_edit.clear()
            self.ref_edit.clear()
            self.reload()

            if self.pm is not None:
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Information)
                box.setWindowTitle("Receipt Posted")
                box.setText(f"Customer Receipt {rcp} ({self._fmt(amt_p)}) posted cleanly.")
                p_btn = box.addButton("Print Receipt Slip", QMessageBox.ButtonRole.ActionRole)
                ok_btn = box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
                box.setDefaultButton(ok_btn)
                box.exec()
                if box.clickedButton() == p_btn:
                    self._print_payment_receipt_by_id(pay_id)
            else:
                QMessageBox.information(self, "Receipt Posted", f"Customer Receipt {rcp} posted.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Receipt Failed")

    def _on_add_measurement(self) -> None:
        if self._current_customer is None:
            return
        cid = int(self._current_customer["id"])
        dlg = _MeasurementProfileDialog(str(self._current_customer["name"]), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _, ver = self.os.add_measurement_profile(
                self.actor_ctx,
                customer_id=cid,
                template_type=dlg.tpl_combo.currentText(),
                measurements=dlg.measurements,
            )
            self._on_customer_changed()
            QMessageBox.information(
                self, "Measurement Saved", f"Saved {dlg.tpl_combo.currentText()} v{ver} for {self._current_customer['name']}."
            )
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Save Measurement Failed")

    def _build_statement_print_lines(self) -> list[tuple[str, str]]:
        if self._current_customer is None:
            return []
        c = self._current_customer
        lines: list[tuple[str, str]] = [
            ("Customer:", f"{c['name']} ({c.get('phone') or '-'})"),
            ("Credit Limit:", self._fmt(int(c.get("credit_limit_paisa") or 0))),
            ("Current Due:", self._fmt(int(c.get("receivable_paisa") or 0))),
        ]
        for e in self._statement_entries[-25:]:
            amt = f"+{self._fmt(e['debit'])}" if e["debit"] else f"-{self._fmt(e['credit'])}"
            lines.append((f"{e['date'][:10]} {e['doc_no']}", f"{amt} | Bal {self._fmt(e['balance'])}"))
        return lines

    def _on_preview_statement(self) -> None:
        if self.pm is None or self._current_customer is None:
            return
        try:
            _, preview = self.pm.preview_document(
                document_type="CUSTOMER_STATEMENT",
                source_type="CUSTOMER",
                source_id=int(self._current_customer["id"]),
                extra_lines=self._build_statement_print_lines(),
            )
            PrintPreviewDialog(
                preview,
                on_print_callback=self._on_print_statement,
                parent=self,
            ).exec()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Statement Preview Failed")

    def _on_print_statement(self) -> None:
        if self.pm is None or self._current_customer is None:
            return
        try:
            res = self.pm.print_document(
                self.actor_ctx,
                document_type="CUSTOMER_STATEMENT",
                source_type="CUSTOMER",
                source_id=int(self._current_customer["id"]),
                extra_lines=self._build_statement_print_lines(),
                async_dispatch=False,
            )
            if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                QMessageBox.warning(self, "Printer Offline", f"Statement Job #{res.job_id} FAILED ({res.error_code}).")
            else:
                out_note = f"\nSaved to: {res.output_path}" if isinstance(res, PrintDispatchResult) and res.output_path else ""
                QMessageBox.information(self, "Statement Dispatched", f"Print Job #{res.job_id}: {res.status}{out_note}")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Print Statement Failed")

    def _on_print_selected_receipt(self) -> None:
        row = self.rcp_table.currentRow()
        if not (0 <= row < len(self._payments)):
            return
        self._print_payment_receipt_by_id(int(self._payments[row]["id"]))

    def _print_payment_receipt_by_id(self, payment_id: int) -> None:
        if self.pm is None or self._current_customer is None:
            return
        pay = next((p for p in self._payments if int(p["id"]) == payment_id), None)
        extra = [
            ("Document:", "KHATA PAYMENT RECEIPT"),
            ("Customer:", f"{self._current_customer['name']}"),
            ("Receipt No:", str(pay["receipt_no"]) if pay else str(payment_id)),
            ("Date:", str(pay["pay_date"]) if pay else ""),
            ("Source:", str(pay["source"]) if pay else ""),
            ("Amount Paid:", self._fmt(int(pay["amount_paisa"])) if pay else ""),
            ("Remaining Due:", self._fmt(int(self._current_customer.get("receivable_paisa") or 0))),
        ]
        try:
            res = self.pm.print_document(
                self.actor_ctx,
                document_type="POS_RECEIPT",
                source_type="CUSTOMER_PAYMENT",
                source_id=payment_id,
                extra_lines=extra,
                async_dispatch=False,
            )
            if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                QMessageBox.warning(self, "Printer Offline", f"Receipt Job #{res.job_id} FAILED ({res.error_code}).")
            else:
                QMessageBox.information(self, "Receipt Printed", f"Print Job #{res.job_id}: {res.status}")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Print Receipt Failed")
