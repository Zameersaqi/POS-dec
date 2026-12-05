"""SCR-28: Workstation Printer Profiles, 13-Document Routing Matrix, Print Queue & True Preview Dialog."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError
from app.printing.dot_geometry import PAPER_PRESETS
from app.printing.preview_engine import PreviewDocument
from app.printing.print_manager import PrintManager
from app.repositories.printer_repo import DOCUMENT_TYPES
from app.services.auth_service import SecurityContext
from app.ui.error_dialog import show_error_dialog


class PrintPreviewDialog(QDialog):
    """True Engine-Parity Print Preview Window matching physical dot geometry."""

    def __init__(
        self,
        preview: PreviewDocument,
        *,
        on_print_callback=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.preview = preview
        self.on_print_callback = on_print_callback
        self.setWindowTitle(f"True Print Preview — {preview.title} [{preview.layer}]")
        self.setMinimumSize(680, 620)

        layout = QVBoxLayout(self)
        geom = preview.geometry
        meta_lbl = QLabel(
            f"Layer: {preview.layer}  |  Paper: {geom.paper_width_mm}mm  |  Printable: {geom.printable_width_mm}mm "
            f"({geom.printable_width_dots} dots @ {geom.dpi} DPI)  |  Logo Cap: {geom.effective_logo_max_dots} dots"
        )
        meta_lbl.setStyleSheet("color: #334155; font-size: 12px;")
        layout.addWidget(meta_lbl)

        if preview.warnings:
            warn_lbl = QLabel("Warnings: " + " ; ".join(preview.warnings))
            warn_lbl.setStyleSheet("color: #B45309; font-weight: 600;")
            layout.addWidget(warn_lbl)

        self.browser = QTextBrowser()
        self.browser.setHtml(preview.preview_html)
        layout.addWidget(self.browser, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.reject)
        btns.addWidget(close_btn)
        if self.on_print_callback is not None:
            print_btn = QPushButton("Print Now")
            print_btn.setDefault(True)
            print_btn.clicked.connect(self._on_print)
            btns.addWidget(print_btn)
        layout.addLayout(btns)

    def _on_print(self) -> None:
        if self.on_print_callback is not None:
            self.on_print_callback()
        self.accept()


class PrinterManagerDialog(QDialog):
    """SCR-28: Configure printer profiles, 13-document routing matrix, and retry print jobs."""

    def __init__(
        self,
        *,
        print_manager: PrintManager,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.pm = print_manager
        self.actor_ctx = actor_ctx
        self._selected_profile_id: int | None = None
        self._profiles: list[dict[str, Any]] = []

        self.setWindowTitle(f"Printer & Hardware Manager (SCR-28) — Workstation {self.pm.workstation.workstation_id}")
        self.setMinimumSize(1040, 680)
        self._build_ui()
        self.reload_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Profiles
        prof_tab = QWidget()
        prof_split = QHBoxLayout(prof_tab)

        left_col = QVBoxLayout()
        self.profile_table = QTableWidget(0, 5)
        self.profile_table.setHorizontalHeaderLabels(["ID", "Profile Name", "Layer", "Conn", "Paper / DPI"])
        self.profile_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.profile_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.profile_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.profile_table.itemSelectionChanged.connect(self._on_profile_selected)
        left_col.addWidget(self.profile_table, 1)

        left_btns = QHBoxLayout()
        new_btn = QPushButton("New Profile")
        new_btn.clicked.connect(self._on_new_profile)
        del_btn = QPushButton("Delete Selected")
        del_btn.clicked.connect(self._on_delete_profile)
        left_btns.addWidget(new_btn)
        left_btns.addWidget(del_btn)
        left_col.addLayout(left_btns)
        prof_split.addLayout(left_col, 1)

        # Profile Form Editor
        right_col = QVBoxLayout()
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.conn_combo = QComboBox()
        self.conn_combo.addItems(["USB", "LAN", "WIFI", "BLUETOOTH_COM", "SHARED", "FILE_PDF"])
        self.queue_edit = QLineEdit()
        self.queue_edit.setPlaceholderText("Windows Printer Name or IP:9100 or COM4")
        self.layer_combo = QComboBox()
        self.layer_combo.addItems(["DRIVER", "ESCPOS", "ZPL", "PDF"])
        self.preset_combo = QComboBox()
        self.preset_combo.addItems([*PAPER_PRESETS.keys(), "CUSTOM"])
        self.preset_combo.currentTextChanged.connect(self._on_preset_changed)

        self.paper_w_spin = QDoubleSpinBox()
        self.paper_w_spin.setRange(20.0, 400.0)
        self.paper_w_spin.setValue(80.0)
        self.printable_w_spin = QDoubleSpinBox()
        self.printable_w_spin.setRange(15.0, 400.0)
        self.printable_w_spin.setValue(72.0)
        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(72, 1200)
        self.dpi_spin.setValue(203)
        self.orient_combo = QComboBox()
        self.orient_combo.addItems(["PORTRAIT", "LANDSCAPE"])
        self.scale_spin = QSpinBox()
        self.scale_spin.setRange(50, 200)
        self.scale_spin.setValue(100)
        self.copies_spin = QSpinBox()
        self.copies_spin.setRange(1, 9)
        self.copies_spin.setValue(1)
        self.logo_dots_spin = QSpinBox()
        self.logo_dots_spin.setRange(64, 1200)
        self.logo_dots_spin.setValue(384)
        self.urdu_raster_chk = QCheckBox("Rasterize Urdu / RTL Text as Thermal Bitmap (GS v 0)")
        self.urdu_raster_chk.setChecked(True)
        self.auto_cut_chk = QCheckBox("Auto Partial Cut after Receipt")
        self.drawer_kick_chk = QCheckBox("Trigger Cash Drawer Kick Pulse")

        form.addRow("Profile Name:", self.name_edit)
        form.addRow("Connection Type:", self.conn_combo)
        form.addRow("Queue / Port / Host:", self.queue_edit)
        form.addRow("Output Layer:", self.layer_combo)
        form.addRow("Paper Preset:", self.preset_combo)
        form.addRow("Paper Width (mm):", self.paper_w_spin)
        form.addRow("Printable Width (mm):", self.printable_w_spin)
        form.addRow("Resolution (DPI):", self.dpi_spin)
        form.addRow("Orientation:", self.orient_combo)
        form.addRow("Scaling (%):", self.scale_spin)
        form.addRow("Copies:", self.copies_spin)
        form.addRow("Logo Max Width (dots):", self.logo_dots_spin)
        form.addRow("", self.urdu_raster_chk)
        form.addRow("", self.auto_cut_chk)
        form.addRow("", self.drawer_kick_chk)
        right_col.addLayout(form)

        act_btns = QHBoxLayout()
        save_btn = QPushButton("Save Profile")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_save_profile)
        preview_btn = QPushButton("True Preview")
        preview_btn.clicked.connect(self._on_preview_profile)
        test_btn = QPushButton("Test Print")
        test_btn.clicked.connect(self._on_test_print)
        act_btns.addWidget(save_btn)
        act_btns.addWidget(preview_btn)
        act_btns.addWidget(test_btn)
        right_col.addLayout(act_btns)
        right_col.addStretch(1)
        prof_split.addLayout(right_col, 1)

        self.tabs.addTab(prof_tab, "Printer Profiles (T72)")

        # Tab 2: 13-Document Routing Matrix
        route_tab = QWidget()
        route_layout = QVBoxLayout(route_tab)
        self.route_table = QTableWidget(len(DOCUMENT_TYPES), 3)
        self.route_table.setHorizontalHeaderLabels(["Document Type", "Assigned Printer Profile", "Template ID"])
        self.route_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.route_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        route_layout.addWidget(self.route_table, 1)

        save_routes_btn = QPushButton("Save All 13 Document Routes")
        save_routes_btn.clicked.connect(self._on_save_routes)
        route_layout.addWidget(save_routes_btn, alignment=Qt.AlignmentFlag.AlignRight)
        self.tabs.addTab(route_tab, "13-Document Routing Matrix (T73)")

        # Tab 3: Print Job Queue & Retries
        queue_tab = QWidget()
        queue_layout = QVBoxLayout(queue_tab)
        self.jobs_table = QTableWidget(0, 7)
        self.jobs_table.setHorizontalHeaderLabels(["Job ID", "Doc Type", "Source", "Status", "Attempts", "Parent Job", "Error"])
        self.jobs_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.jobs_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.jobs_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        queue_layout.addWidget(self.jobs_table, 1)

        q_btns = QHBoxLayout()
        refresh_q_btn = QPushButton("Refresh Queue")
        refresh_q_btn.clicked.connect(self.reload_jobs)
        retry_btn = QPushButton("Retry Failed Job")
        retry_btn.clicked.connect(self._on_retry_job)
        q_btns.addWidget(refresh_q_btn)
        q_btns.addWidget(retry_btn)
        q_btns.addStretch(1)
        queue_layout.addLayout(q_btns)
        self.tabs.addTab(queue_tab, "Print Queue (T74)")

    def reload_all(self) -> None:
        self._profiles = self.pm.list_profiles()
        self.profile_table.setRowCount(len(self._profiles))
        for idx, p in enumerate(self._profiles):
            self.profile_table.setItem(idx, 0, QTableWidgetItem(str(p["id"])))
            self.profile_table.setItem(idx, 1, QTableWidgetItem(str(p["profile_name"])))
            self.profile_table.setItem(idx, 2, QTableWidgetItem(str(p["layer"])))
            self.profile_table.setItem(idx, 3, QTableWidgetItem(str(p["connection_type"])))
            self.profile_table.setItem(idx, 4, QTableWidgetItem(f"{p['paper_preset']} ({p['dpi']} DPI)"))
        self._reload_routes()
        self.reload_jobs()

    def _reload_routes(self) -> None:
        routes = {r["document_type"]: r for r in self.pm.list_document_routes()}
        for row_idx, doc_type in enumerate(DOCUMENT_TYPES):
            dt_item = QTableWidgetItem(doc_type)
            dt_item.setFlags(dt_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.route_table.setItem(row_idx, 0, dt_item)

            combo = QComboBox()
            for p in self._profiles:
                combo.addItem(f"{p['profile_name']} [{p['layer']}]", int(p["id"]))
            assigned = routes.get(doc_type)
            if assigned:
                for ci in range(combo.count()):
                    if int(combo.itemData(ci)) == int(assigned["printer_profile_id"]):
                        combo.setCurrentIndex(ci)
                        break
            self.route_table.setCellWidget(row_idx, 1, combo)
            self.route_table.setItem(
                row_idx, 2, QTableWidgetItem(str(assigned["template_id"]) if assigned else "default")
            )

    def reload_jobs(self) -> None:
        jobs = self.pm.list_print_jobs(limit=150)
        self.jobs_table.setRowCount(len(jobs))
        for idx, j in enumerate(jobs):
            self.jobs_table.setItem(idx, 0, QTableWidgetItem(str(j["id"])))
            self.jobs_table.setItem(idx, 1, QTableWidgetItem(str(j["document_type"])))
            self.jobs_table.setItem(idx, 2, QTableWidgetItem(f"{j['source_type']} #{j['source_id']}"))
            self.jobs_table.setItem(idx, 3, QTableWidgetItem(str(j["status"])))
            self.jobs_table.setItem(idx, 4, QTableWidgetItem(str(j["attempts"])))
            self.jobs_table.setItem(idx, 5, QTableWidgetItem(str(j["parent_job_id"] or "")))
            self.jobs_table.setItem(idx, 6, QTableWidgetItem(str(j["error_code"] or "")))

    def _on_preset_changed(self, preset: str) -> None:
        spec = PAPER_PRESETS.get(preset)
        if spec:
            self.paper_w_spin.setValue(float(spec["paper_width_mm"]))
            self.printable_w_spin.setValue(float(spec["printable_width_mm"]))
            self.dpi_spin.setValue(int(spec["default_dpi"]))
            self.logo_dots_spin.setValue(int(spec["default_logo_max_dots"]))

    def _on_profile_selected(self) -> None:
        row = self.profile_table.currentRow()
        if not (0 <= row < len(self._profiles)):
            return
        p = self._profiles[row]
        self._selected_profile_id = int(p["id"])
        self.name_edit.setText(str(p["profile_name"]))
        self.conn_combo.setCurrentText(str(p["connection_type"]))
        self.queue_edit.setText(str(p["windows_queue"]))
        self.layer_combo.setCurrentText(str(p["layer"]))
        self.preset_combo.setCurrentText(str(p["paper_preset"]))
        self.paper_w_spin.setValue(float(p["paper_width_mm"]))
        self.printable_w_spin.setValue(float(p["printable_width_mm"]))
        self.dpi_spin.setValue(int(p["dpi"]))
        self.orient_combo.setCurrentText(str(p["orientation"]))
        self.scale_spin.setValue(int(p["scaling_pct"]))
        self.copies_spin.setValue(int(p["copies"]))
        self.logo_dots_spin.setValue(int(p["logo_max_dots"]))
        self.urdu_raster_chk.setChecked(bool(p["urdu_raster"]))
        self.auto_cut_chk.setChecked(bool(p["auto_cut"]))
        self.drawer_kick_chk.setChecked(bool(p["drawer_kick"]))

    def _on_new_profile(self) -> None:
        self._selected_profile_id = None
        self.name_edit.clear()
        self.queue_edit.clear()
        self.name_edit.setFocus()

    def _on_save_profile(self) -> None:
        try:
            preset = self.preset_combo.currentText()
            p_h = PAPER_PRESETS.get(preset, {}).get("paper_height_mm")
            self._selected_profile_id = self.pm.save_profile(
                self.actor_ctx,
                profile_id=self._selected_profile_id,
                profile_name=self.name_edit.text(),
                connection_type=self.conn_combo.currentText(),
                windows_queue=self.queue_edit.text(),
                layer=self.layer_combo.currentText(),
                paper_preset=preset,
                paper_width_mm=float(self.paper_w_spin.value()),
                paper_height_mm=float(p_h) if p_h is not None else None,
                printable_width_mm=float(self.printable_w_spin.value()),
                dpi=int(self.dpi_spin.value()),
                orientation=self.orient_combo.currentText(),
                scaling_pct=int(self.scale_spin.value()),
                copies=int(self.copies_spin.value()),
                logo_max_dots=int(self.logo_dots_spin.value()),
                urdu_raster=self.urdu_raster_chk.isChecked(),
                auto_cut=self.auto_cut_chk.isChecked(),
                drawer_kick=self.drawer_kick_chk.isChecked(),
            )
            self.reload_all()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Save Profile Failed")

    def _on_delete_profile(self) -> None:
        if self._selected_profile_id is None:
            return
        try:
            self.pm.delete_profile(self.actor_ctx, self._selected_profile_id)
            self._selected_profile_id = None
            self.reload_all()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Delete Profile Failed")

    def _on_preview_profile(self) -> None:
        pid = self._selected_profile_id
        if pid is None and self._profiles:
            pid = int(self._profiles[0]["id"])
        if pid is None:
            return
        try:
            _, preview = self.pm.preview_document(
                document_type="POS_RECEIPT",
                source_type="TEST_PRINT",
                source_id=pid,
                profile_id_override=pid,
                extra_lines=[("Workstation:", self.pm.workstation.workstation_id), ("Preview:", "Engine Parity Mode")],
            )
            dlg = PrintPreviewDialog(preview, on_print_callback=lambda: self._on_test_print(), parent=self)
            dlg.exec()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Preview Failed")

    def _on_test_print(self) -> None:
        pid = self._selected_profile_id
        if pid is None and self._profiles:
            pid = int(self._profiles[0]["id"])
        if pid is None:
            return
        try:
            res = self.pm.test_print(self.actor_ctx, profile_id=pid)
            self.reload_jobs()
            QMessageBox.information(self, "Test Print", f"Job #{res.job_id} status: {res.status}")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Test Print Failed")

    def _on_save_routes(self) -> None:
        try:
            for row_idx, doc_type in enumerate(DOCUMENT_TYPES):
                combo = self.route_table.cellWidget(row_idx, 1)
                tpl_item = self.route_table.item(row_idx, 2)
                if isinstance(combo, QComboBox):
                    self.pm.set_document_route(
                        self.actor_ctx,
                        document_type=doc_type,
                        printer_profile_id=int(combo.currentData()),
                        template_id=tpl_item.text() if tpl_item else "default",
                    )
            QMessageBox.information(self, "Routing Saved", "All 13 document printer routes saved.")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Save Routing Failed")

    def _on_retry_job(self) -> None:
        row = self.jobs_table.currentRow()
        if row < 0:
            return
        job_id = int(self.jobs_table.item(row, 0).text())
        try:
            res = self.pm.retry_failed_job(self.actor_ctx, job_id, async_dispatch=False)
            self.reload_jobs()
            QMessageBox.information(self, "Retry Complete", f"Retry Job #{res.job_id} status: {res.status}")
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Retry Failed")
