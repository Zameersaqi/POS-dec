"""Reports Hub Screen (SCR-25) hosting all 24 SQL Reports (R01-R24) with CSV, Vector PDF & XLSX Export."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr
from app.services.auth_service import SecurityContext
from app.services.report_service import REPORT_CATALOG, ReportResult, ReportService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class ReportsHubScreen(QWidget):
    """SCR-25: Interactive viewer & multi-format exporter for R01-R24 SQL reports."""

    def __init__(
        self,
        *,
        report_service: ReportService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.report_service = report_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._last_result: ReportResult | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        title = QLabel("Reports Hub — 24 SQL Reports (SCR-25)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top.addWidget(title)
        top.addStretch(1)

        top.addWidget(QLabel("From:"))
        self.from_edit = QLineEdit((date.today() - timedelta(days=30)).isoformat())
        self.from_edit.setMaximumWidth(110)
        top.addWidget(self.from_edit)

        top.addWidget(QLabel("To:"))
        self.to_edit = QLineEdit(date.today().isoformat())
        self.to_edit.setMaximumWidth(110)
        top.addWidget(self.to_edit)

        run_btn = QPushButton("Run Report")
        run_btn.clicked.connect(self._on_run)
        top.addWidget(run_btn)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.list_widget = QListWidget()
        for defn in REPORT_CATALOG:
            item = QListWidgetItem(f"[{defn.code}] {defn.title} ({defn.category})")
            item.setData(Qt.ItemDataRole.UserRole, defn.code)
            self.list_widget.addItem(item)
        self.list_widget.setCurrentRow(0)
        self.list_widget.itemSelectionChanged.connect(self._on_run)
        splitter.addWidget(self.list_widget)

        right = QWidget()
        rv = QVBoxLayout(right)
        self.report_hdr = QLabel("Select a report and click Run Report")
        self.report_hdr.setStyleSheet("font-weight: bold;")
        rv.addWidget(self.report_hdr)

        self.table = QTableWidget(0, 0)
        rv.addWidget(self.table, 1)

        foot = QHBoxLayout()
        self.summary_lbl = QLabel("")
        foot.addWidget(self.summary_lbl, 1)
        csv_btn = QPushButton("Export CSV")
        csv_btn.clicked.connect(lambda: self._on_export("csv"))
        pdf_btn = QPushButton("Export Vector PDF")
        pdf_btn.clicked.connect(lambda: self._on_export("pdf"))
        xlsx_btn = QPushButton("Export Excel (XLSX)")
        xlsx_btn.clicked.connect(lambda: self._on_export("xlsx"))
        foot.addWidget(csv_btn)
        foot.addWidget(pdf_btn)
        foot.addWidget(xlsx_btn)
        rv.addLayout(foot)

        splitter.addWidget(right)
        splitter.setSizes([280, 720])
        layout.addWidget(splitter, 1)

    def refresh(self) -> None:
        self._on_run()

    def _on_run(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is None:
            return
        code = str(cur.data(Qt.ItemDataRole.UserRole))
        try:
            res = self.report_service.run_report(
                self.actor_ctx,
                code,
                date_from=self.from_edit.text().strip() or None,
                date_to=self.to_edit.text().strip() or None,
            )
            self._last_result = res
            self._render_result(res)
        except Exception as exc:  # noqa: BLE001
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            self.summary_lbl.setText("")
            self.report_hdr.setText(f"{code}: Access / Execution Notice")
            show_error_dialog(self, exc)

    def _fmt(self, col: str, val: Any, money_cols: set[str]) -> str:
        if val is None:
            return "[MASKED]"
        if col in money_cols:
            sym = str(self.settings_service.get("reg.currency_symbol"))
            dec = int(self.settings_service.get("reg.currency_decimals"))
            return format_money_pkr(int(val), symbol=sym, decimals=dec)
        return str(val)

    def _render_result(self, res: ReportResult) -> None:
        mask_note = " [COST/PROFIT MASKED]" if res.profit_masked else ""
        self.report_hdr.setText(f"{res.code}: {res.title}{mask_note} ({len(res.rows)} rows)")
        self.table.setColumnCount(len(res.columns))
        self.table.setHorizontalHeaderLabels(res.columns)
        self.table.setRowCount(0)
        for row in res.rows:
            r = self.table.rowCount()
            self.table.insertRow(r)
            for c_idx, col in enumerate(res.columns):
                self.table.setItem(r, c_idx, QTableWidgetItem(self._fmt(col, row.get(col), res.money_columns)))
        sum_parts = [f"{k}: {self._fmt(k, v, res.money_columns)}" for k, v in res.summary.items()]
        self.summary_lbl.setText(" | ".join(sum_parts))

    def _on_export(self, fmt: str) -> None:
        if self._last_result is None:
            self._on_run()
        if self._last_result is None:
            return
        ext_filter = {
            "csv": "CSV Files (*.csv)",
            "pdf": "PDF Files (*.pdf)",
            "xlsx": "Excel Files (*.xlsx)",
        }[fmt]
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            f"Save {self._last_result.code} Report",
            f"{self._last_result.code}.{fmt}",
            ext_filter,
        )
        if not path_str:
            return
        try:
            from pathlib import Path

            out = Path(path_str)
            if fmt == "csv":
                saved = self.report_service.export_report_csv(self.actor_ctx, self._last_result, output_path=out)
            elif fmt == "pdf":
                saved = self.report_service.export_report_pdf(self.actor_ctx, self._last_result, output_path=out)
            else:
                saved = self.report_service.export_report_xlsx(self.actor_ctx, self._last_result, output_path=out)
            QMessageBox.information(self, "Report Exported", f"Exported successfully to:\n{saved}")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)
