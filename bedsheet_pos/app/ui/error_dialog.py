"""Uniform typed error dialog helper with full redacted traceback logging (Section 16.1)."""
from __future__ import annotations

import uuid

from PySide6.QtWidgets import QMessageBox, QWidget

from app.config.errors import BedsheetPOSError
from app.config.logger import get_logger

_logger = get_logger(__name__)


def show_error_dialog(parent: QWidget | None, exc: Exception, *, title: str = "Operation Error") -> str:
    """Log exception safely with correlation ID and display user-safe error message."""
    if isinstance(exc, BedsheetPOSError):
        corr_id = exc.correlation_id
        _logger.warning(
            "Handled error [%s] (%s): %s",
            exc.error_code,
            corr_id,
            exc.user_message,
            extra={"correlation_id": corr_id},
        )
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(f"{title} ({exc.error_code})")
        box.setText(exc.user_message)
        box.setInformativeText(
            f"{exc.recovery_hint}\n\nReference ID: {corr_id}"
        )
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()
        return corr_id

    corr_id = f"ERR-{uuid.uuid4().hex[:8].upper()}"
    _logger.exception(
        "Unexpected error [ref=%s] (%s)",
        corr_id,
        type(exc).__name__,
        exc_info=(type(exc), exc, exc.__traceback__),
        extra={"correlation_id": corr_id},
    )
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle(title)
    box.setText("An unexpected error occurred while processing your request.")
    box.setInformativeText(
        "The full technical details have been saved to the application log.\n"
        "Please retry or export a diagnostic support bundle.\n\n"
        f"Reference ID: {corr_id}"
    )
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.exec()
    return corr_id
