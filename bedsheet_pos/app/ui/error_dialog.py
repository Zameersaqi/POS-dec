"""Uniform typed error dialog helper (Section 16.1)."""
from __future__ import annotations

from PySide6.QtWidgets import QMessageBox, QWidget

from app.config.errors import BedsheetPOSError


def show_error_dialog(parent: QWidget | None, exc: Exception, *, title: str = "Operation Error") -> None:
    """Display user-safe error message with error code, recovery hint, and correlation ID."""
    if isinstance(exc, BedsheetPOSError):
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(f"{title} ({exc.error_code})")
        box.setText(exc.user_message)
        box.setInformativeText(
            f"{exc.recovery_hint}\n\nReference ID: {exc.correlation_id}"
        )
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()
    else:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText("An unexpected error occurred while processing your request.")
        box.setInformativeText("Please retry or export a diagnostic support bundle.")
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()
