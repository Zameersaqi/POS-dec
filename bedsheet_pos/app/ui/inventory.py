"""Inventory Balances, Adjustments, Bundles & Unit Conversions Screen (SCR-08)."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.quantity import factor_to_micro, format_qty_milli
from app.services.auth_service import SecurityContext
from app.services.inventory_service import InventoryService
from app.services.product_service import ProductService
from app.ui.error_dialog import show_error_dialog


class LocationTransferDialog(QDialog):
    """Bidirectional stock location transfer dialog (SELLABLE <-> QUARANTINE)."""

    def __init__(self, *, prefill_sku: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Transfer Stock Between Locations")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.sku_edit = QLineEdit(prefill_sku)
        self.sku_edit.setPlaceholderText("Product Code / SKU or Barcode")
        form.addRow("SKU / Barcode *:", self.sku_edit)

        self.direction_combo = QComboBox()
        self.direction_combo.addItem("SELLABLE -> QUARANTINE (Move Damaged/Hold)", ("SELLABLE", "QUARANTINE"))
        self.direction_combo.addItem("QUARANTINE -> SELLABLE (Restore to Counter)", ("QUARANTINE", "SELLABLE"))
        form.addRow("Direction:", self.direction_combo)

        self.qty_edit = QLineEdit("1")
        form.addRow("Transfer Qty *:", self.qty_edit)

        self.reason_edit = QLineEdit("Manual location transfer")
        form.addRow("Reason *:", self.reason_edit)
        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Transfer Stock")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_ok)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)

    def _on_ok(self) -> None:
        if not self.sku_edit.text().strip() or not self.qty_edit.text().strip():
            QMessageBox.warning(self, "Missing Input", "Enter SKU and Transfer Qty.")
            return
        self.accept()


class InventoryScreen(QWidget):
    """SCR-08: Stock balances, adjustments, location transfers, bundle assembly, and explicit unit conversions."""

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
        self._moves_cache: list[dict[str, Any]] = []
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("Inventory, Stock Movements, Bundles & Conversions (SCR-08)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        tabs = QTabWidget()
        tabs.addTab(self._build_balances_tab(), "Stock Balances & Adjustments")
        tabs.addTab(self._build_bundles_tab(), "Bundles & Pre-Packing")
        tabs.addTab(self._build_movements_conversions_tab(), "Ledger & Unit Conversions")
        layout.addWidget(tabs)

    def _build_balances_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by Product Code (SKU) or Name...")
        self.search_edit.textChanged.connect(self.refresh_balances)
        top.addWidget(self.search_edit, 3)

        self.loc_filter = QComboBox()
        self.loc_filter.addItems(["ALL", "SELLABLE", "QUARANTINE"])
        self.loc_filter.currentIndexChanged.connect(self.refresh_balances)
        top.addWidget(self.loc_filter)

        adj_btn = QPushButton("Stock Adjustment (+/-)")
        adj_btn.setVisible(self.actor_ctx.has_permission("inventory.adjust"))
        adj_btn.clicked.connect(self._on_adjust_stock)
        top.addWidget(adj_btn)

        xfer_btn = QPushButton("Transfer Location")
        xfer_btn.setVisible(self.actor_ctx.has_permission("inventory.adjust"))
        xfer_btn.clicked.connect(self._on_transfer_location)
        top.addWidget(xfer_btn)

        rec_btn = QPushButton("Reconcile Ledger")
        rec_btn.clicked.connect(self._on_reconcile)
        top.addWidget(rec_btn)
        layout.addLayout(top)

        self.bal_table = QTableWidget(0, 8)
        self.bal_table.setHorizontalHeaderLabels([
            "Code",
            "Product",
            "Attributes",
            "Location",
            "On Hand",
            "Reserved",
            "Available",
            "Unit",
        ])
        self.bal_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bal_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        bh = self.bal_table.horizontalHeader()
        for col in (0, 2, 3, 4, 5, 6, 7):
            bh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        bh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        if self.actor_ctx.has_permission("inventory.adjust"):
            self.bal_table.itemDoubleClicked.connect(lambda _it: self._on_adjust_stock())
        layout.addWidget(self.bal_table)
        return w

    def _build_bundles_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        sel_bar = QHBoxLayout()
        sel_bar.addWidget(QLabel("Bundle Variant:"))
        self.bundle_combo = QComboBox()
        self.bundle_combo.currentIndexChanged.connect(self._refresh_bundle_recipe)
        sel_bar.addWidget(self.bundle_combo, 2)

        add_comp_btn = QPushButton("+ Add/Replace Component")
        add_comp_btn.setVisible(self.actor_ctx.has_permission("products.edit"))
        add_comp_btn.clicked.connect(self._on_add_bundle_component)
        sel_bar.addWidget(add_comp_btn)

        rem_comp_btn = QPushButton("Remove Selected Component")
        rem_comp_btn.setVisible(self.actor_ctx.has_permission("products.edit"))
        rem_comp_btn.clicked.connect(self._on_remove_bundle_component)
        sel_bar.addWidget(rem_comp_btn)

        asm_btn = QPushButton("Assemble Bundles")
        asm_btn.setVisible(self.actor_ctx.has_permission("inventory.adjust"))
        asm_btn.clicked.connect(self._on_assemble_bundle)
        sel_bar.addWidget(asm_btn)
        layout.addLayout(sel_bar)

        self.bundle_table = QTableWidget(0, 5)
        self.bundle_table.setHorizontalHeaderLabels([
            "Component SKU",
            "Component Product",
            "Qty / Bundle",
            "Unit",
            "Available Sellable",
        ])
        self.bundle_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bundle_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        buh = self.bundle_table.horizontalHeader()
        for col in (0, 2, 3, 4):
            buh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        buh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.bundle_table)
        return w

    def _build_movements_conversions_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        conv_box = QGroupBox("Explicit Unit Conversions (e.g. GAZ -> MTR = 0.9144)")
        cform = QHBoxLayout(conv_box)
        self.from_unit = QComboBox()
        self.to_unit = QComboBox()
        for code in ("GAZ", "MTR", "YRD", "KG", "GM"):
            self.from_unit.addItem(code)
            self.to_unit.addItem(code)
        self.to_unit.setCurrentText("MTR")
        self.factor_edit = QLineEdit("0.9144")
        save_conv_btn = QPushButton("Save Conversion")
        save_conv_btn.setVisible(self.actor_ctx.has_permission("inventory.adjust"))
        save_conv_btn.clicked.connect(self._on_save_conversion)
        cform.addWidget(QLabel("1"))
        cform.addWidget(self.from_unit)
        cform.addWidget(QLabel("="))
        cform.addWidget(self.factor_edit)
        cform.addWidget(self.to_unit)
        cform.addWidget(save_conv_btn)
        cform.addStretch(1)
        layout.addWidget(conv_box)

        self.conv_table = QTableWidget(0, 4)
        self.conv_table.setMaximumHeight(140)
        self.conv_table.setHorizontalHeaderLabels(["From Unit", "To Unit", "Factor", "Scope"])
        self.conv_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.conv_table)

        m_hdr = QHBoxLayout()
        m_hdr.addWidget(QLabel("Append-Only Stock Movements Ledger"))
        m_hdr.addStretch(1)
        self.move_search = QLineEdit()
        self.move_search.setPlaceholderText("Filter movements by SKU, Product, Location, or Source...")
        self.move_search.textChanged.connect(self._render_movements)
        m_hdr.addWidget(self.move_search, 1)
        layout.addLayout(m_hdr)

        self.move_table = QTableWidget(0, 7)
        self.move_table.setHorizontalHeaderLabels([
            "Timestamp",
            "SKU",
            "Product",
            "Location",
            "In Qty",
            "Out Qty",
            "Source",
        ])
        self.move_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.move_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        mh = self.move_table.horizontalHeader()
        for col in (0, 1, 3, 4, 5, 6):
            mh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        mh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.move_table)
        return w

    def refresh(self) -> None:
        self.refresh_balances()
        self._refresh_bundle_list()
        self._refresh_movements_and_conversions()

    def _selected_balance_sku(self) -> str:
        row = self.bal_table.currentRow()
        if row < 0:
            return ""
        item = self.bal_table.item(row, 0)
        return item.text().strip() if item else ""

    def refresh_balances(self) -> None:
        loc = self.loc_filter.currentText()
        rows = self.inventory_service.get_stock_balances(
            self.actor_ctx,
            query=self.search_edit.text(),
            location_code=None if loc == "ALL" else loc,
        )
        self.bal_table.setRowCount(len(rows))
        for idx, r in enumerate(rows):
            self.bal_table.setItem(idx, 0, QTableWidgetItem(str(r["sku"])))
            self.bal_table.setItem(idx, 1, QTableWidgetItem(str(r["name_en"])))
            self.bal_table.setItem(idx, 2, QTableWidgetItem(str(r["attribute_signature"])))
            self.bal_table.setItem(idx, 3, QTableWidgetItem(str(r["location_code"])))
            dp = int(r["decimal_places"])
            cont = bool(r["is_continuous"])
            self.bal_table.setItem(idx, 4, QTableWidgetItem(format_qty_milli(int(r["on_hand_milli"]), decimal_places=dp, is_continuous=cont)))
            self.bal_table.setItem(idx, 5, QTableWidgetItem(format_qty_milli(int(r["reserved_milli"]), decimal_places=dp, is_continuous=cont)))
            self.bal_table.setItem(idx, 6, QTableWidgetItem(format_qty_milli(int(r["available_milli"]), decimal_places=dp, is_continuous=cont)))
            self.bal_table.setItem(idx, 7, QTableWidgetItem(str(r["unit_code"])))

    def _refresh_bundle_list(self) -> None:
        cur_bid = self.bundle_combo.currentData()
        self.bundle_combo.blockSignals(True)
        self.bundle_combo.clear()
        v_list = self.product_service.search_variants(self.actor_ctx, item_type="VIRTUAL_BUNDLE")
        p_list = self.product_service.search_variants(self.actor_ctx, item_type="PREASSEMBLED_BUNDLE")
        for b in v_list + p_list:
            self.bundle_combo.addItem(f"{b['sku']} — {b['name_en']} [{b['item_type']}]", int(b["id"]))
        if cur_bid is not None:
            idx = self.bundle_combo.findData(cur_bid)
            if idx >= 0:
                self.bundle_combo.setCurrentIndex(idx)
        self.bundle_combo.blockSignals(False)
        self._refresh_bundle_recipe()

    def _refresh_bundle_recipe(self) -> None:
        bid = self.bundle_combo.currentData()
        if bid is None:
            self.bundle_table.setRowCount(0)
            return
        comps = self.inventory_service.get_bundle_recipe(self.actor_ctx, int(bid))
        self.bundle_table.setRowCount(len(comps))
        for idx, c in enumerate(comps):
            citem = QTableWidgetItem(str(c["component_sku"]))
            citem.setData(Qt.ItemDataRole.UserRole, int(c["component_variant_id"]))
            self.bundle_table.setItem(idx, 0, citem)
            self.bundle_table.setItem(idx, 1, QTableWidgetItem(str(c["component_name"])))
            self.bundle_table.setItem(idx, 2, QTableWidgetItem(format_qty_milli(int(c["qty_milli"]))))
            self.bundle_table.setItem(idx, 3, QTableWidgetItem(str(c["component_unit_code"])))
            self.bundle_table.setItem(idx, 4, QTableWidgetItem(format_qty_milli(int(c["available_milli"]))))

    def _refresh_movements_and_conversions(self) -> None:
        convs = self.inventory_service.list_unit_conversions(self.actor_ctx)
        self.conv_table.setRowCount(len(convs))
        for idx, c in enumerate(convs):
            self.conv_table.setItem(idx, 0, QTableWidgetItem(str(c["from_code"])))
            self.conv_table.setItem(idx, 1, QTableWidgetItem(str(c["to_code"])))
            self.conv_table.setItem(idx, 2, QTableWidgetItem(f"{int(c['factor_micro']) / 1_000_000:.6f}".rstrip("0").rstrip(".")))
            self.conv_table.setItem(idx, 3, QTableWidgetItem(str(c.get("product_name") or "Global")))

        self._moves_cache = self.inventory_service.get_stock_movements(self.actor_ctx)
        self._render_movements()

    def _render_movements(self) -> None:
        q = self.move_search.text().strip().lower()
        moves = (
            [
                m
                for m in self._moves_cache
                if q in str(m["sku"]).lower()
                or q in str(m["name_en"]).lower()
                or q in str(m["location_code"]).lower()
                or q in str(m["source_type"]).lower()
            ]
            if q
            else self._moves_cache
        )
        self.move_table.setRowCount(len(moves))
        for idx, m in enumerate(moves):
            self.move_table.setItem(idx, 0, QTableWidgetItem(str(m["created_at"])[:19]))
            self.move_table.setItem(idx, 1, QTableWidgetItem(str(m["sku"])))
            self.move_table.setItem(idx, 2, QTableWidgetItem(str(m["name_en"])))
            self.move_table.setItem(idx, 3, QTableWidgetItem(str(m["location_code"])))
            self.move_table.setItem(idx, 4, QTableWidgetItem(format_qty_milli(int(m["base_qty_in_milli"]))))
            self.move_table.setItem(idx, 5, QTableWidgetItem(format_qty_milli(int(m["base_qty_out_milli"]))))
            self.move_table.setItem(idx, 6, QTableWidgetItem(str(m["source_type"])))

    def _on_adjust_stock(self) -> None:
        default_sku = self._selected_balance_sku()
        sku, ok1 = QInputDialog.getText(self, "Stock Adjustment", "Product Code / SKU:", text=default_sku)
        if not ok1 or not sku.strip():
            return
        delta, ok2 = QInputDialog.getText(self, "Adjustment Delta", "Signed quantity (+10 or -2):")
        if not ok2 or not delta.strip():
            return
        reason, ok3 = QInputDialog.getText(self, "Reason", "Mandatory adjustment reason:")
        if not ok3 or not reason.strip():
            return
        try:
            v = self.product_service.find_by_scan(self.actor_ctx, sku.strip())
            self.inventory_service.adjust_stock(
                self.actor_ctx, variant_id=int(v["id"]), delta_qty=delta.strip(), reason=reason.strip()
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Stock Adjustment")

    def _on_transfer_location(self) -> None:
        dlg = LocationTransferDialog(prefill_sku=self._selected_balance_sku(), parent=self)
        if not dlg.exec():
            return
        from_loc, to_loc = dlg.direction_combo.currentData()
        try:
            v = self.product_service.find_by_scan(self.actor_ctx, dlg.sku_edit.text().strip())
            self.inventory_service.transfer_location(
                self.actor_ctx,
                variant_id=int(v["id"]),
                qty=dlg.qty_edit.text().strip(),
                from_location_code=from_loc,
                to_location_code=to_loc,
                reason=dlg.reason_edit.text().strip() or "Manual location transfer",
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Transfer Stock")

    def _on_reconcile(self) -> None:
        try:
            mismatches = self.inventory_service.reconcile_balances(self.actor_ctx, fix_drift=False)
            if not mismatches:
                QMessageBox.information(self, "Ledger Verified", "All stock_balances match stock_movements 100%.")
            else:
                QMessageBox.warning(self, "Ledger Drift Detected", f"Found {len(mismatches)} mismatched balances.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Reconcile")

    def _on_add_bundle_component(self) -> None:
        bid = self.bundle_combo.currentData()
        if bid is None:
            return
        sku, ok1 = QInputDialog.getText(self, "Component SKU", "Enter Component SKU to include in bundle:")
        if not ok1 or not sku.strip():
            return
        qty, ok2 = QInputDialog.getText(self, "Component Qty", "Quantity per bundle:", text="1")
        if not ok2 or not qty.strip():
            return
        try:
            cv = self.product_service.find_by_scan(self.actor_ctx, sku.strip())
            existing = self.inventory_service.get_bundle_recipe(self.actor_ctx, int(bid))
            pairs = [
                (int(c["component_variant_id"]), str(int(c["qty_milli"]) / 1000))
                for c in existing
                if int(c["component_variant_id"]) != int(cv["id"])
            ]
            pairs.append((int(cv["id"]), qty.strip()))
            self.inventory_service.set_bundle_recipe(self.actor_ctx, bundle_variant_id=int(bid), components=pairs)
            self._refresh_bundle_recipe()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Bundle Recipe")

    def _on_remove_bundle_component(self) -> None:
        bid = self.bundle_combo.currentData()
        row = self.bundle_table.currentRow()
        if bid is None or row < 0:
            return
        comp_vid = int(self.bundle_table.item(row, 0).data(Qt.ItemDataRole.UserRole))
        try:
            existing = self.inventory_service.get_bundle_recipe(self.actor_ctx, int(bid))
            pairs = [
                (int(c["component_variant_id"]), str(int(c["qty_milli"]) / 1000))
                for c in existing
                if int(c["component_variant_id"]) != comp_vid
            ]
            self.inventory_service.set_bundle_recipe(self.actor_ctx, bundle_variant_id=int(bid), components=pairs)
            self._refresh_bundle_recipe()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Remove Bundle Component")

    def _on_assemble_bundle(self) -> None:
        bid = self.bundle_combo.currentData()
        if bid is None:
            return
        qty, ok = QInputDialog.getText(self, "Assemble Bundles", "Whole number of bundles to assemble:", text="1")
        if not ok or not qty.strip():
            return
        try:
            self.inventory_service.assemble_bundle(self.actor_ctx, bundle_variant_id=int(bid), qty=qty.strip())
            self.refresh()
            QMessageBox.information(self, "Assembled", "Bundle assembly posted cleanly.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Assemble Bundle")

    def _on_save_conversion(self) -> None:
        try:
            factor_to_micro(self.factor_edit.text().strip())
            self.inventory_service.register_unit_conversion(
                self.actor_ctx,
                from_unit_code=self.from_unit.currentText(),
                to_unit_code=self.to_unit.currentText(),
                factor=self.factor_edit.text().strip(),
            )
            self._refresh_movements_and_conversions()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Unit Conversion")
