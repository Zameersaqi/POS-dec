"""Staff Login and Idle-Lock Dialog (Section 11.1 / SEC-02)."""
from __future__ import annotations

from PySide6.QtCore import Qt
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


class LoginDialog(QDialog):
    """Modal login / unlock screen hiding sensitive background totals while locked."""

    def __init__(
        self,
        auth_service: AuthService,
        *,
        max_failed_logins: int = 5,
        lock_mode: bool = False,
        locked_username: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.auth_service = auth_service
        self.max_failed_logins = max_failed_logins
        self.lock_mode = lock_mode
        self.security_context: SecurityContext | None = None

        self.setWindowTitle("Bedsheet POS — Unlock Session" if lock_mode else "Bedsheet POS — Staff Sign In")
        self.setModal(True)
        self.setMinimumWidth(400)

        layout = QVBoxLayout(self)
        heading = QLabel("Session Locked" if lock_mode else "Sign In to Bedsheet POS")
        heading.setStyleSheet("font-size: 18px; font-weight: 600;")
        layout.addWidget(heading)

        if lock_mode:
            sub = QLabel("Enter staff password to unlock counter session.")
            layout.addWidget(sub)

        form = QFormLayout()
        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("Username")
        if locked_username:
            self.username_edit.setText(locked_username)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Password")
        form.addRow("Username:", self.username_edit)
        form.addRow("Password:", self.password_edit)
        layout.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.cancel_btn = QPushButton("Exit" if not lock_mode else "Switch User")
        self.login_btn = QPushButton("Unlock" if lock_mode else "Sign In")
        self.login_btn.setDefault(True)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.login_btn)
        layout.addLayout(btn_row)

        self.login_btn.clicked.connect(self._on_login)
        self.cancel_btn.clicked.connect(self.reject)
        self.password_edit.returnPressed.connect(self._on_login)
        if locked_username:
            self.password_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.username_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_login(self) -> None:
        try:
            self.security_context = self.auth_service.authenticate(
                self.username_edit.text(),
                self.password_edit.text(),
                max_failed_logins=self.max_failed_logins,
            )
            self.accept()
        except BedsheetPOSError as exc:
            self.password_edit.clear()
            self.password_edit.setFocus()
            show_error_dialog(self, exc, title="Authentication Failed")
