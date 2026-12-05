"""Diagnostics, Audit Trail & Support Bundle Screen (SCR-31)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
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
from app.services.diagnostics_service import DiagnosticsService
from app.ui.error_dialog import show_error_dialog


class DiagnosticsScreen(QWidget):
    """SCR-31: Workstation telemetry, sanitized audit trail browser, and ZIP support bundle exporter."""

    def __init__(
        self,
        *,
        diagnostics_service: DiagnosticsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.diagnostics_service = diagnostics_service
        self.actor_ctx = actor_ctx
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        title = QLabel("Diagnostics, Audit Log & Support Bundle (SCR-31)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top.addWidget(title)
        top.addStretch(1)

        export_btn = QPushButton("Export Sanitized Support Bundle (.zip)")
        export_btn.clicked.connect(self._on_export_bundle)
        top.addWidget(export_btn)
        layout.addLayout(top)

        info_box = QGroupBox("Workstation & Runtime Telemetry")
        form = QFormLayout(info_box)
        self.ws_lbl = QLabel("-")
        self.ver_lbl = QLabel("-")
        self.paths_lbl = QLabel("-")
        self.health_lbl = QLabel("-")
        form.addRow("Workstation / Host:", self.ws_lbl)
        form.addRow("App / Schema / Python:", self.ver_lbl)
        form.addRow("AppData DB Path:", self.paths_lbl)
        form.addRow("Active Counters:", self.health_lbl)
        layout.addWidget(info_box)

        layout.addWidget(QLabel("Recent Append-Only Audit Trail"))
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["ID", "Timestamp", "Action", "Actor", "Approver", "Entity", "Details"]
        )
        layout.addWidget(self.table, 1)

    def refresh(self) -> None:
        try:
            s = self.diagnostics_service.get_system_summary(self.actor_ctx)
            self.ws_lbl.setText(f"{s['workstation_id']} ({s['hostname']})")
            self.ver_lbl.setText(f"v{s['app_version']} | Schema v{s['schema_version']} | Python {s['python_version']}")
            self.paths_lbl.setText(s["db_path"])
            self.health_lbl.setText(
                f"Users: {s['active_users']} | Open Shifts: {s['open_cash_shifts']} | Failed Print Jobs: {s['failed_print_jobs']} | Logs: {s['log_file_count']}"
            )

            rows = self.diagnostics_service.list_recent_audit(self.actor_ctx, limit=150)
            self.table.setRowCount(0)
            for a in rows:
                r = self.table.rowCount()
                self.table.insertRow(r)
                self.table.setItem(r, 0, QTableWidgetItem(str(a["id"])))
                self.table.setItem(r, 1, QTableWidgetItem(str(a["created_at"])[:19]))
                self.table.setItem(r, 2, QTableWidgetItem(a["action"]))
                self.table.setItem(r, 3, QTableWidgetItem(a["actor"]))
                self.table.setItem(r, 4, QTableWidgetItem(a["approver"]))
                self.table.setItem(r, 5, QTableWidgetItem(f"{a['entity']}#{a['entity_id']}"))
                self.table.setItem(r, 6, QTableWidgetItem(str(a["after_json"] or "")[:120]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_export_bundle(self) -> None:
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Support Bundle ZIP",
            "BedsheetPOS_SupportBundle.zip",
            "ZIP Archives (*.zip)",
        )
        if not path_str:
            return
        try:
            saved = self.diagnostics_service.export_support_bundle(self.actor_ctx, output_path=Path(path_str))
            QMessageBox.information(self, "Bundle Exported", f"Saved sanitized support bundle to:\n{saved}")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)
