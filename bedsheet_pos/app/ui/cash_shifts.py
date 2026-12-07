"""Cash Shifts, Drawer Movements & Denomination Closing Screen (SCR-23)."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.services.auth_service import AuthService, SecurityContext
from app.services.cash_service import CashAndStocktakeService, PKR_DENOMINATIONS, compute_denomination_total_paisa
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class CashShiftsScreen(QWidget):
    """SCR-23: Open cash shift, pay-in/cash-drop, denomination count close & Z-report shift ledger inspection."""

    def __init__(
        self,
        *,
        cash_service: CashAndStocktakeService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cash_service = cash_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.print_manager = print_manager
        self._denom_spins: dict[int, QSpinBox] = {}
        self._open_summary: dict[str, Any] | None = None
        self._shifts_cache: list[dict[str, Any]] = []
        self._inspected_shift_id: int | None = None
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("Cash Shifts, Drawer Ledger & Denomination Close (SCR-23)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        top = QHBoxLayout()
        self.status_lbl = QLabel("Checking open shift...")
        self.status_lbl.setStyleSheet("font-weight: bold;")
        top.addWidget(self.status_lbl, 1)

        self.open_btn = QPushButton("Open Shift")
        self.open_btn.clicked.connect(self._on_open_shift)
        self.payin_btn = QPushButton("Cash Pay-In (+)")
        self.payin_btn.clicked.connect(lambda: self._on_adjust("IN"))
        self.drop_btn = QPushButton("Cash Drop (-)")
        self.drop_btn.clicked.connect(lambda: self._on_adjust("OUT"))
        top.addWidget(self.open_btn)
        top.addWidget(self.payin_btn)
        top.addWidget(self.drop_btn)
        if self.print_manager is not None:
            self.zrep_btn = QPushButton("Print / Preview Z-Report")
            self.zrep_btn.clicked.connect(self._on_print_z_report)
            top.addWidget(self.zrep_btn)
        layout.addLayout(top)

        mid = QHBoxLayout()

        # Left: Denomination counter to Close Shift
        denom_box = QGroupBox("Close Shift Denomination Count (PKR)")
        dv = QVBoxLayout(denom_box)
        grid = QGridLayout()
        for idx, d in enumerate(PKR_DENOMINATIONS):
            r = idx % 5
            c = (idx // 5) * 2
            grid.addWidget(QLabel(f"Rs. {d}:"), r, c)
            sp = QSpinBox()
            sp.setRange(0, 100000)
            sp.valueChanged.connect(self._recalc_denom_total)
            grid.addWidget(sp, r, c + 1)
            self._denom_spins[d] = sp
        dv.addLayout(grid)

        form = QFormLayout()
        self.counted_lbl = QLabel("Rs. 0")
        self.expected_lbl = QLabel("Rs. 0")
        self.variance_lbl = QLabel("Rs. 0")
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("Required if variance exceeds tolerance...")
        form.addRow("Expected Cash:", self.expected_lbl)
        form.addRow("Counted Total:", self.counted_lbl)
        form.addRow("Variance:", self.variance_lbl)
        form.addRow("Variance Reason:", self.reason_edit)
        dv.addLayout(form)

        self.close_btn = QPushButton("Close Current Shift")
        self.close_btn.clicked.connect(self._on_close_shift)
        dv.addWidget(self.close_btn)
        mid.addWidget(denom_box, 1)

        # Right: Movements in Open or Selected Historical Shift
        self.mv_box = QGroupBox("Shift Drawer Movements")
        mv_l = QVBoxLayout(self.mv_box)
        self.mv_table = QTableWidget(0, 5)
        self.mv_table.setHorizontalHeaderLabels(["Time", "Dir", "Source", "Amount", "Reason"])
        mh = self.mv_table.horizontalHeader()
        for col in (0, 1, 2, 3):
            mh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        mh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.mv_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.mv_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        mv_l.addWidget(self.mv_table)
        mid.addWidget(self.mv_box, 1)

        layout.addLayout(mid, 1)

        # Bottom: Shift History
        layout.addWidget(QLabel("Shift History (Click any row to inspect drawer movements)"))
        self.shifts_table = QTableWidget(0, 8)
        self.shifts_table.setHorizontalHeaderLabels(
            ["Shift ID", "Workstation", "Opened By", "Opened At", "Float", "Expected", "Counted", "Variance / Status"]
        )
        sh = self.shifts_table.horizontalHeader()
        for col in (0, 1, 3, 4, 5, 6, 7):
            sh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.shifts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.shifts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.shifts_table.itemSelectionChanged.connect(self._on_select_shift)
        layout.addWidget(self.shifts_table, 1)

    def _fmt(self, paisa: int | None) -> str:
        if paisa is None:
            return "-"
        sym = str(self.settings_service.get("reg.currency_symbol"))
        dec = int(self.settings_service.get("reg.currency_decimals"))
        return format_money_pkr(int(paisa), symbol=sym, decimals=dec)

    def _recalc_denom_total(self) -> None:
        denoms = {d: sp.value() for d, sp in self._denom_spins.items()}
        counted = compute_denomination_total_paisa(denoms)
        self.counted_lbl.setText(self._fmt(counted))
        if self._open_summary:
            exp = int(self._open_summary["expected_cash_paisa"])
            self.expected_lbl.setText(self._fmt(exp))
            self.variance_lbl.setText(self._fmt(counted - exp))
        else:
            self.expected_lbl.setText("-")
            self.variance_lbl.setText("-")

    def _load_shift_movements(self, shift_id: int) -> None:
        details = self.cash_service.get_shift_summary(self.actor_ctx, shift_id)
        sh_info = details.get("shift") or {}
        st = str(sh_info.get("status") or "")
        self.mv_box.setTitle(
            f"Shift #{shift_id} Drawer Movements ({st}) — Expected: {self._fmt(details.get('expected_cash_paisa'))}"
        )
        self._inspected_shift_id = shift_id
        self.mv_table.setRowCount(0)
        for m in details.get("movements", []):
            r = self.mv_table.rowCount()
            self.mv_table.insertRow(r)
            self.mv_table.setItem(r, 0, QTableWidgetItem(str(m["created_at"])[:19]))
            self.mv_table.setItem(r, 1, QTableWidgetItem(m["direction"]))
            self.mv_table.setItem(r, 2, QTableWidgetItem(m["source_type"]))
            self.mv_table.setItem(r, 3, QTableWidgetItem(self._fmt(m["amount_paisa"])))
            self.mv_table.setItem(r, 4, QTableWidgetItem(m["reason"]))

    def _on_select_shift(self) -> None:
        row = self.shifts_table.currentRow()
        if not (0 <= row < len(self._shifts_cache)):
            return
        sid = int(self._shifts_cache[row]["id"])
        try:
            self._load_shift_movements(sid)
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Shift Ledger")

    def refresh(self) -> None:
        try:
            self._open_summary = self.cash_service.get_open_shift(self.actor_ctx)
            has_open = self._open_summary is not None
            self.open_btn.setEnabled(not has_open)
            self.payin_btn.setEnabled(has_open)
            self.drop_btn.setEnabled(has_open)
            self.close_btn.setEnabled(has_open)

            if has_open:
                sid = int(self._open_summary["shift"]["id"])
                self.status_lbl.setText(
                    f"Shift #{sid} OPEN | Float: {self._fmt(self._open_summary['opening_float_paisa'])} | Expected: {self._fmt(self._open_summary['expected_cash_paisa'])}"
                )
            else:
                self.status_lbl.setText("No OPEN cash shift on this workstation.")

            self._recalc_denom_total()

            self._shifts_cache = self.cash_service.list_shifts(self.actor_ctx)
            self.shifts_table.setRowCount(0)
            for s in self._shifts_cache:
                r = self.shifts_table.rowCount()
                self.shifts_table.insertRow(r)
                self.shifts_table.setItem(r, 0, QTableWidgetItem(str(s["id"])))
                self.shifts_table.setItem(r, 1, QTableWidgetItem(s["workstation_id"]))
                self.shifts_table.setItem(r, 2, QTableWidgetItem(s.get("opened_by_name") or ""))
                self.shifts_table.setItem(r, 3, QTableWidgetItem(str(s["opened_at"])[:19]))
                self.shifts_table.setItem(r, 4, QTableWidgetItem(self._fmt(s["opening_float_paisa"])))
                self.shifts_table.setItem(r, 5, QTableWidgetItem(self._fmt(s["expected_cash_paisa"])))
                self.shifts_table.setItem(r, 6, QTableWidgetItem(self._fmt(s["counted_paisa"])))
                st = s["status"] if s["variance_paisa"] is None else f"{self._fmt(s['variance_paisa'])} ({s['status']})"
                self.shifts_table.setItem(r, 7, QTableWidgetItem(st))

            if has_open:
                self._load_shift_movements(int(self._open_summary["shift"]["id"]))
            elif self._shifts_cache:
                target_id = self._inspected_shift_id or int(self._shifts_cache[0]["id"])
                self._load_shift_movements(target_id)
            else:
                self.mv_box.setTitle("Shift Drawer Movements")
                self.mv_table.setRowCount(0)
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_open_shift(self) -> None:
        default_pkr = int(self.settings_service.get("cash.opening_float_default_paisa")) // 100
        val, ok = QInputDialog.getText(self, "Open Cash Shift", "Opening Float (PKR):", text=str(default_pkr))
        if not ok:
            return
        try:
            self.cash_service.open_shift(self.actor_ctx, opening_float_paisa=pkr_to_paisa(val.strip() or "0"))
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_adjust(self, direction: str) -> None:
        amt_txt, ok = QInputDialog.getText(self, f"Cash {direction}", "Amount (PKR):")
        if not ok or not amt_txt.strip():
            return
        reason, ok2 = QInputDialog.getText(self, f"Cash {direction}", "Reason / Note:")
        if not ok2 or not reason.strip():
            return
        try:
            self.cash_service.record_cash_drawer_adjustment(
                self.actor_ctx,
                direction=direction,
                amount_paisa=pkr_to_paisa(amt_txt.strip()),
                reason=reason.strip(),
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_close_shift(self) -> None:
        if self._open_summary is None:
            return
        sid = int(self._open_summary["shift"]["id"])
        denoms = {d: sp.value() for d, sp in self._denom_spins.items()}
        counted = compute_denomination_total_paisa(denoms)
        variance = counted - int(self._open_summary["expected_cash_paisa"])
        tol = int(self.settings_service.get("cash.variance_tolerance_paisa"))
        deny_unapp = bool(self.settings_service.get("cash.deny_close_with_variance_unapproved"))

        approver: SecurityContext | None = None
        if abs(variance) > tol and deny_unapp and not self.actor_ctx.has_permission("cash.approve_variance"):
            dlg = ManagerPinDialog(
                self.auth_service,
                action_label="Approve Cash Shift Variance",
                required_permission="cash.approve_variance",
                parent=self,
            )
            if dlg.exec() != ManagerPinDialog.DialogCode.Accepted or dlg.approver_ctx is None:
                return
            approver = dlg.approver_ctx

        try:
            res = self.cash_service.close_shift(
                self.actor_ctx,
                shift_id=sid,
                denominations=denoms,
                variance_reason=self.reason_edit.text().strip(),
                approver_ctx=approver,
            )
            QMessageBox.information(
                self,
                "Shift Closed",
                f"Shift #{sid} closed.\nExpected: {self._fmt(res['expected_cash_paisa'])}\nCounted: {self._fmt(counted)}\nVariance: {self._fmt(variance)}",
            )
            for sp in self._denom_spins.values():
                sp.setValue(0)
            self.reason_edit.clear()
            self._inspected_shift_id = sid
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_print_z_report(self) -> None:
        if self.print_manager is None:
            return
        sid = self._inspected_shift_id
        if sid is None and self._open_summary is not None:
            sid = int(self._open_summary["shift"]["id"])
        if sid is None and self._shifts_cache:
            sid = int(self._shifts_cache[0]["id"])
        if sid is None:
            QMessageBox.information(self, "No Shift", "Open or select a cash shift first.")
            return
        try:
            summary = self.cash_service.get_shift_summary(self.actor_ctx, sid)
            sh = summary["shift"]
            extra: list[tuple[str, str]] = [
                ("Shift ID:", f"#{sid}"),
                ("Workstation:", str(sh["workstation_id"])),
                ("Status:", str(sh["status"])),
                ("Opened By:", str(sh.get("opened_by_name") or "")),
                ("Opened At:", str(sh["opened_at"])[:19]),
                ("Opening Float:", self._fmt(summary["opening_float_paisa"])),
                ("Total Cash In:", self._fmt(summary["cash_in_paisa"])),
                ("Total Cash Out:", self._fmt(summary["cash_out_paisa"])),
                ("Expected Drawer Cash:", self._fmt(summary["expected_cash_paisa"])),
            ]
            if sh.get("counted_paisa") is not None:
                extra.append(("Counted Cash:", self._fmt(sh["counted_paisa"])))
                extra.append(("Variance:", self._fmt(sh.get("variance_paisa"))))
            for grp in summary.get("by_source") or []:
                extra.append(
                    (f"{grp['direction']} {grp['source_type']} ({grp['tx_count']}x)", self._fmt(int(grp["total_paisa"])))
                )

            _, preview = self.print_manager.preview_document(
                document_type="SHIFT_SUMMARY",
                source_type="CASH_SESSION",
                source_id=sid,
                extra_lines=extra,
            )

            def _do_print() -> None:
                res = self.print_manager.print_document(
                    self.actor_ctx,
                    document_type="SHIFT_SUMMARY",
                    source_type="CASH_SESSION",
                    source_id=sid,
                    extra_lines=extra,
                    async_dispatch=False,
                )
                if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                    QMessageBox.warning(
                        self,
                        "Printer Offline",
                        f"Z-Report Print Job #{res.job_id} queued as FAILED ({res.error_code or 'Printer unreachable'}).",
                    )
                else:
                    QMessageBox.information(self, "Printed", f"Z-Report Job #{res.job_id}: {res.status}.")

            PrintPreviewDialog(preview, on_print_callback=_do_print, parent=self).exec()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Print Z-Report Failed")
