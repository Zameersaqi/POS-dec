"""Database Maintenance & Ledger Reconciliation Screen (SCR-30)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.services.auth_service import SecurityContext
from app.services.backup_service import BackupService
from app.ui.error_dialog import show_error_dialog


class MaintenanceScreen(QWidget):
    """SCR-30: SQLite integrity check, ledger-to-balance reconciliation, and VACUUM/optimize."""

    def __init__(
        self,
        *,
        backup_service: BackupService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.backup_service = backup_service
        self.actor_ctx = actor_ctx
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("Database Maintenance & Reconciliation (SCR-30)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        box = QGroupBox("Database Health Metrics")
        form = QFormLayout(box)
        self.integrity_lbl = QLabel("-")
        self.fk_lbl = QLabel("-")
        self.schema_lbl = QLabel("-")
        self.size_lbl = QLabel("-")
        self.counts_lbl = QLabel("-")
        self.reconcile_lbl = QLabel("-")
        form.addRow("PRAGMA integrity_check:", self.integrity_lbl)
        form.addRow("Foreign Key Violations:", self.fk_lbl)
        form.addRow("Schema Version:", self.schema_lbl)
        form.addRow("DB / WAL File Size:", self.size_lbl)
        form.addRow("Record Counts:", self.counts_lbl)
        form.addRow("Ledger Reconciliation:", self.reconcile_lbl)
        layout.addWidget(box)

        btns = QHBoxLayout()
        check_btn = QPushButton("Run Integrity & Reconciliation Check")
        check_btn.clicked.connect(self.refresh)
        rebuild_btn = QPushButton("Rebuild Mismatched Balances From Ledger")
        rebuild_btn.clicked.connect(self._on_rebuild)
        vac_btn = QPushButton("Backup, Checkpoint WAL & VACUUM")
        vac_btn.clicked.connect(self._on_vacuum)
        btns.addWidget(check_btn)
        btns.addWidget(rebuild_btn)
        btns.addWidget(vac_btn)
        btns.addStretch(1)
        layout.addLayout(btns)
        layout.addStretch(1)

    def refresh(self) -> None:
        try:
            ic = self.backup_service.run_integrity_check(self.actor_ctx)
            rec = self.backup_service.reconcile_stock_and_rolls(self.actor_ctx, rebuild=False)
            self.integrity_lbl.setText(ic["integrity_status"])
            self.fk_lbl.setText(str(ic["foreign_key_violations"]))
            self.schema_lbl.setText(f"v{ic['schema_version']}")
            self.size_lbl.setText(
                f"DB: {ic['db_size_bytes'] / 1024:.1f} KB | WAL: {ic['wal_size_bytes'] / 1024:.1f} KB"
            )
            self.counts_lbl.setText(
                f"Variants: {ic['variant_count']} | Sales: {ic['sale_count']} | Stock Movements: {ic['stock_movement_count']}"
            )
            self.reconcile_lbl.setText(
                f"Stock Mismatches: {rec['stock_mismatches']} | Roll Mismatches: {rec['roll_mismatches']}"
            )
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_rebuild(self) -> None:
        try:
            res = self.backup_service.reconcile_stock_and_rolls(self.actor_ctx, rebuild=True)
            QMessageBox.information(
                self, "Reconciliation Complete", f"Rebuilt {res['rebuilt_count']} balance/roll records from ledger."
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_vacuum(self) -> None:
        try:
            res = self.backup_service.vacuum_and_optimize(self.actor_ctx)
            QMessageBox.information(
                self,
                "VACUUM Complete",
                f"Before: {res['before_bytes'] / 1024:.1f} KB\nAfter: {res['after_bytes'] / 1024:.1f} KB",
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)
