"""Staff Login and Idle-Lock Dialog (Section 11.1 / SEC-02)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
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
        from PySide6.QtGui import QIcon
        from app.config.paths import get_bundle_base_dir
        ico_path = get_bundle_base_dir() / "assets" / "logo.ico"
        if ico_path.exists():
            self.setWindowIcon(QIcon(str(ico_path)))
        self.setModal(True)
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        heading = QLabel("Session Locked" if lock_mode else "Sign In to Bedsheet POS")
        heading.setStyleSheet("font-size: 18px; font-weight: 600;")
        layout.addWidget(heading)

        if lock_mode:
            sub = QLabel("Enter staff password to unlock counter session.")
            sub.setStyleSheet("color: #57606a;")
            layout.addWidget(sub)

        form = QFormLayout()
        self.username_edit = QLineEdit(locked_username if locked_username else "admin")
        self.username_edit.setPlaceholderText("Username")
        if locked_username and lock_mode:
            self.username_edit.setReadOnly(True)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Password")

        self.show_pw_chk = QCheckBox("Show Password")
        self.show_pw_chk.toggled.connect(
            lambda checked: self.password_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )

        form.addRow("Username:", self.username_edit)
        form.addRow("Password:", self.password_edit)
        form.addRow("", self.show_pw_chk)
        layout.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.cancel_btn = QPushButton("Exit" if not lock_mode else "Cancel")
        self.login_btn = QPushButton("Unlock" if lock_mode else "Sign In")
        self.login_btn.setDefault(True)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.login_btn)
        layout.addLayout(btn_row)

        self.login_btn.clicked.connect(self._on_login)
        self.cancel_btn.clicked.connect(self.reject)
        self.username_edit.returnPressed.connect(self._on_username_enter)
        self.password_edit.returnPressed.connect(self._on_login)
        if locked_username or self.username_edit.text():
            self.password_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.username_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_username_enter(self) -> None:
        if self.password_edit.text():
            self._on_login()
        else:
            self.password_edit.setFocus()

    def _on_login(self) -> None:
        try:
            self.security_context = self.auth_service.authenticate(
                self.username_edit.text(),
                self.password_edit.text(),
                max_failed_logins=self.max_failed_logins,
            )
            self.accept()
        except BedsheetPOSError as exc:
            self.security_context = None
            self.password_edit.clear()
            self.password_edit.setFocus()
            show_error_dialog(self, exc, title="Authentication Failed")
        except Exception as exc:  # noqa: BLE001
            self.security_context = None
            self.password_edit.clear()
            self.password_edit.setFocus()
            show_error_dialog(self, exc, title="Sign In Error")
