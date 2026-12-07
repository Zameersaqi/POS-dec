"""SCR-14: Sales Returns, Cut-Fabric Remnant Disposition, Store Credit & Return History Screen (AT-10 / E2E-03)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QShowEvent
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
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError, ValidationError
from app.domain.money import format_money_pkr
from app.domain.quantity import format_qty_milli, to_milli
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.repositories.order_repo import OrderRepository
from app.repositories.sales_repo import SalesRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.return_service import ReturnService, SaleReturnLineInput
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.keyboard_workflow import AutoSelectDelegate
from app.ui.pin_dialog import ManagerPinDialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class _RecentPostedInvoicesDialog(QDialog):
    """Quick picker for recently posted invoices so cashiers never have to memorize invoice numbers."""

    def __init__(
        self,
        *,
        sales_service: SalesService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.sales_service = sales_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.selected_invoice_no: str | None = None
        self._rows: list[dict[str, Any]] = []

        self.setWindowTitle("Select Posted Invoice for Return")
        self.setModal(True)
        self.setMinimumSize(680, 420)

        root = QVBoxLayout(self)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by Invoice No, Customer, or Phone...")
        self.search_edit.textChanged.connect(self._reload)
        root.addWidget(self.search_edit)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Invoice No", "Customer", "Posted Date", "Grand Total", "Balance"])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3, 4):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda _it: self._pick())
        root.addWidget(self.table, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        pick_btn = QPushButton("Load Invoice")
        pick_btn.setDefault(True)
        pick_btn.clicked.connect(self._pick)
        btns.addWidget(cancel_btn)
        btns.addWidget(pick_btn)
        root.addLayout(btns)

        self._reload()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _reload(self) -> None:
        all_sales = self.sales_service.list_sales(self.actor_ctx, query=self.search_edit.text(), limit=100)
        self._rows = [s for s in all_sales if str(s["status"]) == "POSTED"]
        self.table.setRowCount(len(self._rows))
        for idx, s in enumerate(self._rows):
            self.table.setItem(idx, 0, QTableWidgetItem(str(s["invoice_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(s.get("customer_name") or "Walk-In")))
            self.table.setItem(idx, 2, QTableWidgetItem(str(s["posted_at"])[:10]))
            self.table.setItem(idx, 3, QTableWidgetItem(self._fmt(int(s["grand_total_paisa"]))))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(s["balance_paisa"]))))
        if self._rows:
            self.table.selectRow(0)

    def _pick(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            self.selected_invoice_no = str(self._rows[row]["invoice_no"])
            self.accept()


class ReturnsScreen(QWidget):
    """SCR-14: Look up posted invoice, pick return quantities/disposition, live refund calc, & Return History."""

    def __init__(
        self,
        *,
        sales_service: SalesService,
        return_service: ReturnService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.sales_service = sales_service
        self.return_service = return_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.pm = print_manager
        self._loaded_sale: dict[str, Any] | None = None
        self._line_meta: list[dict[str, Any]] = []
        self._history_rows: list[dict[str, Any]] = []
        self._suppress_table = False

        self._build_ui()
        self.reload_history()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.reload_history()

    def refresh(self) -> None:
        self.reload_history()
        if self._loaded_sale is not None:
            self.load_invoice_no(str(self._loaded_sale["invoice_no"]))

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Process Return
        proc_tab = QWidget()
        p_lay = QVBoxLayout(proc_tab)

        top = QHBoxLayout()
        self.inv_edit = QLineEdit()
        self.inv_edit.setPlaceholderText("Enter Invoice No (e.g. INV-1001)...")
        self.inv_edit.returnPressed.connect(self._on_load_invoice)
        load_btn = QPushButton("Load Invoice")
        load_btn.clicked.connect(self._on_load_invoice)
        browse_btn = QPushButton("Browse Invoices...")
        browse_btn.clicked.connect(self._on_browse_invoices)
        full_ret_btn = QPushButton("Return All Remaining")
        full_ret_btn.clicked.connect(self._on_fill_full_remaining)
        clear_qty_btn = QPushButton("Clear Qtys")
        clear_qty_btn.clicked.connect(self._on_clear_qtys)

        top.addWidget(self.inv_edit, 2)
        top.addWidget(load_btn)
        top.addWidget(browse_btn)
        top.addWidget(full_ret_btn)
        top.addWidget(clear_qty_btn)
        p_lay.addLayout(top)

        self.invoice_meta_lbl = QLabel("Load a POSTED invoice to view returnable items and policy rules.")
        self.invoice_meta_lbl.setWordWrap(True)
        self.invoice_meta_lbl.setStyleSheet(
            "background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 6px; padding: 8px; font-weight: 600;"
        )
        p_lay.addWidget(self.invoice_meta_lbl)

        self.lines_table = QTableWidget(0, 9)
        self.lines_table.setHorizontalHeaderLabels([
            "Line ID",
            "Item & Roll",
            "Sold Qty",
            "Already Ret.",
            "Max Left",
            "Return Qty",
            "Disposition",
            "Measured Len",
            "Est. Refund",
        ])
        lhdr = self.lines_table.horizontalHeader()
        lhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3, 4, 5, 6, 7, 8):
            lhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lines_table.setItemDelegate(
            AutoSelectDelegate(
                enabled_fn=lambda: bool(self.settings_service.get("ui.auto_select_numeric_inputs")),
                parent=self.lines_table,
            )
        )
        self.lines_table.cellChanged.connect(self._on_line_cell_changed)
        p_lay.addWidget(self.lines_table, 1)

        # Settlement & Live Total Panel
        settle_box = QGroupBox("Refund & Settlement Details")
        s_row = QHBoxLayout(settle_box)

        bottom = QFormLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["CASH_REFUND", "STORE_CREDIT", "ORIGINAL_MODE", "EXCHANGE"])
        self.mode_combo.currentTextChanged.connect(lambda _t: self._recompute_estimate())
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("Customer reason / defect note (recommended for audit)")
        bottom.addRow("Settlement Mode:", self.mode_combo)
        bottom.addRow("Return Reason:", self.reason_edit)
        s_row.addLayout(bottom, 2)

        right_summary = QVBoxLayout()
        self.est_refund_lbl = QLabel("Estimated Refund: Rs. 0")
        self.est_refund_lbl.setStyleSheet("font-size: 18px; font-weight: 700; color: #0F172A;")
        self.policy_warn_lbl = QLabel("")
        self.policy_warn_lbl.setWordWrap(True)
        self.policy_warn_lbl.setStyleSheet("color: #B45309; font-weight: 600;")
        self.submit_btn = QPushButton("Process Return & Post Refund")
        self.submit_btn.setMinimumHeight(42)
        self.submit_btn.setStyleSheet("font-weight: 700;")
        self.submit_btn.clicked.connect(self._on_process)
        right_summary.addWidget(self.est_refund_lbl)
        right_summary.addWidget(self.policy_warn_lbl)
        right_summary.addWidget(self.submit_btn)
        s_row.addLayout(right_summary, 1)

        p_lay.addWidget(settle_box)
        self.tabs.addTab(proc_tab, "Process Return")

        # Tab 2: Return History Log
        hist_tab = QWidget()
        h_lay = QVBoxLayout(hist_tab)

        htop = QHBoxLayout()
        self.hist_search = QLineEdit()
        self.hist_search.setPlaceholderText("Filter returns by Return No, Invoice No, or Customer...")
        self.hist_search.textChanged.connect(lambda _t: self._render_history())
        htop.addWidget(self.hist_search, 1)

        h_refresh = QPushButton("Refresh")
        h_refresh.clicked.connect(self.reload_history)
        htop.addWidget(h_refresh)

        if self.pm is not None:
            h_prev = QPushButton("True Preview Return Slip")
            h_prev.clicked.connect(self._on_preview_selected_return)
            h_print = QPushButton("Print Return Slip")
            h_print.clicked.connect(self._on_print_selected_return)
            htop.addWidget(h_prev)
            htop.addWidget(h_print)
        h_lay.addLayout(htop)

        self.hist_table = QTableWidget(0, 5)
        self.hist_table.setHorizontalHeaderLabels(["Return No", "Invoice No", "Customer", "Return Date", "Settlement Mode"])
        hhdr = self.hist_table.horizontalHeader()
        hhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for c in (0, 1, 3, 4):
            hhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.hist_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        h_lay.addWidget(self.hist_table, 1)

        self.tabs.addTab(hist_tab, "Return History (T63)")

    def load_invoice_no(self, invoice_no: str) -> None:
        self.tabs.setCurrentIndex(0)
        self.inv_edit.setText(invoice_no.strip())
        self._on_load_invoice()

    def _on_browse_invoices(self) -> None:
        dlg = _RecentPostedInvoicesDialog(
            sales_service=self.sales_service,
            settings_service=self.settings_service,
            actor_ctx=self.actor_ctx,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_invoice_no:
            self.load_invoice_no(dlg.selected_invoice_no)

    def _on_load_invoice(self) -> None:
        inv_no = self.inv_edit.text().strip()
        if not inv_no:
            return
        with self.sales_service.db.read_only() as conn:
            sale = self.sales_service.repo.get_sale_by_invoice_no(conn, inv_no)
        if sale is None:
            QMessageBox.warning(self, "Not Found", f"Invoice '{inv_no}' not found.")
            return
        if str(sale["status"]) != "POSTED":
            QMessageBox.warning(self, "Invalid Status", f"Invoice '{inv_no}' has status '{sale['status']}' and cannot be returned.")
            return

        detail = self.sales_service.get_sale_details(self.actor_ctx, int(sale["id"]))
        self._loaded_sale = detail

        order_repo = OrderRepository()
        with self.sales_service.db.read_only() as conn:
            cust = self.sales_service.repo.get_customer(conn, int(detail["customer_id"] or 1))
            prior_map = {
                int(ln["id"]): order_repo.get_already_returned_qty_milli(conn, int(ln["id"]))
                for ln in detail["lines"]
            }
        detail["_customer"] = cust

        posted_dt = datetime.fromisoformat(str(detail["posted_at"]).replace("Z", "+00:00"))
        age_days = (datetime.now(timezone.utc) - posted_dt).days
        max_window = int(self.settings_service.get("ret.max_return_window_days") or 7)
        window_status = f"Within {max_window}d window" if age_days <= max_window else f"OUT OF WINDOW ({age_days}d > {max_window}d — PIN required)"
        self.invoice_meta_lbl.setText(
            f"Invoice {detail['invoice_no']}  |  Customer: {cust['name']}  |  "
            f"Age: {age_days} days ({window_status})  |  Total: {self._fmt(int(detail['grand_total_paisa']))}  |  "
            f"Unpaid Balance: {self._fmt(int(detail['balance_paisa']))}"
        )

        self._line_meta = []
        lines = detail["lines"]
        self._suppress_table = True
        try:
            self.lines_table.setRowCount(len(lines))
            for idx, ln in enumerate(lines):
                sl_id = int(ln["id"])
                sold_m = int(ln["qty_milli"])
                prior_m = prior_map[sl_id]
                rem_m = max(0, sold_m - prior_m)
                is_roll = str(ln["item_type"]) == "ROLL_FABRIC"
                unit = str(ln["unit_code"])
                self._line_meta.append({
                    "sl_id": sl_id,
                    "sold_m": sold_m,
                    "prior_m": prior_m,
                    "rem_m": rem_m,
                    "is_roll": is_roll,
                    "unit_code": unit,
                    "line_total_paisa": int(ln["line_total_paisa"]),
                })

                desc = f"{ln['sku']} — {ln['name_en']}"
                if ln.get("attribute_signature"):
                    desc += f" ({ln['attribute_signature']})"
                if ln.get("roll_code"):
                    desc += f" [Roll {ln['roll_code']}]"

                for c_idx, txt in (
                    (0, str(sl_id)),
                    (1, desc),
                    (2, f"{format_qty_milli(sold_m, decimal_places=3 if is_roll else 0, is_continuous=is_roll)} {unit}"),
                    (3, f"{format_qty_milli(prior_m, decimal_places=3 if is_roll else 0, is_continuous=is_roll)} {unit}"),
                    (4, f"{format_qty_milli(rem_m, decimal_places=3 if is_roll else 0, is_continuous=is_roll)} {unit}"),
                ):
                    it = QTableWidgetItem(txt)
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if rem_m == 0:
                        it.setForeground(QColor("#94A3B8"))
                    self.lines_table.setItem(idx, c_idx, it)

                qty_it = QTableWidgetItem("0")
                if rem_m == 0:
                    qty_it.setFlags(qty_it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.lines_table.setItem(idx, 5, qty_it)

                disp = QComboBox()
                disp.addItems(["RESTOCK", "DAMAGED"])
                disp.setEnabled(rem_m > 0)
                self.lines_table.setCellWidget(idx, 6, disp)

                meas_it = QTableWidgetItem("" if is_roll else "N/A")
                if not is_roll or rem_m == 0:
                    meas_it.setFlags(meas_it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    meas_it.setForeground(QColor("#94A3B8"))
                self.lines_table.setItem(idx, 7, meas_it)

                est_it = QTableWidgetItem(self._fmt(0))
                est_it.setFlags(est_it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                est_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.lines_table.setItem(idx, 8, est_it)
        finally:
            self._suppress_table = False

        self._recompute_estimate()

    def _on_fill_full_remaining(self) -> None:
        if not self._line_meta:
            return
        self._suppress_table = True
        try:
            for idx, meta in enumerate(self._line_meta):
                rem = meta["rem_m"]
                txt = format_qty_milli(rem, decimal_places=3 if meta["is_roll"] else 0, is_continuous=meta["is_roll"])
                it = self.lines_table.item(idx, 5)
                if it is not None:
                    it.setText(txt if rem > 0 else "0")
        finally:
            self._suppress_table = False
        self._recompute_estimate()

    def _on_clear_qtys(self) -> None:
        self._suppress_table = True
        try:
            for idx in range(len(self._line_meta)):
                it = self.lines_table.item(idx, 5)
                if it is not None:
                    it.setText("0")
        finally:
            self._suppress_table = False
        self._recompute_estimate()

    def _on_line_cell_changed(self, _row: int, col: int) -> None:
        if self._suppress_table or col not in (5, 7):
            return
        self._recompute_estimate()

    def _recompute_estimate(self) -> None:
        total_refund = 0
        warns: list[str] = []
        has_roll_ret = False

        self._suppress_table = True
        try:
            for idx, meta in enumerate(self._line_meta):
                q_item = self.lines_table.item(idx, 5)
                est_item = self.lines_table.item(idx, 8)
                raw = (q_item.text().strip() if q_item else "0") or "0"
                line_ref = 0
                try:
                    qty_m = to_milli(raw)
                    if qty_m < 0:
                        warns.append(f"Row {idx + 1}: Return qty cannot be negative.")
                    elif qty_m > meta["rem_m"]:
                        warns.append(
                            f"Row {idx + 1}: Requested qty exceeds remaining returnable ({meta['rem_m']/1000:.3f})."
                        )
                    elif qty_m > 0:
                        line_ref = int(
                            (
                                (Decimal(meta["line_total_paisa"]) * Decimal(qty_m))
                                / Decimal(meta["sold_m"])
                            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                        )
                        total_refund += line_ref
                        if meta["is_roll"]:
                            has_roll_ret = True
                            m_item = self.lines_table.item(idx, 7)
                            m_raw = m_item.text().strip() if m_item else ""
                            if m_raw and m_raw != "N/A":
                                meas_m = to_milli(m_raw)
                                if meas_m > qty_m:
                                    warns.append(f"Row {idx + 1}: Measured length cannot exceed return qty.")
                except Exception:
                    warns.append(f"Row {idx + 1}: Invalid numeric quantity.")
                if est_item is not None:
                    est_item.setText(self._fmt(line_ref))
        finally:
            self._suppress_table = False

        self.est_refund_lbl.setText(f"Estimated Refund: {self._fmt(total_refund)}")

        if self._loaded_sale is not None:
            cust = self._loaded_sale.get("_customer") or {}
            mode = self.mode_combo.currentText()
            if mode == "STORE_CREDIT" and int(cust.get("is_walkin") or 0) == 1:
                warns.append("Store Credit requires a named customer (Walk-In cannot hold Store Credit).")
            if mode == "CASH_REFUND" and total_refund > 0 and self.return_service.workstation is not None:
                with self.sales_service.db.read_only() as conn:
                    shift = SalesRepository().get_open_shift_for_workstation(
                        conn, self.return_service.workstation.workstation_id
                    )
                if shift is None:
                    warns.append("No OPEN cash shift on workstation — CASH_REFUND requires opening shift (SCR-23).")
            if has_roll_ret and not bool(self.settings_service.get("ret.allow_cut_fabric_return")):
                warns.append("Cut fabric roll return requires Manager PIN approval.")
            approve_above = int(self.settings_service.get("ret.manager_approve_above_paisa") or 0)
            if approve_above > 0 and total_refund > approve_above:
                warns.append(f"Refund > {self._fmt(approve_above)} requires Manager PIN approval.")

        self.policy_warn_lbl.setText("\n".join(warns))

    def _on_process(self) -> None:
        if self._loaded_sale is None:
            QMessageBox.information(self, "No Invoice", "Load a posted invoice first.")
            return

        req_lines: list[SaleReturnLineInput] = []
        try:
            for idx, meta in enumerate(self._line_meta):
                qty_txt = self.lines_table.item(idx, 5).text().strip()
                if not qty_txt:
                    continue
                qty_m = to_milli(qty_txt)
                if qty_m <= 0:
                    continue
                if qty_m > meta["rem_m"]:
                    raise ValidationError(
                        f"Over-return rejected at row {idx + 1}: max returnable is {meta['rem_m'] / 1000:.3f}."
                    )
                disp_w = self.lines_table.cellWidget(idx, 6)
                disp = disp_w.currentText() if isinstance(disp_w, QComboBox) else "RESTOCK"
                meas_txt = self.lines_table.item(idx, 7).text().strip() if meta["is_roll"] else ""
                req_lines.append(
                    SaleReturnLineInput(
                        sale_line_id=meta["sl_id"],
                        qty=qty_txt,
                        disposition=disp,
                        measured_length=meas_txt if meas_txt else None,
                    )
                )
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Return Input Error")
            return
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, ValidationError(str(exc)), title="Return Input Error")
            return

        if not req_lines:
            QMessageBox.information(self, "No Return Lines", "Enter a non-zero Return Qty on at least one row.")
            return

        sale_id = int(self._loaded_sale["id"])
        mode = self.mode_combo.currentText()
        reason = self.reason_edit.text().strip()

        try:
            res = self.return_service.create_sale_return(
                self.actor_ctx,
                sale_id=sale_id,
                lines=req_lines,
                settlement_mode=mode,
                reason=reason,
            )
            self._after_return_posted(res)
        except BedsheetPOSError as exc:
            if "Manager PIN" in str(exc) or "pos.approve_return" in str(exc):
                pin_dlg = ManagerPinDialog(
                    self.auth_service,
                    action_label="Approve Restricted Sale Return",
                    required_permission="pos.approve_return",
                    parent=self,
                )
                if pin_dlg.exec() == pin_dlg.DialogCode.Accepted:
                    creds = (pin_dlg.username_edit.text().strip(), pin_dlg.pin_edit.text().strip())
                    try:
                        res = self.return_service.create_sale_return(
                            self.actor_ctx,
                            sale_id=sale_id,
                            lines=req_lines,
                            settlement_mode=mode,
                            approver_pin_creds=creds,
                            reason=reason,
                        )
                        self._after_return_posted(res)
                        return
                    except BedsheetPOSError as exc2:
                        show_error_dialog(self, exc2, title="Return Failed")
                        return
                return
            show_error_dialog(self, exc, title="Return Failed")

    def _after_return_posted(self, res) -> None:
        self.reason_edit.clear()
        self.load_invoice_no(str(self._loaded_sale["invoice_no"]))
        self.reload_history()

        msg = f"{res.return_no} posted cleanly.\nMode: {res.settlement_mode}\nRefund: {self._fmt(res.refund_total_paisa)}"
        if self.pm is not None:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("Return Posted")
            box.setText(msg)
            print_btn = box.addButton("Print Return Slip", QMessageBox.ButtonRole.ActionRole)
            ok_btn = box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
            box.setDefaultButton(ok_btn)
            box.exec()
            if box.clickedButton() == print_btn:
                self._print_return_slip(res.return_id)
        else:
            QMessageBox.information(self, "Return Posted", msg)

    def reload_history(self) -> None:
        try:
            self._history_rows = self.return_service.list_sale_returns(self.actor_ctx)
        except Exception:  # noqa: BLE001
            self._history_rows = []
        self._render_history()

    def _render_history(self) -> None:
        q = self.hist_search.text().strip().lower()
        filtered = [
            r
            for r in self._history_rows
            if not q
            or q in str(r.get("return_no") or "").lower()
            or q in str(r.get("invoice_no") or "").lower()
            or q in str(r.get("customer_name") or "").lower()
        ]
        self.hist_table.setRowCount(len(filtered))
        for idx, r in enumerate(filtered):
            it0 = QTableWidgetItem(str(r["return_no"]))
            it0.setData(Qt.ItemDataRole.UserRole, int(r["id"]))
            self.hist_table.setItem(idx, 0, it0)
            self.hist_table.setItem(idx, 1, QTableWidgetItem(str(r.get("invoice_no") or "")))
            self.hist_table.setItem(idx, 2, QTableWidgetItem(str(r.get("customer_name") or "Walk-In")))
            self.hist_table.setItem(idx, 3, QTableWidgetItem(str(r.get("return_date") or "")))
            self.hist_table.setItem(idx, 4, QTableWidgetItem(str(r.get("settlement_mode") or "")))

    def _selected_history_return_id(self) -> int | None:
        row = self.hist_table.currentRow()
        if row < 0:
            return None
        it = self.hist_table.item(row, 0)
        return int(it.data(Qt.ItemDataRole.UserRole)) if it else None

    def _build_return_slip_lines(self, return_id: int) -> list[tuple[str, str]]:
        with self.sales_service.db.read_only() as conn:
            hdr = conn.execute(
                """
                SELECT sr.*, s.invoice_no, c.name AS customer_name
                FROM sale_returns sr
                JOIN sales s ON s.id = sr.sale_id
                LEFT JOIN customers c ON c.id = s.customer_id
                WHERE sr.id = ?;
                """,
                (return_id,),
            ).fetchone()
            if hdr is None:
                return [("Return ID:", str(return_id))]
            r_lines = conn.execute(
                """
                SELECT rl.*, sl.qty_milli AS sold_qty_milli, sl.line_total_paisa,
                       v.sku, p.name_en, p.item_type, u.code AS unit_code
                FROM return_lines rl
                JOIN sale_lines sl ON sl.id = rl.sale_line_id
                JOIN variants v ON v.id = sl.variant_id
                JOIN products p ON p.id = v.product_id
                JOIN units u ON u.id = sl.unit_id
                WHERE rl.return_id = ?
                ORDER BY rl.id ASC;
                """,
                (return_id,),
            ).fetchall()

        lines: list[tuple[str, str]] = [
            ("Document:", "SALES RETURN / CREDIT SLIP"),
            ("Return No:", str(hdr["return_no"])),
            ("Invoice No:", str(hdr["invoice_no"])),
            ("Customer:", str(hdr["customer_name"] or "Walk-In Customer")),
            ("Return Date:", str(hdr["return_date"])),
            ("Settlement:", str(hdr["settlement_mode"])),
        ]
        total_refund = 0
        for r in r_lines:
            qty_m = int(r["qty_milli"])
            sold_m = int(r["sold_qty_milli"])
            ref_p = int(
                ((Decimal(int(r["line_total_paisa"])) * Decimal(qty_m)) / Decimal(sold_m)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            total_refund += ref_p
            is_roll = str(r["item_type"]) == "ROLL_FABRIC"
            q_str = format_qty_milli(qty_m, decimal_places=3 if is_roll else 0, is_continuous=is_roll)
            lines.append((f"{r['sku']} {r['name_en'][:18]}", f"{q_str} {r['unit_code']} [{r['disposition']}] {self._fmt(ref_p)}"))
        lines.append(("Total Refund:", self._fmt(total_refund)))
        return lines

    def _on_preview_selected_return(self) -> None:
        rid = self._selected_history_return_id()
        if rid is None or self.pm is None:
            return
        try:
            _, preview = self.pm.preview_document(
                document_type="POS_RECEIPT",
                source_type="SALE_RETURN",
                source_id=rid,
                extra_lines=self._build_return_slip_lines(rid),
            )
            PrintPreviewDialog(
                preview,
                on_print_callback=lambda: self._print_return_slip(rid),
                parent=self,
            ).exec()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Return Preview Failed")

    def _on_print_selected_return(self) -> None:
        rid = self._selected_history_return_id()
        if rid is not None:
            self._print_return_slip(rid)

    def _print_return_slip(self, return_id: int) -> None:
        if self.pm is None:
            return
        try:
            res = self.pm.print_document(
                self.actor_ctx,
                document_type="POS_RECEIPT",
                source_type="SALE_RETURN",
                source_id=return_id,
                extra_lines=self._build_return_slip_lines(return_id),
                async_dispatch=False,
            )
            if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                QMessageBox.warning(
                    self,
                    "Printer Offline",
                    f"Return slip Job #{res.job_id} FAILED ({res.error_code or 'Printer offline'}).",
                )
            else:
                QMessageBox.information(self, "Return Slip Printed", f"Print Job #{res.job_id}: {res.status}")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Print Return Slip Failed")
