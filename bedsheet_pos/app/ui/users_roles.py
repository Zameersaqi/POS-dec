"""SCR-26: Users, Roles & Permissions Matrix Screen (Section 6.2 & 11.2)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.services.auth_service import AuthService, SecurityContext
from app.ui.error_dialog import show_error_dialog


class _CreateUserDialog(QDialog):
    def __init__(self, roles: list[dict], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Create Staff User")
        self.setModal(True)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.username_edit = QLineEdit()
        self.full_name_edit = QLineEdit()
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin_edit = QLineEdit()
        self.pin_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin_edit.setPlaceholderText("Optional 4–8 digit Manager PIN")
        form.addRow("Username*:", self.username_edit)
        form.addRow("Full Name*:", self.full_name_edit)
        form.addRow("Password*:", self.password_edit)
        form.addRow("Override PIN:", self.pin_edit)
        layout.addLayout(form)

        role_box = QGroupBox("Assign Role(s)")
        role_lay = QVBoxLayout(role_box)
        self.role_checks: dict[str, QCheckBox] = {}
        for r in roles:
            cb = QCheckBox(f"{r['name']} ({r['code']})")
            self.role_checks[r["code"]] = cb
            role_lay.addWidget(cb)
        layout.addWidget(role_box)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Cancel")
        save_btn = QPushButton("Create User")
        save_btn.setDefault(True)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)
        cancel_btn.clicked.connect(self.reject)
        save_btn.clicked.connect(self.accept)

    def selected_roles(self) -> list[str]:
        return [code for code, cb in self.role_checks.items() if cb.isChecked()]


class UsersRolesWidget(QWidget):
    """SCR-26: Manage staff accounts, PINs, 6 built-in roles, custom roles, and permission matrix."""

    def __init__(
        self,
        auth_service: AuthService,
        ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.auth_service = auth_service
        self.ctx = ctx
        self._can_manage = ctx.has_permission("admin.manage_users")

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        # Tab 1: Staff Users
        users_tab = QWidget()
        users_lay = QVBoxLayout(users_tab)
        top_bar = QHBoxLayout()
        self.create_user_btn = QPushButton("Create User")
        self.reset_pw_btn = QPushButton("Reset Password")
        self.reset_pin_btn = QPushButton("Reset Override PIN")
        self.toggle_active_btn = QPushButton("Toggle Active")
        self.save_user_roles_btn = QPushButton("Save Selected User Roles")
        for b in (
            self.create_user_btn,
            self.reset_pw_btn,
            self.reset_pin_btn,
            self.toggle_active_btn,
            self.save_user_roles_btn,
        ):
            b.setEnabled(self._can_manage)
            top_bar.addWidget(b)
        top_bar.addStretch()
        users_lay.addLayout(top_bar)

        user_split = QSplitter(Qt.Orientation.Horizontal)
        self.users_table = QTableWidget(0, 5)
        self.users_table.setHorizontalHeaderLabels(["ID", "Username", "Full Name", "Active", "Roles"])
        self.users_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.users_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.users_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        user_split.addWidget(self.users_table)

        role_panel = QGroupBox("Assigned Roles")
        role_panel_lay = QVBoxLayout(role_panel)
        self.user_role_checks: dict[str, QCheckBox] = {}
        self._role_panel_layout = role_panel_lay
        user_split.addWidget(role_panel)
        users_lay.addWidget(user_split)
        tabs.addTab(users_tab, "Staff Users")

        # Tab 2: Roles & Permission Matrix
        roles_tab = QWidget()
        roles_lay = QVBoxLayout(roles_tab)
        r_bar = QHBoxLayout()
        self.create_role_btn = QPushButton("Create Custom Role")
        self.save_matrix_btn = QPushButton("Save Matrix (Ctrl+S)")
        self.create_role_btn.setEnabled(self._can_manage)
        self.save_matrix_btn.setEnabled(self._can_manage)
        r_bar.addWidget(self.create_role_btn)
        r_bar.addWidget(self.save_matrix_btn)
        r_bar.addStretch()
        roles_lay.addLayout(r_bar)

        role_split = QSplitter(Qt.Orientation.Horizontal)
        self.role_list = QListWidget()
        role_split.addWidget(self.role_list)

        self.perm_table = QTableWidget(0, 4)
        self.perm_table.setHorizontalHeaderLabels(["Grant", "Area", "Permission Code", "Description"])
        self.perm_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.perm_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        role_split.addWidget(self.perm_table)
        roles_lay.addWidget(role_split)
        tabs.addTab(roles_tab, "Roles & Permission Matrix")

        self.create_user_btn.clicked.connect(self._on_create_user)
        self.reset_pw_btn.clicked.connect(self._on_reset_password)
        self.reset_pin_btn.clicked.connect(self._on_reset_pin)
        self.toggle_active_btn.clicked.connect(self._on_toggle_active)
        self.save_user_roles_btn.clicked.connect(self._on_save_user_roles)
        self.users_table.itemSelectionChanged.connect(self._on_user_selected)
        self.role_list.currentRowChanged.connect(self._on_role_selected)
        self.create_role_btn.clicked.connect(self._on_create_role)
        self.save_matrix_btn.clicked.connect(self._on_save_matrix)

        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._on_save_matrix)
        self.refresh()

    def refresh(self) -> None:
        self._users = self.auth_service.list_users()
        self._roles = self.auth_service.list_roles()
        self._perms = self.auth_service.list_permissions()

        self.users_table.setRowCount(len(self._users))
        for idx, u in enumerate(self._users):
            self.users_table.setItem(idx, 0, QTableWidgetItem(str(u["id"])))
            self.users_table.setItem(idx, 1, QTableWidgetItem(u["username"]))
            self.users_table.setItem(idx, 2, QTableWidgetItem(u["full_name"]))
            self.users_table.setItem(idx, 3, QTableWidgetItem("Active" if u["is_active"] else "Inactive"))
            self.users_table.setItem(
                idx, 4, QTableWidgetItem(", ".join(r["code"] for r in u["roles"]))
            )

        # Rebuild user role checkboxes
        for cb in self.user_role_checks.values():
            self._role_panel_layout.removeWidget(cb)
            cb.deleteLater()
        self.user_role_checks.clear()
        for r in self._roles:
            cb = QCheckBox(f"{r['name']} ({r['code']})")
            cb.setEnabled(self._can_manage)
            self.user_role_checks[r["code"]] = cb
            self._role_panel_layout.addWidget(cb)

        self.role_list.clear()
        for r in self._roles:
            tag = "Built-in" if r["is_builtin"] else "Custom"
            item = QListWidgetItem(f"{r['name']} [{r['code']}] ({tag})")
            item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.role_list.addItem(item)
        if self._roles:
            self.role_list.setCurrentRow(0)

    def _selected_user_id(self) -> int | None:
        row = self.users_table.currentRow()
        if row < 0 or row >= len(self._users):
            return None
        return int(self._users[row]["id"])

    def _on_user_selected(self) -> None:
        uid = self._selected_user_id()
        if uid is None:
            return
        user = next((u for u in self._users if u["id"] == uid), None)
        if user is None:
            return
        assigned = {r["code"] for r in user["roles"]}
        for code, cb in self.user_role_checks.items():
            cb.setChecked(code in assigned)

    def _on_role_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._roles):
            return
        role = self._roles[row]
        granted = set(role["permissions"])
        self.perm_table.setRowCount(len(self._perms))
        for idx, p in enumerate(self._perms):
            chk_item = QTableWidgetItem()
            chk_item.setFlags(
                (Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                if self._can_manage
                else Qt.ItemFlag.ItemIsEnabled
            )
            chk_item.setCheckState(
                Qt.CheckState.Checked if p["code"] in granted else Qt.CheckState.Unchecked
            )
            self.perm_table.setItem(idx, 0, chk_item)
            self.perm_table.setItem(idx, 1, QTableWidgetItem(p["area"]))
            self.perm_table.setItem(idx, 2, QTableWidgetItem(p["code"]))
            self.perm_table.setItem(idx, 3, QTableWidgetItem(p["description"]))

    def _on_create_user(self) -> None:
        dlg = _CreateUserDialog(self._roles, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.auth_service.create_user(
                self.ctx,
                username=dlg.username_edit.text(),
                full_name=dlg.full_name_edit.text(),
                password=dlg.password_edit.text(),
                pin=dlg.pin_edit.text().strip() or None,
                role_codes=dlg.selected_roles(),
            )
            self.refresh()
            QMessageBox.information(self, "User Created", "User and RBAC roles created.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Create User Failed")

    def _on_reset_password(self) -> None:
        uid = self._selected_user_id()
        if uid is None:
            return
        pw, ok = QInputDialog.getText(
            self, "Reset Password", "New password (min 6 chars):", QLineEdit.EchoMode.Password
        )
        if not ok:
            return
        try:
            self.auth_service.reset_password(self.ctx, user_id=uid, new_password=pw)
            QMessageBox.information(self, "Updated", "Password reset successfully.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Password Reset Failed")

    def _on_reset_pin(self) -> None:
        uid = self._selected_user_id()
        if uid is None:
            return
        pin, ok = QInputDialog.getText(
            self, "Reset Override PIN", "New numeric PIN (leave blank to clear):", QLineEdit.EchoMode.Password
        )
        if not ok:
            return
        try:
            self.auth_service.reset_pin(self.ctx, user_id=uid, new_pin=pin.strip() or None)
            self.refresh()
            QMessageBox.information(self, "Updated", "Override PIN updated.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="PIN Reset Failed")

    def _on_toggle_active(self) -> None:
        uid = self._selected_user_id()
        if uid is None:
            return
        user = next((u for u in self._users if u["id"] == uid), None)
        if user is None:
            return
        try:
            self.auth_service.update_user(self.ctx, user_id=uid, is_active=not bool(user["is_active"]))
            self.refresh()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Update Failed")

    def _on_save_user_roles(self) -> None:
        uid = self._selected_user_id()
        if uid is None:
            return
        selected = [c for c, cb in self.user_role_checks.items() if cb.isChecked()]
        try:
            self.auth_service.update_user(self.ctx, user_id=uid, role_codes=selected)
            self.refresh()
            QMessageBox.information(self, "Saved", "User and RBAC permissions updated.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Role Update Failed")

    def _on_create_role(self) -> None:
        code, ok1 = QInputDialog.getText(self, "New Custom Role", "Role Code (e.g., FLOOR_SUPERVISOR):")
        if not ok1 or not code.strip():
            return
        name, ok2 = QInputDialog.getText(self, "New Custom Role", "Role Display Name:")
        if not ok2 or not name.strip():
            return
        try:
            self.auth_service.create_custom_role(self.ctx, code=code, name=name)
            self.refresh()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Create Role Failed")

    def _on_save_matrix(self) -> None:
        if not self._can_manage:
            return
        row = self.role_list.currentRow()
        if row < 0 or row >= len(self._roles):
            return
        role_id = int(self._roles[row]["id"])
        granted: list[str] = []
        for idx, p in enumerate(self._perms):
            item = self.perm_table.item(idx, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                granted.append(p["code"])
        try:
            self.auth_service.update_role_permissions(self.ctx, role_id=role_id, permission_codes=granted)
            self.refresh()
            QMessageBox.information(self, "Saved", "User and RBAC permissions updated.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Matrix Save Failed")
