"""Modal Manager PIN Escalation Dialog (Section 11.1 / AT-09)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.services.auth_service import AuthService, SecurityContext
from app.ui.error_dialog import show_error_dialog


class ManagerPinDialog(QDialog):
    """Requests supervisor username and PIN to authorize restricted actions."""

    def __init__(
        self,
        auth_service: AuthService,
        *,
        action_label: str,
        required_permission: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.auth_service = auth_service
        self.required_permission = required_permission
        self.approver_ctx: SecurityContext | None = None

        self.setWindowTitle("Manager Authorization Required")
        self.setModal(True)
        self.setMinimumWidth(400)

        layout = QVBoxLayout(self)
        title = QLabel(f"Supervisor PIN required for: {action_label}")
        title.setWordWrap(True)
        title.setStyleSheet("font-weight: 600;")
        layout.addWidget(title)

        form = QFormLayout()
        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("Manager / Owner username")
        self.pin_edit = QLineEdit()
        self.pin_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin_edit.setPlaceholderText("4–8 digit PIN")
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("Audit reason (optional)")
        form.addRow("Supervisor Username:", self.username_edit)
        form.addRow("Override PIN:", self.pin_edit)
        form.addRow("Reason:", self.reason_edit)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.approve_btn = QPushButton("Authorize")
        self.approve_btn.setDefault(True)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.approve_btn)
        layout.addLayout(buttons)

        self.cancel_btn.clicked.connect(self.reject)
        self.approve_btn.clicked.connect(self._on_authorize)
        self.username_edit.returnPressed.connect(self.pin_edit.setFocus)
        self.pin_edit.returnPressed.connect(self._on_authorize)

    @property
    def reason(self) -> str:
        return self.reason_edit.text().strip()

    def _on_authorize(self) -> None:
        try:
            self.approver_ctx = self.auth_service.verify_manager_pin(
                self.username_edit.text(),
                self.pin_edit.text(),
                required_permission=self.required_permission,
            )
            self.accept()
        except BedsheetPOSError as exc:
            self.approver_ctx = None
            self.pin_edit.clear()
            self.pin_edit.setFocus()
            show_error_dialog(self, exc, title="Authorization Denied")
        except Exception as exc:  # noqa: BLE001
            self.approver_ctx = None
            self.pin_edit.clear()
            self.pin_edit.setFocus()
            show_error_dialog(self, exc, title="Authorization Error")
