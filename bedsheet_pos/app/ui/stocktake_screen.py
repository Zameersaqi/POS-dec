"""Physical Stocktake / Inventory Count Screen (SCR-09)."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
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

from app.domain.quantity import format_qty_milli
from app.services.auth_service import AuthService, SecurityContext
from app.services.cash_service import CashAndStocktakeService
from app.services.product_service import ProductService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog


class StocktakeScreen(QWidget):
    """SCR-09: Blind/Standard stock counts, fast barcode scan-to-count, manager variance approval, and posting."""

    def __init__(
        self,
        *,
        cash_service: CashAndStocktakeService,
        auth_service: AuthService,
        actor_ctx: SecurityContext,
        product_service: ProductService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cash_service = cash_service
        self.auth_service = auth_service
        self.actor_ctx = actor_ctx
        self.product_service = product_service
        self._selected_count_id: int | None = None
        self._current_doc: dict[str, Any] | None = None
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        title = QLabel("Physical Stocktake & Variance Approval (SCR-09)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top.addWidget(title)
        top.addStretch(1)

        self.loc_combo = QComboBox()
        self.loc_combo.addItems(["SELLABLE", "QUARANTINE"])
        top.addWidget(QLabel("Location:"))
        top.addWidget(self.loc_combo)

        self.blind_chk = QCheckBox("Blind Mode")
        try:
            self.blind_chk.setChecked(bool(self.cash_service.settings_service.get("count.blind_default")))
        except Exception:  # noqa: BLE001
            self.blind_chk.setChecked(True)
        top.addWidget(self.blind_chk)

        new_btn = QPushButton("Start New Stocktake")
        new_btn.setVisible(self.actor_ctx.has_permission("inventory.stocktake"))
        new_btn.clicked.connect(self._on_new_count)
        top.addWidget(new_btn)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.addWidget(QLabel("Stocktake Sessions"))
        self.counts_table = QTableWidget(0, 6)
        self.counts_table.setHorizontalHeaderLabels(["ID", "Count No", "Location", "Blind", "Progress", "Status"])
        self.counts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.counts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        ch = self.counts_table.horizontalHeader()
        for col in (0, 2, 3, 4, 5):
            ch.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        ch.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.counts_table.itemSelectionChanged.connect(self._on_select_count)
        lv.addWidget(self.counts_table)
        splitter.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        self.detail_hdr = QLabel("Select a Stocktake Session")
        self.detail_hdr.setStyleSheet("font-weight: bold;")
        rv.addWidget(self.detail_hdr)

        # Fast scan & filter bar
        scan_bar = QHBoxLayout()
        self.scan_edit = QLineEdit()
        self.scan_edit.setPlaceholderText("Scan Barcode / Enter SKU and press Enter to count...")
        self.scan_edit.returnPressed.connect(self._on_scan_line)
        scan_bar.addWidget(self.scan_edit, 2)

        self.line_filter = QComboBox()
        self.line_filter.addItems(["All Lines", "Uncounted Only", "Counted Only"])
        self.line_filter.currentIndexChanged.connect(self._render_lines)
        scan_bar.addWidget(self.line_filter, 1)
        rv.addLayout(scan_bar)

        self.lines_table = QTableWidget(0, 6)
        self.lines_table.setHorizontalHeaderLabels(["SKU", "Product", "Unit", "Expected", "Counted", "Variance"])
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lh = self.lines_table.horizontalHeader()
        for col in (0, 2, 3, 4, 5):
            lh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.lines_table.itemDoubleClicked.connect(lambda _it: self._on_enter_count())
        rv.addWidget(self.lines_table)

        act = QHBoxLayout()
        enter_btn = QPushButton("Enter Counted Qty")
        enter_btn.clicked.connect(self._on_enter_count)
        submit_btn = QPushButton("Submit For Approval")
        submit_btn.clicked.connect(self._on_submit)
        approve_btn = QPushButton("Approve & Post Variances")
        approve_btn.clicked.connect(self._on_approve_post)
        act.addWidget(enter_btn)
        act.addWidget(submit_btn)
        act.addWidget(approve_btn)
        act.addStretch(1)
        rv.addLayout(act)

        splitter.addWidget(right)
        splitter.setSizes([380, 620])
        layout.addWidget(splitter, 1)

    def refresh(self) -> None:
        try:
            counts = self.cash_service.list_stock_counts(self.actor_ctx)
            self.counts_table.setRowCount(0)
            for r in counts:
                idx = self.counts_table.rowCount()
                self.counts_table.insertRow(idx)
                it = QTableWidgetItem(str(r["id"]))
                it.setData(Qt.ItemDataRole.UserRole, int(r["id"]))
                self.counts_table.setItem(idx, 0, it)
                self.counts_table.setItem(idx, 1, QTableWidgetItem(r["count_no"]))
                self.counts_table.setItem(idx, 2, QTableWidgetItem(r["location_code"]))
                self.counts_table.setItem(idx, 3, QTableWidgetItem("YES" if int(r["blind"]) else "NO"))
                self.counts_table.setItem(idx, 4, QTableWidgetItem(f"{r['counted_lines']}/{r['line_count']}"))
                self.counts_table.setItem(idx, 5, QTableWidgetItem(r["status"]))
            if self._selected_count_id is not None:
                self._load_count(self._selected_count_id)
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Stocktakes")

    def _on_select_count(self) -> None:
        row = self.counts_table.currentRow()
        if row < 0:
            return
        cid = int(self.counts_table.item(row, 0).data(Qt.ItemDataRole.UserRole))
        self._load_count(cid)

    def _load_count(self, count_id: int) -> None:
        try:
            doc = self.cash_service.get_stock_count(self.actor_ctx, count_id)
            self._selected_count_id = count_id
            self._current_doc = doc
            counted_cnt = sum(1 for ln in doc["lines"] if ln["counted_base_milli"] is not None)
            self.detail_hdr.setText(
                f"{doc['count_no']} | Location: {doc['location_code']} | Status: {doc['status']} | "
                f"Blind: {'Yes' if doc['blind'] else 'No'} | Counted: {counted_cnt}/{len(doc['lines'])}"
            )
            self._render_lines()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Stocktake Lines")

    def _render_lines(self) -> None:
        if not self._current_doc:
            self.lines_table.setRowCount(0)
            return
        mode = self.line_filter.currentText()
        self.lines_table.setRowCount(0)
        for ln in self._current_doc["lines"]:
            is_counted = ln["counted_base_milli"] is not None
            if mode == "Uncounted Only" and is_counted:
                continue
            if mode == "Counted Only" and not is_counted:
                continue
            idx = self.lines_table.rowCount()
            self.lines_table.insertRow(idx)
            sku_it = QTableWidgetItem(ln["sku"])
            sku_it.setData(Qt.ItemDataRole.UserRole, int(ln["variant_id"]))
            sku_it.setData(Qt.ItemDataRole.UserRole + 1, ln)
            self.lines_table.setItem(idx, 0, sku_it)
            self.lines_table.setItem(idx, 1, QTableWidgetItem(ln["name_en"]))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(ln["unit_code"]))
            exp_txt = "HIDDEN (BLIND)" if ln["expected_base_milli"] is None else format_qty_milli(ln["expected_base_milli"])
            cnt_txt = "" if ln["counted_base_milli"] is None else format_qty_milli(ln["counted_base_milli"])
            var_txt = "HIDDEN" if ln["variance_base_milli"] is None else format_qty_milli(ln["variance_base_milli"])
            self.lines_table.setItem(idx, 3, QTableWidgetItem(exp_txt))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(cnt_txt))
            self.lines_table.setItem(idx, 5, QTableWidgetItem(var_txt))

    def _on_scan_line(self) -> None:
        raw = self.scan_edit.text().strip()
        self.scan_edit.clear()
        if not raw or self._current_doc is None or self._selected_count_id is None:
            return
        target_vid: int | None = None
        if self.product_service is not None:
            try:
                v = self.product_service.resolve_barcode_or_sku(self.actor_ctx, raw)
                if v is not None:
                    target_vid = int(v["id"])
            except Exception:  # noqa: BLE001
                target_vid = None

        matched_line: dict[str, Any] | None = None
        for ln in self._current_doc["lines"]:
            if target_vid is not None and int(ln["variant_id"]) == target_vid:
                matched_line = ln
                break
            if str(ln["sku"]).strip().lower() == raw.lower():
                matched_line = ln
                break

        if matched_line is None:
            QMessageBox.warning(self, "Not Found", f"SKU / Barcode '{raw}' is not in this stocktake sheet.")
            return
        self._prompt_and_record_line(matched_line)
        self.scan_edit.setFocus()

    def _on_new_count(self) -> None:
        try:
            doc = self.cash_service.create_stock_count(
                self.actor_ctx,
                location_code=self.loc_combo.currentText(),
                blind=self.blind_chk.isChecked(),
            )
            self._selected_count_id = int(doc["id"])
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Start Stocktake")

    def _prompt_and_record_line(self, ln: dict[str, Any]) -> None:
        if self._selected_count_id is None:
            return
        vid = int(ln["variant_id"])
        sku = str(ln["sku"])
        unit = str(ln["unit_code"])
        cur = "" if ln["counted_base_milli"] is None else format_qty_milli(ln["counted_base_milli"])
        val, ok = QInputDialog.getText(
            self,
            "Enter Counted Quantity",
            f"Physical count for {sku} — {ln['name_en']} ({unit}):",
            text=cur,
        )
        if not ok or not val.strip():
            return
        try:
            self.cash_service.record_counted_qty(
                self.actor_ctx,
                count_id=self._selected_count_id,
                variant_id=vid,
                counted_qty=val.strip(),
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Record Count")

    def _on_enter_count(self) -> None:
        if self._selected_count_id is None:
            return
        row = self.lines_table.currentRow()
        if row < 0:
            return
        ln = self.lines_table.item(row, 0).data(Qt.ItemDataRole.UserRole + 1)
        if ln:
            self._prompt_and_record_line(ln)

    def _on_submit(self) -> None:
        if self._selected_count_id is None:
            return
        try:
            self.cash_service.submit_stock_count(self.actor_ctx, self._selected_count_id)
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Submit Stocktake")

    def _on_approve_post(self) -> None:
        if self._selected_count_id is None:
            return
        approver: SecurityContext | None = None
        if not self.actor_ctx.has_permission("inventory.approve_count"):
            dlg = ManagerPinDialog(
                self.auth_service,
                action_label="Approve Stocktake Variance",
                required_permission="inventory.approve_count",
                parent=self,
            )
            if dlg.exec() != ManagerPinDialog.DialogCode.Accepted or dlg.approver_ctx is None:
                return
            approver = dlg.approver_ctx
        try:
            doc = self.cash_service.approve_and_post_stock_count(
                self.actor_ctx, self._selected_count_id, approver_ctx=approver
            )
            QMessageBox.information(self, "Stocktake Posted", f"{doc['count_no']} posted to inventory ledger.")
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Approve Stocktake")
