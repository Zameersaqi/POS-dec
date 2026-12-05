"""Typed BedsheetPOSError hierarchy (Section 16.1)."""
from __future__ import annotations

import uuid
from typing import Any


class BedsheetPOSError(Exception):
    """Base application error carrying stable code, user-safe message, and correlation ID."""

    default_code = "SYS-001"
    default_recovery = "Retry the operation or check diagnostic logs using the correlation ID."

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        recovery_hint: str | None = None,
        correlation_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code or self.default_code
        self.user_message = message
        self.recovery_hint = recovery_hint or self.default_recovery
        self.correlation_id = correlation_id or str(uuid.uuid4())
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_type": self.__class__.__name__,
            "error_code": self.error_code,
            "message": self.user_message,
            "recovery_hint": self.recovery_hint,
            "correlation_id": self.correlation_id,
        }


class ValidationError(BedsheetPOSError):
    default_code = "VAL-001"
    default_recovery = "Review the highlighted field and correct the input."


class PermissionDeniedError(BedsheetPOSError):
    default_code = "SEC-001"
    default_recovery = "Request Manager PIN authorization or contact the Store Administrator."


class StockUnavailableError(BedsheetPOSError):
    default_code = "INV-001"
    default_recovery = "Adjust quantity, select another fabric roll, or enable negative stock with approval."


class DuplicateCodeError(BedsheetPOSError):
    default_code = "PRD-001"
    default_recovery = "Use a unique barcode alias; product codes are system-assigned."


class SequenceRaceError(BedsheetPOSError):
    default_code = "PRD-002"
    default_recovery = "Retry saving the variant."


class SequenceExhaustedError(BedsheetPOSError):
    default_code = "PRD-003"
    default_recovery = "Contact Store Owner/Administrator to review product sequence configuration."


class ProductNotFoundError(BedsheetPOSError):
    default_code = "PRD-004"
    default_recovery = "Verify the scanned barcode or search the product catalogue manually."


class ImportRowError(BedsheetPOSError):
    default_code = "IMP-001"
    default_recovery = "Fix the highlighted rows in the Excel/CSV file and re-validate."


class PaymentError(BedsheetPOSError):
    default_code = "PAY-001"
    default_recovery = "Ensure split tender totals and required references are valid."


class PrintTransportError(BedsheetPOSError):
    default_code = "PRT-001"
    default_recovery = "The sale is saved safely. Retry printing, re-route to another profile, or export PDF."


class SpoolerError(PrintTransportError):
    default_code = "PRT-002"


class FontMissingError(PrintTransportError):
    default_code = "PRT-003"
    default_recovery = "Falling back to bundled Noto font."


class DatabaseError(BedsheetPOSError):
    default_code = "DB-000"
    default_recovery = "Verify database file integrity and disk space, then retry."


class DatabaseLockedError(DatabaseError):
    default_code = "DB-001"
    default_recovery = "Database is busy; wait a moment and retry."


class BackupError(BedsheetPOSError):
    default_code = "BAK-001"
    default_recovery = "Verify disk space and destination folder permissions, then create a new backup."


class RestoreError(BedsheetPOSError):
    default_code = "BAK-002"
    default_recovery = "Restore aborted safely; live database remains untouched."


class MigrationError(BedsheetPOSError):
    default_code = "MIG-001"
    default_recovery = "Upgrade halted safely with zero data alteration; restore pre-migration backup or export support bundle."


class SettingsConcurrencyError(BedsheetPOSError):
    default_code = "SET-001"
    default_recovery = "Reload the latest settings before saving your changes."
