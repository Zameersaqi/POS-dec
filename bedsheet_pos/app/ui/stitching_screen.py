"""SCR-21: Custom Stitching & Tailoring Work Orders Board."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.domain.quantity import format_qty_milli
from app.printing.print_manager import PrintDispatchResult, PrintManager
from app.services.auth_service import AuthService, SecurityContext
from app.services.order_service import OrderService, StitchingLineInput
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class CreateStitchingJobDialog(QDialog):
    """Comprehensive Stitching Job dialog: customer measurements, tailor, due date, fabric issue & extra charges."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        product_service: ProductService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        auth_service: AuthService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.prod_service = product_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.auth_service = auth_service
        self.created_job_no: str = ""
        self._customers = [c for c in self.os.list_customers(self.actor_ctx, active_only=True) if int(c["is_walkin"]) == 0]
        self._variants = self.prod_service.search_variants(self.actor_ctx, query="", include_inactive=False)
        self._extra_lines: list[dict[str, Any]] = []
        self.setWindowTitle("Create Custom Stitching / Tailoring Job")
        self.setMinimumSize(780, 620)
        self._build_ui()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()

        self.cust_combo = QComboBox()
        for c in self._customers:
            phone = f" ({c['phone']})" if c.get("phone") else ""
            self.cust_combo.addItem(f"{c['name']}{phone}", int(c["id"]))
        self.cust_combo.currentIndexChanged.connect(self._reload_measurements)
        form.addRow("Customer *:", self.cust_combo)

        meas_row = QHBoxLayout()
        self.meas_combo = QComboBox()
        meas_row.addWidget(self.meas_combo, 1)
        add_meas_btn = QPushButton("+ Quick Measurement")
        add_meas_btn.clicked.connect(self._on_quick_measurement)
        meas_row.addWidget(add_meas_btn)
        form.addRow("Measurement Profile:", meas_row)

        self.tailor_combo = QComboBox()
        self.tailor_combo.addItem("(Unassigned)", None)
        if self.auth_service is not None:
            for u in self.auth_service.list_users():
                if int(u.get("is_active", 0)) != 1:
                    continue
                role_codes = ",".join(r["code"] for r in (u.get("roles") or []))
                self.tailor_combo.addItem(f"{u['full_name']} ({role_codes})", int(u["id"]))
        form.addRow("Assigned Tailor:", self.tailor_combo)

        default_due = date.today() + timedelta(days=5)
        self.due_edit = QDateEdit()
        self.due_edit.setCalendarPopup(True)
        self.due_edit.setDisplayFormat("yyyy-MM-dd")
        self.due_edit.setDate(QDate(default_due.year, default_due.month, default_due.day))
        form.addRow("Promised Due Date:", self.due_edit)

        self.labour_edit = QLineEdit("1500")
        self.adv_edit = QLineEdit("500")
        form.addRow("Labour Charge (PKR):", self.labour_edit)
        form.addRow("Advance Paid (PKR):", self.adv_edit)
        root.addLayout(form)

        # Fabric Issued / Extra Charges Section
        fab_box = QGroupBox("Optional Fabric Issued from Stock / Extra Tailoring Charges")
        fv = QVBoxLayout(fab_box)
        frow = QHBoxLayout()

        self.kind_combo = QComboBox()
        self.kind_combo.addItems(["FABRIC_ISSUED", "CHARGE"])
        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        frow.addWidget(self.kind_combo)

        self.var_combo = QComboBox()
        for v in self._variants:
            self.var_combo.addItem(f"{v['sku']} — {v['name_en']} [{v['item_type']}]", v)
        self.var_combo.currentIndexChanged.connect(self._on_variant_changed)
        frow.addWidget(self.var_combo, 2)

        self.roll_combo = QComboBox()
        self.roll_combo.addItem("(No Roll)", None)
        frow.addWidget(self.roll_combo, 1)

        self.line_qty_edit = QLineEdit("2.5")
        self.line_qty_edit.setMaximumWidth(75)
        frow.addWidget(QLabel("Qty:"))
        frow.addWidget(self.line_qty_edit)

        self.line_rate_edit = QLineEdit("0")
        self.line_rate_edit.setMaximumWidth(95)
        frow.addWidget(QLabel("Rate (PKR):"))
        frow.addWidget(self.line_rate_edit)

        add_ln_btn = QPushButton("+ Add Line")
        add_ln_btn.clicked.connect(self._on_add_extra_line)
        frow.addWidget(add_ln_btn)
        fv.addLayout(frow)

        self.lines_table = QTableWidget(0, 5)
        self.lines_table.setHorizontalHeaderLabels(["Kind", "Variant / SKU", "Roll", "Qty", "Rate (PKR)"])
        lh = self.lines_table.horizontalHeader()
        for col in (0, 2, 3, 4):
            lh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.lines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        fv.addWidget(self.lines_table)

        rem_btn = QPushButton("Remove Selected Line")
        rem_btn.clicked.connect(self._on_remove_extra_line)
        fv.addWidget(rem_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        root.addWidget(fab_box, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Create Stitching Job")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        root.addLayout(btns)

        self._reload_measurements()
        self._on_variant_changed()
        self._on_kind_changed()

    def _reload_measurements(self) -> None:
        self.meas_combo.clear()
        cid = self.cust_combo.currentData()
        if cid is None:
            return
        req = bool(self.settings_service.get("stch.require_measurement_profile"))
        if not req:
            self.meas_combo.addItem("(No Measurement Profile)", None)
        try:
            profiles = self.os.list_measurements(self.actor_ctx, int(cid))
            for m in profiles:
                summary = ", ".join(f"{k}:{v}" for k, v in (m.get("measurements") or {}).items() if str(v).strip())
                self.meas_combo.addItem(
                    f"v{m['version']} {m['template_type']} — {summary[:60]}",
                    int(m["id"]),
                )
        except Exception:  # noqa: BLE001
            pass

    def _on_quick_measurement(self) -> None:
        cid = self.cust_combo.currentData()
        if cid is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Quick Add Measurement Profile")
        dlg.setMinimumWidth(380)
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        tpl_combo = QComboBox()
        tpl_combo.addItems(["BEDSHEET_FITTED", "BEDSHEET_FLAT", "DUVET_COVER", "PILLOW_SET", "CURTAIN"])
        w_edit = QLineEdit("72")
        l_edit = QLineEdit("78")
        d_edit = QLineEdit("12")
        note_edit = QLineEdit()
        form.addRow("Template Type:", tpl_combo)
        form.addRow("Width (inches):", w_edit)
        form.addRow("Length (inches):", l_edit)
        form.addRow("Drop / Depth (inches):", d_edit)
        form.addRow("Notes:", note_edit)
        lay.addLayout(form)
        ok_b = QPushButton("Save Measurement")
        ok_b.clicked.connect(dlg.accept)
        lay.addWidget(ok_b)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.os.add_measurement_profile(
                self.actor_ctx,
                customer_id=int(cid),
                template_type=tpl_combo.currentText(),
                measurements={
                    "width_in": w_edit.text().strip(),
                    "length_in": l_edit.text().strip(),
                    "depth_in": d_edit.text().strip(),
                    "notes": note_edit.text().strip(),
                },
            )
            self._reload_measurements()
            if self.meas_combo.count() > 0:
                idx = 1 if self.meas_combo.itemData(0) is None and self.meas_combo.count() > 1 else 0
                self.meas_combo.setCurrentIndex(idx)
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Add Measurement Failed")

    def _on_kind_changed(self) -> None:
        is_fab = self.kind_combo.currentText() == "FABRIC_ISSUED"
        self.var_combo.setEnabled(is_fab)
        self.roll_combo.setEnabled(is_fab)
        self.line_qty_edit.setEnabled(is_fab)

    def _on_variant_changed(self) -> None:
        self.roll_combo.clear()
        self.roll_combo.addItem("(Stock Balance / No Specific Roll)", None)
        v = self.var_combo.currentData()
        if not isinstance(v, dict):
            return
        self.line_rate_edit.setText(str(int(v.get("retail_price_paisa") or 0) // 100))
        if str(v.get("item_type")) == "ROLL_FABRIC":
            try:
                with self.os.db.read_only() as conn:
                    rolls = self.os.inv_repo.list_rolls(conn, variant_id=int(v["id"]), include_exhausted=False)
                for r in rolls:
                    rem = format_qty_milli(int(r["remaining_length_milli"]))
                    self.roll_combo.addItem(f"{r['roll_code']} ({rem} {r['unit_code']})", (int(r["id"]), r["roll_code"]))
            except Exception:  # noqa: BLE001
                pass

    def _on_add_extra_line(self) -> None:
        kind = self.kind_combo.currentText()
        try:
            rate_p = pkr_to_paisa(self.line_rate_edit.text().strip() or "0")
            if kind == "FABRIC_ISSUED":
                v = self.var_combo.currentData()
                if not isinstance(v, dict):
                    return
                qty_str = self.line_qty_edit.text().strip() or "0"
                roll_data = self.roll_combo.currentData()
                roll_id = roll_data[0] if isinstance(roll_data, tuple) else None
                roll_code = roll_data[1] if isinstance(roll_data, tuple) else "-"
                self._extra_lines.append(
                    {
                        "line_kind": kind,
                        "variant_id": int(v["id"]),
                        "label": f"{v['sku']} — {v['name_en']}",
                        "roll_id": roll_id,
                        "roll_code": roll_code,
                        "qty": qty_str,
                        "rate_paisa": rate_p,
                    }
                )
            else:
                self._extra_lines.append(
                    {
                        "line_kind": "CHARGE",
                        "variant_id": None,
                        "label": "Extra Tailoring / Embroidery Charge",
                        "roll_id": None,
                        "roll_code": "-",
                        "qty": "0",
                        "rate_paisa": rate_p,
                    }
                )
            self._render_extra_lines()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Add Line")

    def _on_remove_extra_line(self) -> None:
        row = self.lines_table.currentRow()
        if 0 <= row < len(self._extra_lines):
            self._extra_lines.pop(row)
            self._render_extra_lines()

    def _render_extra_lines(self) -> None:
        self.lines_table.setRowCount(len(self._extra_lines))
        for idx, ln in enumerate(self._extra_lines):
            self.lines_table.setItem(idx, 0, QTableWidgetItem(ln["line_kind"]))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(ln["label"]))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(ln["roll_code"]))
            self.lines_table.setItem(idx, 3, QTableWidgetItem(ln["qty"]))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(ln["rate_paisa"]))))

    def _on_save(self) -> None:
        try:
            labour_p = pkr_to_paisa(self.labour_edit.text().strip() or "0")
            adv_p = pkr_to_paisa(self.adv_edit.text().strip() or "0")
            lines = [StitchingLineInput(line_kind="LABOUR", rate_paisa=labour_p)]
            for ln in self._extra_lines:
                lines.append(
                    StitchingLineInput(
                        line_kind=str(ln["line_kind"]),
                        variant_id=ln["variant_id"],
                        qty=ln["qty"],
                        rate_paisa=int(ln["rate_paisa"]),
                        roll_id=ln["roll_id"],
                    )
                )
            meas_id = self.meas_combo.currentData()
            tailor_id = self.tailor_combo.currentData()
            _, jno = self.os.create_stitching_order(
                self.actor_ctx,
                customer_id=int(self.cust_combo.currentData()),
                lines=lines,
                measurement_profile_id=int(meas_id) if meas_id is not None else None,
                tailor_user_id=int(tailor_id) if tailor_id is not None else None,
                due_date=self.due_edit.date().toString("yyyy-MM-dd"),
                labour_charge_paisa=labour_p,
                advance_paid_paisa=adv_p,
            )
            self.created_job_no = jno
            self.accept()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Create Job Failed")


class StitchingScreen(QWidget):
    """SCR-21: Manage tailoring jobs (STCH-1001+), measurements, fabric issuance, and stage progression."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        product_service: ProductService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        auth_service: AuthService | None = None,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.os = order_service
        self.prod_service = product_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.auth_service = auth_service
        self.print_manager = print_manager
        self._jobs: list[dict[str, Any]] = []
        self._filtered_jobs: list[dict[str, Any]] = []
        self._build_ui()
        self.reload()

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(
            paisa,
            symbol=str(self.settings_service.get("reg.currency_symbol") or "Rs."),
            decimals=int(self.settings_service.get("reg.currency_decimals") or 0),
        )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top = QHBoxLayout()

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search Job No, Customer, or Tailor...")
        self.search_edit.textChanged.connect(self._render_table)
        top.addWidget(self.search_edit, 2)

        top.addWidget(QLabel("Stage:"))
        self.status_combo = QComboBox()
        self.status_combo.addItems(["ALL", "INQUIRY", "CONFIRMED", "IN_PROGRESS", "READY", "DELIVERED", "CANCELLED"])
        self.status_combo.currentIndexChanged.connect(self._render_table)
        top.addWidget(self.status_combo)

        new_btn = QPushButton("+ New Stitching Job")
        new_btn.clicked.connect(self._on_create)
        prog_btn = QPushButton("In Progress")
        prog_btn.clicked.connect(lambda: self._on_status("IN_PROGRESS"))
        ready_btn = QPushButton("Ready")
        ready_btn.clicked.connect(lambda: self._on_status("READY"))
        deliv_btn = QPushButton("Delivered")
        deliv_btn.clicked.connect(lambda: self._on_status("DELIVERED"))
        cancel_btn = QPushButton("Cancel Job")
        cancel_btn.clicked.connect(lambda: self._on_status("CANCELLED"))
        top.addWidget(new_btn)
        top.addWidget(prog_btn)
        top.addWidget(ready_btn)
        top.addWidget(deliv_btn)
        top.addWidget(cancel_btn)

        if self.print_manager is not None:
            print_btn = QPushButton("Print / Preview Slip")
            print_btn.clicked.connect(self._on_print_slip)
            top.addWidget(print_btn)

        root.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Vertical)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Job No", "Customer", "Tailor", "Due Date", "Labour Charge", "Advance Paid", "Status"])
        hdr = self.table.horizontalHeader()
        for col in (0, 2, 3, 4, 5, 6):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._load_selected_details)
        splitter.addWidget(self.table)

        detail_box = QGroupBox("Selected Stitching Job Lines & Customer Measurements")
        dl = QVBoxLayout(detail_box)
        self.detail_lbl = QLabel("Select a stitching job above to inspect fabric issues, charges, and measurement specs.")
        self.detail_lbl.setStyleSheet("font-weight: 600;")
        dl.addWidget(self.detail_lbl)

        self.tabs = QTabWidget()
        self.lines_table = QTableWidget(0, 5)
        self.lines_table.setHorizontalHeaderLabels(["Kind", "SKU", "Description", "Qty", "Rate"])
        lh = self.lines_table.horizontalHeader()
        for col in (0, 1, 3, 4):
            lh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.lines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.lines_table, "Job Lines (Fabric & Labour)")

        self.meas_table = QTableWidget(0, 2)
        self.meas_table.setHorizontalHeaderLabels(["Measurement Parameter", "Value"])
        mh = self.meas_table.horizontalHeader()
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        mh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.meas_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.meas_table, "Measurement Profile")

        dl.addWidget(self.tabs, 1)
        splitter.addWidget(detail_box)
        splitter.setSizes([360, 250])
        root.addWidget(splitter, 1)

    def refresh(self) -> None:
        self.reload()

    def reload(self) -> None:
        try:
            self._jobs = self.os.list_stitching_orders(self.actor_ctx)
            self._render_table()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Stitching Jobs")

    def _render_table(self) -> None:
        q_txt = self.search_edit.text().strip().lower()
        st = self.status_combo.currentText()
        self._filtered_jobs = []
        for j in self._jobs:
            if st != "ALL" and str(j["status"]).upper() != st:
                continue
            if q_txt and (
                q_txt not in str(j["job_no"]).lower()
                and q_txt not in str(j.get("customer_name") or "").lower()
                and q_txt not in str(j.get("tailor_name") or "").lower()
            ):
                continue
            self._filtered_jobs.append(j)

        self.table.setRowCount(len(self._filtered_jobs))
        for idx, j in enumerate(self._filtered_jobs):
            self.table.setItem(idx, 0, QTableWidgetItem(str(j["job_no"])))
            self.table.setItem(idx, 1, QTableWidgetItem(str(j["customer_name"])))
            self.table.setItem(idx, 2, QTableWidgetItem(str(j.get("tailor_name") or "-")))
            self.table.setItem(idx, 3, QTableWidgetItem(str(j.get("due_date") or "")))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(j["labour_charge_paisa"]))))
            self.table.setItem(idx, 5, QTableWidgetItem(self._fmt(int(j["advance_paid_paisa"]))))
            self.table.setItem(idx, 6, QTableWidgetItem(str(j["status"])))

        if self._filtered_jobs:
            if self.table.currentRow() < 0:
                self.table.selectRow(0)
            self._load_selected_details()
        else:
            self.lines_table.setRowCount(0)
            self.meas_table.setRowCount(0)
            self.detail_lbl.setText("No matching stitching jobs found.")

    def _current_job(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered_jobs):
            return self._filtered_jobs[row]
        return None

    def _load_selected_details(self) -> None:
        j = self._current_job()
        if j is None:
            self.lines_table.setRowCount(0)
            self.meas_table.setRowCount(0)
            return
        try:
            with self.os.db.read_only() as conn:
                full = self.os.repo.get_stitching_order(conn, int(j["id"]))
            if full is None:
                return
            meas_rows = self.os.list_measurements(self.actor_ctx, int(full["customer_id"]))
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Job Details")
            return

        lines = full.get("lines") or []
        self.lines_table.setRowCount(len(lines))
        for idx, ln in enumerate(lines):
            self.lines_table.setItem(idx, 0, QTableWidgetItem(str(ln["line_kind"])))
            self.lines_table.setItem(idx, 1, QTableWidgetItem(str(ln.get("sku") or "-")))
            self.lines_table.setItem(idx, 2, QTableWidgetItem(str(ln.get("name_en") or "Tailoring / Extra Charge")))
            qty_txt = (
                f"{format_qty_milli(int(ln['qty_milli']))} {ln.get('unit_code') or ''}".strip()
                if int(ln.get("qty_milli") or 0) > 0
                else "-"
            )
            self.lines_table.setItem(idx, 3, QTableWidgetItem(qty_txt))
            self.lines_table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(ln["rate_paisa"]))))

        self.meas_table.setRowCount(0)
        mp_id = full.get("measurement_profile_id")
        matched_mp = next((m for m in meas_rows if int(m["id"]) == int(mp_id)), None) if mp_id else None
        if matched_mp is not None:
            kv = [("Template", matched_mp["template_type"]), ("Version", f"v{matched_mp['version']}")]
            for k, v in (matched_mp.get("measurements") or {}).items():
                kv.append((str(k), str(v)))
            self.meas_table.setRowCount(len(kv))
            for idx, (k, v) in enumerate(kv):
                self.meas_table.setItem(idx, 0, QTableWidgetItem(k))
                self.meas_table.setItem(idx, 1, QTableWidgetItem(v))

        self.detail_lbl.setText(
            f"{full['job_no']} | Customer: {full['customer_name']} | Tailor: {full.get('tailor_name') or 'Unassigned'} | "
            f"Due: {full.get('due_date') or '-'} | Status: {full['status']}"
        )

    def _on_create(self) -> None:
        try:
            customers = [c for c in self.os.list_customers(self.actor_ctx, active_only=True) if int(c["is_walkin"]) == 0]
            if not customers:
                QMessageBox.information(self, "Customer Needed", "Create a named customer before opening a tailoring job.")
                return
            dlg = CreateStitchingJobDialog(
                order_service=self.os,
                product_service=self.prod_service,
                settings_service=self.settings_service,
                actor_ctx=self.actor_ctx,
                auth_service=self.auth_service,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.reload()
                QMessageBox.information(self, "Job Created", f"Stitching Job {dlg.created_job_no} opened.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Create Job Failed")

    def _on_status(self, st: str) -> None:
        j = self._current_job()
        if j is None:
            return
        if st == "CANCELLED":
            confirm = QMessageBox.question(
                self,
                "Cancel Stitching Job",
                f"Cancel tailoring job {j['job_no']} for {j['customer_name']}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        try:
            self.os.update_stitching_status(self.actor_ctx, int(j["id"]), st)
            self.reload()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Status Update Failed")

    def _on_print_slip(self) -> None:
        if self.print_manager is None:
            return
        j = self._current_job()
        if j is None:
            return
        try:
            with self.os.db.read_only() as conn:
                full = self.os.repo.get_stitching_order(conn, int(j["id"]))
            if full is None:
                return
            extra: list[tuple[str, str]] = [
                ("Job No:", str(full["job_no"])),
                ("Customer:", str(full["customer_name"])),
                ("Tailor:", str(full.get("tailor_name") or "Unassigned")),
                ("Due Date:", str(full.get("due_date") or "-")),
                ("Stage:", str(full["status"])),
                ("Labour Charge:", self._fmt(int(full["labour_charge_paisa"]))),
                ("Advance Paid:", self._fmt(int(full["advance_paid_paisa"]))),
            ]
            for ln in full.get("lines") or []:
                if ln["line_kind"] == "FABRIC_ISSUED":
                    extra.append(
                        (
                            f"Fabric: {ln.get('sku') or ''}",
                            f"{format_qty_milli(int(ln['qty_milli']))} {ln.get('unit_code') or ''}",
                        )
                    )
            jid = int(full["id"])
            _, preview = self.print_manager.preview_document(
                document_type="STITCHING_SLIP",
                source_type="STITCHING_ORDER",
                source_id=jid,
                extra_lines=extra,
            )

            def _do_print() -> None:
                res = self.print_manager.print_document(
                    self.actor_ctx,
                    document_type="STITCHING_SLIP",
                    source_type="STITCHING_ORDER",
                    source_id=jid,
                    extra_lines=extra,
                    async_dispatch=False,
                )
                if isinstance(res, PrintDispatchResult) and res.status == "FAILED":
                    QMessageBox.warning(
                        self,
                        "Printer Offline",
                        f"Job Slip #{res.job_id} queued as FAILED ({res.error_code or 'Printer unreachable'}).",
                    )
                else:
                    QMessageBox.information(self, "Printed", f"Stitching Slip Job #{res.job_id}: {res.status}.")

            PrintPreviewDialog(preview, on_print_callback=_do_print, parent=self).exec()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Print Stitching Slip Failed")
