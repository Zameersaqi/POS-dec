"""First-Run Shop & Owner Setup Wizard (Part 4.A & Section 15.2)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError, ValidationError
from app.services.auth_service import SecurityContext
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class SetupWizardDialog(QDialog):
    """Configures shop identity, local logo copy, counter label, and initial Owner/Admin account."""

    def __init__(
        self,
        settings_service: SettingsService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self.owner_ctx: SecurityContext | None = None

        self.setWindowTitle("Bedsheet POS — Initial Store Setup")
        self.setModal(True)
        self.setMinimumWidth(580)

        root = QVBoxLayout(self)
        header = QLabel("Welcome to Bedsheet POS — Configure Your Shop")
        header.setStyleSheet("font-size: 17px; font-weight: 600;")
        root.addWidget(header)

        sub_lbl = QLabel(
            "Enter your shop profile and create the first Owner / Administrator account (stored 100% offline)."
        )
        sub_lbl.setStyleSheet("color: #57606a; font-size: 12px;")
        sub_lbl.setWordWrap(True)
        root.addWidget(sub_lbl)

        shop_group = QGroupBox("Shop Identity (English & Urdu)")
        shop_form = QFormLayout(shop_group)
        self.shop_name_edit = QLineEdit("Arooj Cloth And Bedsheet Parda")
        self.shop_name_edit.setPlaceholderText("e.g., Arooj Cloth And Bedsheet Parda")
        self.urdu_name_edit = QLineEdit("عروج کلوتھ اینڈ بیڈ شیٹ پردہ")
        self.urdu_name_edit.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.urdu_name_edit.setPlaceholderText("دکان کا اردو نام")
        self.tagline_edit = QLineEdit("Quality Bedding, Curtains & Unstitched Suits")
        self.tagline_edit.setPlaceholderText("e.g., Quality Bedding, Curtains & Unstitched Suits")
        self.address_edit = QLineEdit("Main Bazaar")
        self.city_edit = QLineEdit("Lahore")
        self.phone_edit = QLineEdit("0300-1234567")
        self.ntn_edit = QLineEdit("")
        self.counter_edit = QLineEdit("Counter-1")

        logo_row = QHBoxLayout()
        self.logo_path_edit = QLineEdit()
        self.logo_path_edit.setReadOnly(True)
        self.logo_path_edit.setPlaceholderText("Optional local PNG/JPG receipt logo")
        self.browse_logo_btn = QPushButton("Choose Logo...")
        self.clear_logo_btn = QPushButton("Clear")
        self.clear_logo_btn.clicked.connect(self.logo_path_edit.clear)
        logo_row.addWidget(self.logo_path_edit, 1)
        logo_row.addWidget(self.browse_logo_btn)
        logo_row.addWidget(self.clear_logo_btn)

        shop_form.addRow("Shop Name (EN)*:", self.shop_name_edit)
        shop_form.addRow("Shop Name (Urdu):", self.urdu_name_edit)
        shop_form.addRow("Tagline:", self.tagline_edit)
        shop_form.addRow("Address:", self.address_edit)
        shop_form.addRow("City:", self.city_edit)
        shop_form.addRow("Phone:", self.phone_edit)
        shop_form.addRow("NTN:", self.ntn_edit)
        shop_form.addRow("Counter Label:", self.counter_edit)
        shop_form.addRow("Shop Logo (PNG/JPG):", logo_row)
        root.addWidget(shop_group)

        owner_group = QGroupBox("Owner / Administrator Account")
        owner_form = QFormLayout(owner_group)
        self.owner_user_edit = QLineEdit("admin")
        self.owner_name_edit = QLineEdit("Administrator")
        self.owner_name_edit.setPlaceholderText("e.g., M Aftab")
        self.owner_pass_edit = QLineEdit("admin123")
        self.owner_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.owner_pass_edit.setPlaceholderText("Minimum 6 characters")
        self.owner_pin_edit = QLineEdit("1234")
        self.owner_pin_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.owner_pin_edit.setPlaceholderText("4–8 numeric digits (used for manager overrides)")

        self.show_secrets_chk = QCheckBox("Show Password & PIN")
        self.show_secrets_chk.toggled.connect(self._toggle_echo)

        owner_form.addRow("Username*:", self.owner_user_edit)
        owner_form.addRow("Full Name*:", self.owner_name_edit)
        owner_form.addRow("Password (min 6 chars)*:", self.owner_pass_edit)
        owner_form.addRow("Manager Override PIN*:", self.owner_pin_edit)
        owner_form.addRow("", self.show_secrets_chk)
        root.addWidget(owner_group)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.finish_btn = QPushButton("Complete Setup")
        self.finish_btn.setDefault(True)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.finish_btn)
        root.addLayout(btn_row)

        self.browse_logo_btn.clicked.connect(self._pick_logo)
        self.cancel_btn.clicked.connect(self.reject)
        self.finish_btn.clicked.connect(self._on_finish)
        self.owner_pin_edit.returnPressed.connect(self._on_finish)

    def _toggle_echo(self, checked: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        self.owner_pass_edit.setEchoMode(mode)
        self.owner_pin_edit.setEchoMode(mode)

    def _pick_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Shop Logo", "", "Images (*.png *.jpg *.jpeg *.bmp)"
        )
        if path:
            self.logo_path_edit.setText(path)

    def _on_finish(self) -> None:
        try:
            logo_src = self.logo_path_edit.text().strip()
            if logo_src and not Path(logo_src).is_file():
                raise ValidationError("Selected shop logo file does not exist or cannot be read.")

            pin_val = self.owner_pin_edit.text().strip()
            if not pin_val or not pin_val.isdigit() or not (4 <= len(pin_val) <= 8):
                raise ValidationError("Manager Override PIN must be 4 to 8 numeric digits.")

            self.owner_ctx = self.settings_service.complete_first_run_setup(
                shop_name=self.shop_name_edit.text(),
                urdu_name=self.urdu_name_edit.text(),
                tagline=self.tagline_edit.text(),
                address=self.address_edit.text(),
                city=self.city_edit.text(),
                phone=self.phone_edit.text(),
                ntn_number=self.ntn_edit.text(),
                logo_source_path=logo_src,
                counter_name=self.counter_edit.text(),
                owner_username=self.owner_user_edit.text(),
                owner_full_name=self.owner_name_edit.text(),
                owner_password=self.owner_pass_edit.text(),
                owner_pin=pin_val,
            )
            self.accept()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Setup Validation Error")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Setup Error")
