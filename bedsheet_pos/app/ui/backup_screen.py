"""Backup & Restore Screen (SCR-29) for Online WAL Snapshots, USB Mirroring, Verification & Safe Restore."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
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
from app.services.backup_service import BackupService
from app.ui.error_dialog import show_error_dialog


class BackupScreen(QWidget):
    """SCR-29: Local & USB WAL backup creation, integrity verification, and staged database restore."""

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
        top = QHBoxLayout()
        title = QLabel("Backup & Restore Console (SCR-29)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top.addWidget(title)
        top.addStretch(1)

        self.usb_chk = QCheckBox("Mirror to USB Drive (if configured)")
        top.addWidget(self.usb_chk)

        create_btn = QPushButton("Create Verified Backup Now")
        create_btn.setVisible(self.actor_ctx.has_permission("admin.backup"))
        create_btn.clicked.connect(self._on_create)
        top.addWidget(create_btn)

        verify_btn = QPushButton("Verify File...")
        verify_btn.clicked.connect(self._on_verify_file)
        top.addWidget(verify_btn)

        restore_btn = QPushButton("Restore From Backup...")
        restore_btn.setVisible(self.actor_ctx.has_permission("admin.restore"))
        restore_btn.clicked.connect(self._on_restore)
        top.addWidget(restore_btn)

        layout.addLayout(top)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Created At", "File Path", "Size (KB)", "Schema", "Status", "USB", "SHA-256"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.table, 1)

    def refresh(self) -> None:
        try:
            rows = self.backup_service.list_backups(self.actor_ctx)
            self.table.setRowCount(0)
            for b in rows:
                r = self.table.rowCount()
                self.table.insertRow(r)
                p_item = QTableWidgetItem(str(b["created_at"])[:19])
                p_item.setData(Qt.ItemDataRole.UserRole, b["file_path"])
                self.table.setItem(r, 0, p_item)
                self.table.setItem(r, 1, QTableWidgetItem(b["file_path"]))
                self.table.setItem(r, 2, QTableWidgetItem(f"{int(b['size_bytes']) / 1024:.1f}"))
                self.table.setItem(r, 3, QTableWidgetItem(f"v{b['schema_version']}"))
                st = b["integrity_status"] + ("" if b["exists_on_disk"] else " (Pruned/Missing)")
                self.table.setItem(r, 4, QTableWidgetItem(st))
                self.table.setItem(r, 5, QTableWidgetItem("YES" if int(b["usb_mirror"]) else "NO"))
                self.table.setItem(r, 6, QTableWidgetItem(str(b["sha256"])[:16] + "..."))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_create(self) -> None:
        try:
            res = self.backup_service.create_backup(
                self.actor_ctx,
                label="MANUAL",
                mirror_to_usb=True if self.usb_chk.isChecked() else None,
            )
            QMessageBox.information(
                self,
                "Backup Verified",
                f"Created verified backup:\n{res['file_path']}\nSize: {res['size_bytes']} bytes\nSHA-256: {res['sha256'][:16]}...",
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_verify_file(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Select Backup File", str(self.backup_service.paths.backups_dir), "SQLite Backups (*.db)"
        )
        if not path_str:
            return
        try:
            info = self.backup_service.verify_backup_file(self.actor_ctx, Path(path_str))
            QMessageBox.information(
                self,
                "Backup Healthy",
                f"PRAGMA integrity_check: OK\nShop: {info['shop_name']}\nSchema: v{info['schema_version']}\nSHA-256: {info['sha256']}",
            )
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)

    def _on_restore(self) -> None:
        row = self.table.currentRow()
        initial = str(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)) if row >= 0 else str(self.backup_service.paths.backups_dir)
        path_str, _ = QFileDialog.getOpenFileName(self, "Restore From Backup", initial, "SQLite Backups (*.db)")
        if not path_str:
            return
        confirm = QMessageBox.question(
            self,
            "Confirm Database Restore",
            f"Restore database from:\n{path_str}\n\nA pre-restore safety snapshot will be created automatically first.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            res = self.backup_service.restore_backup(self.actor_ctx, backup_path=Path(path_str))
            QMessageBox.information(
                self,
                "Restore Complete",
                f"Restored successfully from:\n{res['restored_from']}\nSafety backup saved at:\n{res['safety_backup']}",
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)
