"""Two-Phase Dry-Run & Atomic Catalogue Import / Export Wizard (SCR-05)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.auth_service import SecurityContext
from app.services.import_export_service import ImportDryRunReport, ImportExportService
from app.ui.error_dialog import show_error_dialog


class ImportWizardScreen(QWidget):
    """SCR-05: Blank shop template download, dry-run validation preview, atomic commit, and export."""

    def __init__(
        self,
        *,
        import_service: ImportExportService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.import_service = import_service
        self.actor_ctx = actor_ctx
        self._selected_file: str = ""
        self._last_report: ImportDryRunReport | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        title = QLabel("Catalogue Import / Export Wizard (SCR-05)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        top_btns = QHBoxLayout()
        tpl_btn = QPushButton("Download Blank Template (.xlsx/.csv)")
        tpl_btn.clicked.connect(self._on_download_template)
        top_btns.addWidget(tpl_btn)

        browse_btn = QPushButton("Upload File & Run Dry-Run Preview")
        browse_btn.clicked.connect(self._on_browse_and_dry_run)
        top_btns.addWidget(browse_btn)

        export_btn = QPushButton("Export Current Catalogue")
        export_btn.clicked.connect(self._on_export_catalogue)
        top_btns.addWidget(export_btn)
        top_btns.addStretch(1)
        layout.addLayout(top_btns)

        self.summary_lbl = QLabel("Select an Excel (.xlsx) or UTF-8 CSV file to validate before saving.")
        layout.addWidget(self.summary_lbl)

        self.preview_table = QTableWidget(0, 6)
        self.preview_table.setHorizontalHeaderLabels([
            "Row",
            "Status",
            "SKU / Code",
            "Product Name",
            "Category",
            "Validation Detail",
        ])
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.preview_table)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.commit_btn = QPushButton("Commit Valid Import Atomically")
        self.commit_btn.setEnabled(False)
        self.commit_btn.clicked.connect(self._on_commit)
        bottom.addWidget(self.commit_btn)
        layout.addLayout(bottom)

    def _on_download_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Blank Catalogue Template",
            "bedsheet_catalogue_template.xlsx",
            "Excel Workbook (*.xlsx);;CSV UTF-8 (*.csv)",
        )
        if not path:
            return
        try:
            out = self.import_service.generate_blank_template(Path(path))
            QMessageBox.information(self, "Template Saved", f"Blank template written to:\n{out}")
        except Exception as exc:
            show_error_dialog(self, exc, title="Template Error")

    def _on_browse_and_dry_run(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Catalogue File",
            "",
            "Catalogue Files (*.xlsx *.csv)",
        )
        if not path:
            return
        try:
            report = self.import_service.dry_run_import(self.actor_ctx, path)
            self._selected_file = path
            self._last_report = report
            self.summary_lbl.setText(
                f"File: {Path(path).name}  |  Total: {report.total_rows}  |  "
                f"Create: {report.valid_create_count}  |  Update: {report.valid_update_count}  |  "
                f"Skip: {report.skip_count}  |  Errors: {report.error_count}"
            )
            self.preview_table.setRowCount(len(report.rows))
            for idx, r in enumerate(report.rows):
                self.preview_table.setItem(idx, 0, QTableWidgetItem(str(r.row_number)))
                self.preview_table.setItem(idx, 1, QTableWidgetItem(r.status))
                self.preview_table.setItem(idx, 2, QTableWidgetItem(r.sku))
                self.preview_table.setItem(idx, 3, QTableWidgetItem(r.product_name))
                self.preview_table.setItem(idx, 4, QTableWidgetItem(r.category))
                self.preview_table.setItem(idx, 5, QTableWidgetItem(r.message))
            self.commit_btn.setEnabled(
                not report.has_errors and (report.valid_create_count + report.valid_update_count) > 0
            )
        except Exception as exc:
            self.commit_btn.setEnabled(False)
            show_error_dialog(self, exc, title="Dry-Run Error")

    def _on_commit(self) -> None:
        if not self._selected_file:
            return
        try:
            res = self.import_service.commit_import(self.actor_ctx, self._selected_file)
            self.commit_btn.setEnabled(False)
            QMessageBox.information(
                self,
                "Import Complete",
                f"Products created: {res.created_products}\n"
                f"Variants created: {res.created_variants}\n"
                f"Variants updated: {res.updated_variants}\n"
                f"Skipped rows: {res.skipped_rows}",
            )
        except Exception as exc:
            show_error_dialog(self, exc, title="Commit Import Failed")

    def _on_export_catalogue(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Catalogue",
            "bedsheet_catalogue_export.csv",
            "CSV UTF-8-SIG (*.csv);;Excel Workbook (*.xlsx)",
        )
        if not path:
            return
        try:
            out = self.import_service.export_catalogue(self.actor_ctx, path)
            QMessageBox.information(self, "Export Complete", f"Catalogue exported to:\n{out}")
        except Exception as exc:
            show_error_dialog(self, exc, title="Export Failed")
