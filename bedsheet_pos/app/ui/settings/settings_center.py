"""SCR-27: Centralized 36-Category, 9-Group Settings Center (Section 6.2 & Section 18)."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError, SettingsConcurrencyError
from app.config.settings_registry import SettingDefinition
from app.repositories.audit_repo import AuditRepository
from app.services.auth_service import SecurityContext
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.theme import primary_button_style, secondary_button_style


class SettingsCenterWidget(QWidget):
    """Unified searchable Settings Center across all 9 groups and 36 categories."""

    def __init__(
        self,
        settings_service: SettingsService,
        ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self.ctx = ctx
        self.registry = settings_service.registry
        self._pending: dict[str, Any] = {}
        self._loaded_versions: dict[str, int] = {}
        self._editors: dict[str, QWidget] = {}
        self._current_category_id: int | None = 1

        root = QVBoxLayout(self)

        # Top Search Bar (Ctrl+K)
        top_bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search settings by key, name, or category (Ctrl+K)...")
        self.history_btn = QPushButton("View Change History")
        self.history_btn.setStyleSheet(secondary_button_style())
        self.export_btn = QPushButton("Export JSON")
        self.export_btn.setStyleSheet(secondary_button_style())
        self.import_btn = QPushButton("Import JSON")
        self.import_btn.setStyleSheet(secondary_button_style())
        top_bar.addWidget(self.search_edit, 1)
        top_bar.addWidget(self.history_btn)
        top_bar.addWidget(self.export_btn)
        top_bar.addWidget(self.import_btn)
        root.addLayout(top_bar)

        # Body Splitter: Left 9-group/36-cat tree + Right typed schema panel
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumWidth(260)
        self.tree.setStyleSheet("background-color: #ffffff; color: #0f172a; border: 1px solid #e2e8f0; border-radius: 8px;")
        self._populate_tree()
        splitter.addWidget(self.tree)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px;")
        if hasattr(self.scroll, "viewport") and self.scroll.viewport() is not None:
            self.scroll.viewport().setStyleSheet("background-color: #ffffff; color: #0f172a;")
        self.form_container = QWidget()
        self.form_container.setStyleSheet("background-color: #ffffff; color: #0f172a;")
        self.form_layout = QFormLayout(self.form_container)
        self.scroll.setWidget(self.form_container)
        splitter.addWidget(self.scroll)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter, 1)

        # Bottom Action Bar
        bottom = QHBoxLayout()
        self.reset_cat_btn = QPushButton("Reset Category")
        self.reset_cat_btn.setStyleSheet(secondary_button_style())
        self.restore_all_btn = QPushButton("Restore All Defaults")
        self.restore_all_btn.setStyleSheet(secondary_button_style())
        self.cancel_btn = QPushButton("Discard Edits")
        self.cancel_btn.setStyleSheet(secondary_button_style())
        self.save_btn = QPushButton("Save Settings (Ctrl+S)")
        self.save_btn.setStyleSheet(primary_button_style() + "QPushButton { font-weight: bold; padding: 7px 20px; }")
        self.save_btn.setDefault(True)
        bottom.addWidget(self.reset_cat_btn)
        bottom.addWidget(self.restore_all_btn)
        bottom.addStretch()
        bottom.addWidget(self.cancel_btn)
        bottom.addWidget(self.save_btn)
        root.addLayout(bottom)

        self.search_edit.textChanged.connect(self._on_search)
        self.tree.currentItemChanged.connect(self._on_tree_selected)
        self.save_btn.clicked.connect(self._on_save)
        self.cancel_btn.clicked.connect(self._on_discard)
        self.reset_cat_btn.clicked.connect(self._on_reset_category)
        self.restore_all_btn.clicked.connect(self._on_restore_all)
        self.history_btn.clicked.connect(self._on_view_history)
        self.export_btn.clicked.connect(self._on_export_json)
        self.import_btn.clicked.connect(self._on_import_json)

        QShortcut(QKeySequence("Ctrl+K"), self, activated=lambda: self.search_edit.setFocus())
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._on_save)

        self._render_definitions(self.registry.by_category(1))

    def _populate_tree(self) -> None:
        self.tree.clear()
        for group_name, cats in self.registry.categories_by_group():
            group_item = QTreeWidgetItem([group_name])
            group_item.setFlags(group_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for cid, cname in cats:
                child = QTreeWidgetItem([f"#{cid:02d} {cname}"])
                child.setData(0, Qt.ItemDataRole.UserRole, cid)
                group_item.addChild(child)
            self.tree.addTopLevelItem(group_item)
            group_item.setExpanded(True)

    def _confirm_discard_if_dirty(self) -> bool:
        if not self._pending:
            return True
        res = QMessageBox.question(
            self,
            "Unsaved Settings Changes",
            f"You have {len(self._pending)} unsaved setting edit(s). Discard changes?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if res == QMessageBox.StandardButton.Yes:
            self._pending.clear()
            return True
        return False

    def _on_tree_selected(self, current: QTreeWidgetItem | None, previous: QTreeWidgetItem | None) -> None:
        if current is None:
            return
        cid = current.data(0, Qt.ItemDataRole.UserRole)
        if cid is None:
            return
        if not self._confirm_discard_if_dirty():
            if previous is not None:
                self.tree.blockSignals(True)
                self.tree.setCurrentItem(previous)
                self.tree.blockSignals(False)
            return
        self._current_category_id = int(cid)
        self._render_definitions(self.registry.by_category(int(cid)))

    def _on_search(self, text: str) -> None:
        if not text.strip():
            cid = self._current_category_id or 1
            self._render_definitions(self.registry.by_category(cid))
            return
        self._render_definitions(self.registry.search(text))

    def _clear_form(self) -> None:
        while self.form_layout.count():
            item = self.form_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._editors.clear()

    def _render_definitions(self, defs: list[SettingDefinition]) -> None:
        self._clear_form()
        self._loaded_versions.clear()

        for defn in defs:
            resolved = self.settings_service.resolve(defn.key, user_id=self.ctx.user_id)
            self._loaded_versions[defn.key] = resolved.version_int
            cur_val = self._pending.get(defn.key, resolved.value)
            editable = (
                not defn.locked
                and not defn.read_only
                and (defn.required_permission is None or self.ctx.has_permission(defn.required_permission))
            )

            row_widget = QWidget()
            row_lay = QHBoxLayout(row_widget)
            row_lay.setContentsMargins(0, 0, 0, 0)

            editor = self._build_editor(defn, cur_val, editable)
            self._editors[defn.key] = editor
            row_lay.addWidget(editor, 1)

            scope_badge = QLabel(f"[{defn.scope}]")
            scope_badge.setStyleSheet("color: #64748b; font-size: 11px;")
            row_lay.addWidget(scope_badge)

            label = QLabel(f"<b>{defn.label}</b><br/><small>{defn.key} — {defn.description}</small>")
            label.setWordWrap(True)
            self.form_layout.addRow(label, row_widget)

    def _build_editor(self, defn: SettingDefinition, value: Any, editable: bool) -> QWidget:
        if defn.widget_hint == "Toggle" or defn.value_type == "BOOL":
            cb = QCheckBox()
            cb.setChecked(bool(value))
            cb.setEnabled(editable)
            cb.stateChanged.connect(lambda _s, k=defn.key, w=cb: self._mark_dirty(k, w.isChecked()))
            return cb

        if defn.widget_hint == "Dropdown" and defn.choices:
            combo = QComboBox()
            for ch in defn.choices:
                combo.addItem(str(ch), ch)
            idx = combo.findData(value)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.setEnabled(editable)
            combo.currentIndexChanged.connect(
                lambda _i, k=defn.key, w=combo: self._mark_dirty(k, w.currentData())
            )
            return combo

        if defn.widget_hint == "SpinBox" and defn.value_type == "INT":
            spin = QSpinBox()
            spin.setRange(
                int(defn.min_value) if defn.min_value is not None else -1000000,
                int(defn.max_value) if defn.max_value is not None else 10000000,
            )
            spin.setValue(int(value))
            spin.setEnabled(editable)
            spin.valueChanged.connect(lambda v, k=defn.key: self._mark_dirty(k, v))
            return spin

        if defn.widget_hint in ("FolderPicker", "ImagePicker"):
            wrap = QWidget()
            lay = QHBoxLayout(wrap)
            lay.setContentsMargins(0, 0, 0, 0)
            edit = QLineEdit(str(value or ""))
            edit.setReadOnly(not editable)
            btn = QPushButton("Browse...")
            btn.setEnabled(editable)

            def _pick() -> None:
                if defn.widget_hint == "FolderPicker":
                    picked = QFileDialog.getExistingDirectory(self, defn.label)
                else:
                    picked, _ = QFileDialog.getOpenFileName(
                        self, defn.label, "", "Images (*.png *.jpg *.jpeg *.bmp)"
                    )
                if picked:
                    edit.setText(picked)

            btn.clicked.connect(_pick)
            edit.textChanged.connect(lambda t, k=defn.key: self._mark_dirty(k, t))
            lay.addWidget(edit, 1)
            lay.addWidget(btn)
            return wrap

        edit = QLineEdit(str(value if value is not None else ""))
        edit.setReadOnly(not editable)
        edit.textChanged.connect(lambda t, k=defn.key: self._mark_dirty(k, t))
        return edit

    def _mark_dirty(self, key: str, val: Any) -> None:
        self._pending[key] = val

    def _on_save(self) -> None:
        if not self._pending:
            return
        try:
            self.settings_service.save_settings(
                self.ctx,
                dict(self._pending),
                expected_versions=dict(self._loaded_versions),
                reason="Settings Center update",
            )
            saved_count = len(self._pending)
            self._pending.clear()
            cid = self._current_category_id or 1
            self._render_definitions(self.registry.by_category(cid))
            QMessageBox.information(self, "Settings Saved", f"Saved {saved_count} settings.")
        except SettingsConcurrencyError as exc:
            show_error_dialog(self, exc, title="Settings Concurrency Conflict")
            self.settings_service.refresh_cache()
            self._pending.clear()
            cid = self._current_category_id or 1
            self._render_definitions(self.registry.by_category(cid))
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Validation / Permission Error")

    def _on_discard(self) -> None:
        self._pending.clear()
        cid = self._current_category_id or 1
        self._render_definitions(self.registry.by_category(cid))

    def _on_reset_category(self) -> None:
        if self._current_category_id is None:
            return
        try:
            self.settings_service.reset_category(self.ctx, self._current_category_id)
            self._pending.clear()
            self._render_definitions(self.registry.by_category(self._current_category_id))
            QMessageBox.information(self, "Reset Complete", "Category settings restored to defaults.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Reset Failed")

    def _on_restore_all(self) -> None:
        res = QMessageBox.question(
            self,
            "Restore All Defaults",
            "Restore all permitted settings across all categories to factory defaults?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if res != QMessageBox.StandardButton.Yes:
            return
        try:
            self.settings_service.restore_all_defaults(self.ctx)
            self._pending.clear()
            cid = self._current_category_id or 1
            self._render_definitions(self.registry.by_category(cid))
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Restore Defaults Failed")

    def _on_view_history(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Settings Change History")
        dlg.resize(820, 460)
        lay = QVBoxLayout(dlg)
        tbl = QTableWidget(0, 6)
        tbl.setHorizontalHeaderLabels(["Timestamp", "Key", "Scope", "Old Value", "New Value", "Changed By"])
        with self.settings_service.db.read_only() as conn:
            rows = AuditRepository().query_settings_history(conn, limit=200)
        tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            tbl.setItem(i, 0, QTableWidgetItem(str(r["changed_at"])))
            tbl.setItem(i, 1, QTableWidgetItem(str(r["setting_key"])))
            tbl.setItem(i, 2, QTableWidgetItem(f"{r['scope']}:{r['scope_owner_id']}"))
            tbl.setItem(i, 3, QTableWidgetItem(str(r["old_value_json"] or "")))
            tbl.setItem(i, 4, QTableWidgetItem(str(r["new_value_json"])))
            tbl.setItem(i, 5, QTableWidgetItem(str(r["changed_by_username"] or r["changed_by"] or "")))
        lay.addWidget(tbl)
        dlg.exec()

    def _on_export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Settings JSON", "bedsheet_settings.json", "JSON (*.json)")
        if not path:
            return
        payload = self.settings_service.export_settings_json(self.ctx)
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload)
        QMessageBox.information(self, "Exported", f"Settings exported to {path}")

    def _on_import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Settings JSON", "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
            self.settings_service.import_settings_json(self.ctx, raw)
            self._pending.clear()
            cid = self._current_category_id or 1
            self._render_definitions(self.registry.by_category(cid))
            QMessageBox.information(self, "Imported", "Settings imported successfully.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Import Settings Failed")
