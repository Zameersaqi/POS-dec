"""Fabric Rolls (Thaan) Lifecycle Management Screen (SCR-07)."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import pkr_to_paisa
from app.domain.quantity import format_qty_milli
from app.printing.print_manager import PrintManager
from app.services.auth_service import SecurityContext
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.ui.error_dialog import show_error_dialog
from app.ui.printer_manager_dialog import PrintPreviewDialog


class RegisterRollDialog(QDialog):
    def __init__(
        self,
        *,
        inventory_service: InventoryService,
        product_service: ProductService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.inventory_service = inventory_service
        self.product_service = product_service
        self.actor_ctx = actor_ctx
        self.setWindowTitle("Register New Fabric Roll (Thaan)")
        self.setMinimumWidth(460)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.variant_combo = QComboBox()
        roll_variants = self.product_service.search_variants(
            self.actor_ctx, item_type="ROLL_FABRIC", include_inactive=False
        )
        for v in roll_variants:
            label = f"{v['sku']} — {v['name_en']} ({v['attribute_signature'] or 'Standard'})"
            self.variant_combo.addItem(label, int(v["id"]))
        form.addRow("Fabric Variant *", self.variant_combo)

        self.length_edit = QLineEdit("40.000")
        form.addRow("Roll Length *", self.length_edit)

        self.unit_combo = QComboBox()
        self.unit_combo.addItems(["MTR", "GAZ", "YRD"])
        form.addRow("Roll Unit", self.unit_combo)

        self.cost_edit = QLineEdit("0")
        form.addRow("Cost / Unit (Rs.)", self.cost_edit)

        self.lot_edit = QLineEdit()
        self.lot_edit.setPlaceholderText("Optional mill dye lot / batch #")
        form.addRow("Mill Dye Lot", self.lot_edit)

        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText("Leave blank to auto-assign RL-1001+")
        form.addRow("Custom Roll Code", self.code_edit)
        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Register Roll")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _on_save(self) -> None:
        vid = self.variant_combo.currentData()
        if vid is None:
            QMessageBox.warning(self, "No Roll Variant", "Create a ROLL_FABRIC product variant first.")
            return
        try:
            self.inventory_service.register_roll(
                self.actor_ctx,
                variant_id=int(vid),
                original_length=self.length_edit.text().strip(),
                unit_code=self.unit_combo.currentText(),
                unit_cost_paisa=pkr_to_paisa(self.cost_edit.text() or "0"),
                mill_lot=self.lot_edit.text(),
                roll_code=self.code_edit.text().strip() or None,
            )
            self.accept()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Register Roll")


class RollWasteDialog(QDialog):
    """Structured dialog for recording fabric roll waste, shrinkage, or marking remaining damaged."""

    def __init__(self, *, roll: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.roll = roll
        self.setWindowTitle(f"Log Waste / Damage — {roll['roll_code']}")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        rem_txt = f"{format_qty_milli(int(roll['remaining_length_milli']))} {roll['unit_code']}"
        form.addRow("Roll:", QLabel(f"{roll['roll_code']} — {roll['name_en']}"))
        form.addRow("Remaining Length:", QLabel(rem_txt))

        self.qty_edit = QLineEdit()
        self.qty_edit.setPlaceholderText(f"Length in {roll['unit_code']} (e.g. 0.500)")
        form.addRow(f"Waste / Damaged ({roll['unit_code']}) *:", self.qty_edit)

        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("e.g., Stain, Mis-cut, Edge defect")
        form.addRow("Mandatory Reason *:", self.reason_edit)

        self.damaged_chk = QCheckBox("Mark remaining roll as DAMAGED / closed for counter sales")
        form.addRow("", self.damaged_chk)
        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Waste Entry")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_ok)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _on_ok(self) -> None:
        if not self.qty_edit.text().strip() or not self.reason_edit.text().strip():
            QMessageBox.warning(self, "Missing Input", "Enter both waste length and reason.")
            return
        self.accept()


class RollsScreen(QWidget):
    """SCR-07: Active/Remnant/Exhausted Fabric Roll Tracking, Cuts, Waste, Labels & History."""

    def __init__(
        self,
        *,
        inventory_service: InventoryService,
        product_service: ProductService,
        actor_ctx: SecurityContext,
        print_manager: PrintManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.inventory_service = inventory_service
        self.product_service = product_service
        self.actor_ctx = actor_ctx
        self.print_manager = print_manager
        self._rolls_cache: list[dict[str, Any]] = []
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        hdr = QHBoxLayout()
        title = QLabel("Fabric Rolls (Thaan Inventory) — SCR-07")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        hdr.addWidget(title)
        hdr.addStretch(1)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search Roll Code, SKU, Fabric, or Mill Lot...")
        self.search_edit.textChanged.connect(self._render_rolls)
        hdr.addWidget(self.search_edit, 2)

        self.status_filter = QComboBox()
        self.status_filter.addItems(["ACTIVE & REMNANT", "ACTIVE", "REMNANT", "EXHAUSTED", "DAMAGED", "ALL"])
        self.status_filter.currentIndexChanged.connect(self.refresh)
        hdr.addWidget(self.status_filter)

        reg_btn = QPushButton("+ Register Thaan Roll")
        reg_btn.setVisible(self.actor_ctx.has_permission("inventory.manage_rolls"))
        reg_btn.clicked.connect(self._on_register_roll)
        hdr.addWidget(reg_btn)
        layout.addLayout(hdr)

        self.rolls_table = QTableWidget(0, 8)
        self.rolls_table.setHorizontalHeaderLabels([
            "Roll Code",
            "SKU",
            "Fabric Product",
            "Original",
            "Remaining",
            "Unit",
            "Mill Lot",
            "Status",
        ])
        self.rolls_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rolls_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        rh = self.rolls_table.horizontalHeader()
        for col in (0, 1, 3, 4, 5, 6, 7):
            rh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        rh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.rolls_table.itemSelectionChanged.connect(self._refresh_history)
        layout.addWidget(self.rolls_table, 3)

        act_bar = QHBoxLayout()
        cut_btn = QPushButton("Record Cut")
        cut_btn.clicked.connect(self._on_cut_roll)
        waste_btn = QPushButton("Log Cutting Waste / Damage")
        waste_btn.setVisible(self.actor_ctx.has_permission("inventory.manage_rolls"))
        waste_btn.clicked.connect(self._on_log_waste)
        act_bar.addWidget(cut_btn)
        act_bar.addWidget(waste_btn)

        if self.print_manager is not None:
            label_btn = QPushButton("Print / Preview Roll Tag")
            label_btn.clicked.connect(self._on_print_roll_tag)
            act_bar.addWidget(label_btn)

        act_bar.addStretch(1)
        layout.addLayout(act_bar)

        layout.addWidget(QLabel("Selected Roll Movement Ledger"))
        self.hist_table = QTableWidget(0, 6)
        self.hist_table.setHorizontalHeaderLabels([
            "Timestamp",
            "Type",
            "Delta",
            "Remaining After",
            "Reason",
            "User",
        ])
        self.hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.hist_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.hist_table, 2)

    def refresh(self) -> None:
        sel = self.status_filter.currentText()
        try:
            if sel == "ACTIVE & REMNANT":
                self._rolls_cache = self.inventory_service.list_rolls(self.actor_ctx, include_exhausted=False)
            elif sel == "ALL":
                self._rolls_cache = self.inventory_service.list_rolls(self.actor_ctx, include_exhausted=True)
            else:
                self._rolls_cache = self.inventory_service.list_rolls(
                    self.actor_ctx, status=sel, include_exhausted=True
                )
            self._render_rolls()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Load Fabric Rolls")

    def _render_rolls(self) -> None:
        q = self.search_edit.text().strip().lower()
        rolls = (
            [
                r
                for r in self._rolls_cache
                if q in str(r["roll_code"]).lower()
                or q in str(r["sku"]).lower()
                or q in str(r["name_en"]).lower()
                or q in str(r["mill_lot"]).lower()
            ]
            if q
            else self._rolls_cache
        )
        self.rolls_table.setRowCount(len(rolls))
        for idx, r in enumerate(rolls):
            item = QTableWidgetItem(str(r["roll_code"]))
            item.setData(Qt.ItemDataRole.UserRole, int(r["id"]))
            item.setData(Qt.ItemDataRole.UserRole + 1, r)
            self.rolls_table.setItem(idx, 0, item)
            self.rolls_table.setItem(idx, 1, QTableWidgetItem(str(r["sku"])))
            self.rolls_table.setItem(idx, 2, QTableWidgetItem(str(r["name_en"])))
            self.rolls_table.setItem(idx, 3, QTableWidgetItem(format_qty_milli(int(r["original_length_milli"]))))
            self.rolls_table.setItem(idx, 4, QTableWidgetItem(format_qty_milli(int(r["remaining_length_milli"]))))
            self.rolls_table.setItem(idx, 5, QTableWidgetItem(str(r["unit_code"])))
            self.rolls_table.setItem(idx, 6, QTableWidgetItem(str(r["mill_lot"])))
            self.rolls_table.setItem(idx, 7, QTableWidgetItem(str(r["status"])))
        self._refresh_history()

    def _selected_roll(self) -> dict[str, Any] | None:
        row = self.rolls_table.currentRow()
        if row < 0:
            return None
        item = self.rolls_table.item(row, 0)
        if not item:
            return None
        return item.data(Qt.ItemDataRole.UserRole + 1)

    def _selected_roll_id(self) -> int | None:
        r = self._selected_roll()
        return int(r["id"]) if r else None

    def _refresh_history(self) -> None:
        rid = self._selected_roll_id()
        if rid is None:
            self.hist_table.setRowCount(0)
            return
        moves = self.inventory_service.get_roll_movements(self.actor_ctx, rid)
        self.hist_table.setRowCount(len(moves))
        for idx, m in enumerate(moves):
            self.hist_table.setItem(idx, 0, QTableWidgetItem(str(m["created_at"])[:19]))
            self.hist_table.setItem(idx, 1, QTableWidgetItem(str(m["source_type"])))
            self.hist_table.setItem(idx, 2, QTableWidgetItem(format_qty_milli(int(m["delta_milli"]))))
            self.hist_table.setItem(idx, 3, QTableWidgetItem(format_qty_milli(int(m["remaining_after_milli"]))))
            self.hist_table.setItem(idx, 4, QTableWidgetItem(str(m["reason"])))
            self.hist_table.setItem(idx, 5, QTableWidgetItem(str(m.get("actor_username") or "")))

    def _on_register_roll(self) -> None:
        dlg = RegisterRollDialog(
            inventory_service=self.inventory_service,
            product_service=self.product_service,
            actor_ctx=self.actor_ctx,
            parent=self,
        )
        if dlg.exec():
            self.refresh()

    def _on_cut_roll(self) -> None:
        roll = self._selected_roll()
        if roll is None:
            return
        rem = format_qty_milli(int(roll["remaining_length_milli"]))
        unit = str(roll["unit_code"])
        qty_str, ok = QInputDialog.getText(
            self,
            f"Cut Roll {roll['roll_code']}",
            f"Remaining: {rem} {unit}\nEnter cut length ({unit}):",
        )
        if not ok or not qty_str.strip():
            return
        reason, ok2 = QInputDialog.getText(self, "Cut Reason", "Note / Ref:", text="Manual counter cut")
        if not ok2:
            return
        try:
            new_status = self.inventory_service.cut_roll(
                self.actor_ctx, roll_id=int(roll["id"]), cut_length=qty_str.strip(), reason=reason.strip()
            )
            self.refresh()
            QMessageBox.information(self, "Roll Cut Recorded", f"Roll status is now: {new_status}")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Cut Roll")

    def _on_log_waste(self) -> None:
        roll = self._selected_roll()
        if roll is None:
            return
        dlg = RollWasteDialog(roll=roll, parent=self)
        if not dlg.exec():
            return
        try:
            new_status = self.inventory_service.log_roll_waste(
                self.actor_ctx,
                roll_id=int(roll["id"]),
                waste_length=dlg.qty_edit.text().strip(),
                reason=dlg.reason_edit.text().strip(),
                mark_damaged=dlg.damaged_chk.isChecked(),
            )
            self.refresh()
            QMessageBox.information(self, "Waste Logged", f"Updated roll status: {new_status}")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Roll Waste")

    def _on_print_roll_tag(self) -> None:
        if self.print_manager is None:
            return
        roll = self._selected_roll()
        if roll is None:
            return
        rid = int(roll["id"])
        try:
            _, preview = self.print_manager.preview_document(
                document_type="BARCODE_LABEL",
                source_type="ROLL",
                source_id=rid,
                extra_lines=[
                    ("Roll Code:", str(roll["roll_code"])),
                    ("Remaining:", f"{format_qty_milli(int(roll['remaining_length_milli']))} {roll['unit_code']}"),
                ],
            )
            PrintPreviewDialog(
                preview,
                on_print_callback=lambda: self.print_manager.print_document(
                    self.actor_ctx,
                    document_type="BARCODE_LABEL",
                    source_type="ROLL",
                    source_id=rid,
                    async_dispatch=False,
                ),
                parent=self,
            ).exec()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Roll Label Print")
