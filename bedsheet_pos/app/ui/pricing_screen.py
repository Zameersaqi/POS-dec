"""Price Lists, Promotions, Bulk Price Updates & Price History Screen (SCR-06)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QGroupBox,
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
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr, pkr_to_paisa
from app.services.auth_service import SecurityContext
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog


class PricingScreen(QWidget):
    """SCR-06: Price Lists, Date-Bounded Promotions, Bulk % Updates, and Price History."""

    def __init__(
        self,
        *,
        product_service: ProductService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.product_service = product_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self._categories_map: dict[int, str] = {}
        self._brands_map: dict[int, str] = {}
        self._variants_map: dict[int, str] = {}
        self._history_rows: list[dict[str, Any]] = []
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("Pricing, Price Lists, Promotions & Audit History (SCR-06)")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        tabs = QTabWidget()
        tabs.addTab(self._build_price_lists_tab(), "Price Lists & Rules")
        tabs.addTab(self._build_promotions_tab(), "Promotions")
        tabs.addTab(self._build_bulk_and_history_tab(), "Bulk Adjustment & Price History")
        layout.addWidget(tabs)

    def _build_price_lists_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        can_edit_price = self.actor_ctx.has_permission("products.edit_price")

        create_box = QGroupBox("Create Price List")
        form = QHBoxLayout(create_box)
        self.pl_name_edit = QLineEdit()
        self.pl_name_edit.setPlaceholderText("e.g., VIP Wholesale Tier")
        self.pl_prio_spin = QSpinBox()
        self.pl_prio_spin.setRange(1, 999)
        self.pl_prio_spin.setValue(10)
        add_btn = QPushButton("Create Price List")
        add_btn.setEnabled(can_edit_price)
        add_btn.clicked.connect(self._on_create_price_list)
        form.addWidget(QLabel("Name:"))
        form.addWidget(self.pl_name_edit, 1)
        form.addWidget(QLabel("Priority (1=Highest):"))
        form.addWidget(self.pl_prio_spin)
        form.addWidget(add_btn)
        layout.addWidget(create_box)

        item_box = QGroupBox("Assign / Update Variant Rule in Price List")
        iform = QHBoxLayout(item_box)
        self.pl_select = QComboBox()
        self.pl_select.currentIndexChanged.connect(self._refresh_selected_price_list_items)
        self.pl_sku_edit = QLineEdit()
        self.pl_sku_edit.setPlaceholderText("SKU / Barcode (e.g. 1001)")
        self.pl_mode_combo = QComboBox()
        self.pl_mode_combo.addItems(["FIXED", "PERCENT"])
        self.pl_val_edit = QLineEdit("0")
        self.pl_val_edit.setPlaceholderText("Rs. or Discount %")
        set_btn = QPushButton("Save Rule")
        set_btn.setEnabled(can_edit_price)
        set_btn.clicked.connect(self._on_save_price_list_item)
        iform.addWidget(self.pl_select, 2)
        iform.addWidget(self.pl_sku_edit, 1)
        iform.addWidget(self.pl_mode_combo)
        iform.addWidget(self.pl_val_edit, 1)
        iform.addWidget(set_btn)
        layout.addWidget(item_box)

        split = QSplitter(Qt.Orientation.Horizontal)

        left_box = QWidget()
        lv = QVBoxLayout(left_box)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel("Price Lists (Click to inspect rules)"))
        self.pl_table = QTableWidget(0, 3)
        self.pl_table.setHorizontalHeaderLabels(["ID", "Price List Name", "Priority"])
        self.pl_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pl_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        pl_hdr = self.pl_table.horizontalHeader()
        pl_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        pl_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        pl_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.pl_table.itemSelectionChanged.connect(self._on_pl_table_selected)
        lv.addWidget(self.pl_table)
        split.addWidget(left_box)

        right_box = QWidget()
        rv = QVBoxLayout(right_box)
        rv.setContentsMargins(0, 0, 0, 0)
        rule_hdr = QHBoxLayout()
        self.pl_items_title = QLabel("Rules in Selected Price List")
        self.pl_items_title.setStyleSheet("font-weight: 600;")
        rule_hdr.addWidget(self.pl_items_title)
        rule_hdr.addStretch(1)
        del_rule_btn = QPushButton("Remove Selected Rule")
        del_rule_btn.setEnabled(can_edit_price)
        del_rule_btn.clicked.connect(self._on_remove_price_list_item)
        rule_hdr.addWidget(del_rule_btn)
        rv.addLayout(rule_hdr)

        self.pl_items_table = QTableWidget(0, 6)
        self.pl_items_table.setHorizontalHeaderLabels(
            ["SKU", "Product", "Attributes", "Mode", "Rule Value", "Base Retail"]
        )
        self.pl_items_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pl_items_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        pli_hdr = self.pl_items_table.horizontalHeader()
        pli_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        pli_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        pli_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        pli_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        pli_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        pli_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.pl_items_table.itemDoubleClicked.connect(self._on_pl_item_double_clicked)
        rv.addWidget(self.pl_items_table)
        split.addWidget(right_box)

        split.setSizes([340, 660])
        layout.addWidget(split, 1)
        return w

    def _build_promotions_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        can_edit_price = self.actor_ctx.has_permission("products.edit_price")

        box = QGroupBox("Create Date-Bounded Promotion")
        form = QFormLayout(box)
        self.promo_name_edit = QLineEdit()
        self.promo_name_edit.setPlaceholderText("e.g., Winter Lawn Clearance 10%")
        self.promo_scope_combo = QComboBox()
        self.promo_scope_combo.addItems(["ALL", "CATEGORY", "BRAND", "VARIANT"])
        self.promo_scope_combo.currentTextChanged.connect(self._populate_promo_targets)

        self.promo_target_combo = QComboBox()
        self.promo_type_combo = QComboBox()
        self.promo_type_combo.addItems(["PCT", "FIXED"])
        self.promo_val_edit = QLineEdit("10")
        self.promo_days_spin = QSpinBox()
        self.promo_days_spin.setRange(1, 365)
        self.promo_days_spin.setValue(7)
        add_btn = QPushButton("Create & Activate Promotion")
        add_btn.setEnabled(can_edit_price)
        add_btn.clicked.connect(self._on_create_promotion)

        form.addRow("Promotion Name *", self.promo_name_edit)
        form.addRow("Scope", self.promo_scope_combo)
        form.addRow("Target Entity", self.promo_target_combo)
        form.addRow("Discount Type", self.promo_type_combo)
        form.addRow("Discount Value (% or Rs.)", self.promo_val_edit)
        form.addRow("Duration (Days from now)", self.promo_days_spin)
        form.addRow("", add_btn)
        layout.addWidget(box)

        promo_bar = QHBoxLayout()
        promo_bar.addWidget(QLabel("Configured Promotions"))
        promo_bar.addStretch(1)
        self.toggle_promo_btn = QPushButton("Enable / Disable Selected Promotion")
        self.toggle_promo_btn.setEnabled(can_edit_price)
        self.toggle_promo_btn.clicked.connect(self._on_toggle_promotion)
        promo_bar.addWidget(self.toggle_promo_btn)
        layout.addLayout(promo_bar)

        self.promo_table = QTableWidget(0, 8)
        self.promo_table.setHorizontalHeaderLabels(
            ["ID", "Name", "Scope", "Target", "Type", "Value", "Window (UTC)", "Status"]
        )
        self.promo_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.promo_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        pr_hdr = self.promo_table.horizontalHeader()
        pr_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        pr_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        pr_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        pr_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        pr_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        pr_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        pr_hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        pr_hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.promo_table, 1)
        return w

    def _build_bulk_and_history_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        bulk_box = QGroupBox("Bulk Percentage Price Update (Filtered & Min-Price Protected)")
        bform = QHBoxLayout(bulk_box)
        self.bulk_category = QComboBox()
        self.bulk_brand = QComboBox()
        self.bulk_field = QComboBox()
        self.bulk_field.addItems(["retail", "wholesale"])
        self.bulk_pct = QLineEdit("5")
        self.bulk_pct.setMaximumWidth(80)
        bform.addWidget(QLabel("Category:"))
        bform.addWidget(self.bulk_category, 1)
        bform.addWidget(QLabel("Brand:"))
        bform.addWidget(self.bulk_brand, 1)
        bform.addWidget(QLabel("Field:"))
        bform.addWidget(self.bulk_field)
        bform.addWidget(QLabel("% Adjustment (+/-):"))
        bform.addWidget(self.bulk_pct)
        apply_btn = QPushButton("Apply Bulk Update")
        apply_btn.setEnabled(self.actor_ctx.has_permission("products.edit_price"))
        apply_btn.clicked.connect(self._on_bulk_update)
        bform.addWidget(apply_btn)
        layout.addWidget(bulk_box)

        hist_filter = QHBoxLayout()
        hist_filter.addWidget(QLabel("Price Change Audit History"))
        hist_filter.addStretch(1)
        self.hist_search = QLineEdit()
        self.hist_search.setPlaceholderText("Filter history by SKU or Product Name...")
        self.hist_search.textChanged.connect(self._render_history)
        hist_filter.addWidget(self.hist_search, 1)
        layout.addLayout(hist_filter)

        self.hist_table = QTableWidget(0, 6)
        self.hist_table.setHorizontalHeaderLabels(["Timestamp", "SKU", "Product", "Field", "Old Price", "New Price"])
        self.hist_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.hist_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.hist_table, 1)
        return w

    def _populate_lookups(self) -> None:
        cats = self.product_service.list_categories(active_only=True)
        brands = self.product_service.list_brands(active_only=True)
        variants = self.product_service.search_variants(self.actor_ctx, include_inactive=False, limit=1000)

        self._categories_map = {int(c["id"]): str(c["name"]) for c in cats}
        self._brands_map = {int(b["id"]): str(b["name"]) for b in brands}
        self._variants_map = {
            int(v["id"]): f"{v['sku']} — {v['name_en']} ({v['attribute_signature'] or 'Std'})"
            for v in variants
        }

        cur_cat = self.bulk_category.currentData()
        self.bulk_category.blockSignals(True)
        self.bulk_category.clear()
        self.bulk_category.addItem("All Categories", None)
        for c in cats:
            indent = "  " * max(0, int(c["level"]) - 1)
            self.bulk_category.addItem(f"{indent}{c['name']}", int(c["id"]))
        if cur_cat is not None:
            idx = self.bulk_category.findData(cur_cat)
            if idx >= 0:
                self.bulk_category.setCurrentIndex(idx)
        self.bulk_category.blockSignals(False)

        cur_brand = self.bulk_brand.currentData()
        self.bulk_brand.blockSignals(True)
        self.bulk_brand.clear()
        self.bulk_brand.addItem("All Brands", None)
        for b in brands:
            self.bulk_brand.addItem(str(b["name"]), int(b["id"]))
        if cur_brand is not None:
            idx = self.bulk_brand.findData(cur_brand)
            if idx >= 0:
                self.bulk_brand.setCurrentIndex(idx)
        self.bulk_brand.blockSignals(False)

        self._populate_promo_targets()

    def _populate_promo_targets(self) -> None:
        scope = self.promo_scope_combo.currentText()
        self.promo_target_combo.clear()
        if scope == "ALL":
            self.promo_target_combo.addItem("All Active Products", None)
            self.promo_target_combo.setEnabled(False)
        elif scope == "CATEGORY":
            self.promo_target_combo.setEnabled(True)
            for cid, cname in self._categories_map.items():
                self.promo_target_combo.addItem(f"[{cid}] {cname}", cid)
        elif scope == "BRAND":
            self.promo_target_combo.setEnabled(True)
            for bid, bname in self._brands_map.items():
                self.promo_target_combo.addItem(f"[{bid}] {bname}", bid)
        else:
            self.promo_target_combo.setEnabled(True)
            for vid, vlabel in self._variants_map.items():
                self.promo_target_combo.addItem(vlabel, vid)

    def _format_promo_target(self, scope: str, target_id: Any) -> str:
        if scope == "ALL" or target_id is None:
            return "All Store"
        tid = int(target_id)
        if scope == "CATEGORY":
            return self._categories_map.get(tid, f"Category #{tid}")
        if scope == "BRAND":
            return self._brands_map.get(tid, f"Brand #{tid}")
        if scope == "VARIANT":
            return self._variants_map.get(tid, f"Variant #{tid}")
        return f"#{tid}"

    def refresh(self) -> None:
        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        self._populate_lookups()

        cur_pl = self.pl_select.currentData()
        pls = self.product_service.list_price_lists(self.actor_ctx)
        self.pl_select.blockSignals(True)
        self.pl_select.clear()
        self.pl_table.setRowCount(len(pls))
        for idx, pl in enumerate(pls):
            self.pl_select.addItem(f"{pl['name']} (P{pl['priority']})", int(pl["id"]))
            id_item = QTableWidgetItem(str(pl["id"]))
            id_item.setData(Qt.ItemDataRole.UserRole, int(pl["id"]))
            self.pl_table.setItem(idx, 0, id_item)
            self.pl_table.setItem(idx, 1, QTableWidgetItem(str(pl["name"])))
            self.pl_table.setItem(idx, 2, QTableWidgetItem(str(pl["priority"])))
        if cur_pl is not None:
            pidx = self.pl_select.findData(cur_pl)
            if pidx >= 0:
                self.pl_select.setCurrentIndex(pidx)
        self.pl_select.blockSignals(False)
        self._refresh_selected_price_list_items()

        promos = self.product_service.list_promotions(self.actor_ctx, active_only=False)
        self.promo_table.setRowCount(len(promos))
        for idx, pr in enumerate(promos):
            val_str = (
                f"{Decimal(pr['discount_value']) / Decimal('100')}%"
                if pr["discount_type"] == "PCT"
                else format_money_pkr(int(pr["discount_value"]), symbol=sym, decimals=dec)
            )
            pid_item = QTableWidgetItem(str(pr["id"]))
            pid_item.setData(Qt.ItemDataRole.UserRole, int(pr["id"]))
            pid_item.setData(Qt.ItemDataRole.UserRole + 1, bool(int(pr["is_active"])))
            self.promo_table.setItem(idx, 0, pid_item)
            self.promo_table.setItem(idx, 1, QTableWidgetItem(str(pr["name"])))
            self.promo_table.setItem(idx, 2, QTableWidgetItem(str(pr["scope"])))
            self.promo_table.setItem(idx, 3, QTableWidgetItem(self._format_promo_target(str(pr["scope"]), pr["target_id"])))
            self.promo_table.setItem(idx, 4, QTableWidgetItem(str(pr["discount_type"])))
            self.promo_table.setItem(idx, 5, QTableWidgetItem(val_str))
            self.promo_table.setItem(idx, 6, QTableWidgetItem(f"{str(pr['start_at'])[:10]} -> {str(pr['end_at'])[:10]}"))
            self.promo_table.setItem(idx, 7, QTableWidgetItem("ACTIVE" if int(pr["is_active"]) else "INACTIVE"))

        self._history_rows = self.product_service.get_price_history(self.actor_ctx)
        self._render_history()

    def _on_pl_table_selected(self) -> None:
        row = self.pl_table.currentRow()
        if row < 0:
            return
        pl_id = int(self.pl_table.item(row, 0).data(Qt.ItemDataRole.UserRole))
        cidx = self.pl_select.findData(pl_id)
        if cidx >= 0:
            self.pl_select.setCurrentIndex(cidx)

    def _refresh_selected_price_list_items(self) -> None:
        pl_id = self.pl_select.currentData()
        if pl_id is None:
            self.pl_items_title.setText("Rules in Selected Price List")
            self.pl_items_table.setRowCount(0)
            return
        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        items = self.product_service.list_price_list_items(self.actor_ctx, price_list_id=int(pl_id))
        self.pl_items_title.setText(f"Rules in '{self.pl_select.currentText()}' ({len(items)})")
        self.pl_items_table.setRowCount(len(items))
        for idx, it in enumerate(items):
            sku_item = QTableWidgetItem(str(it["sku"]))
            sku_item.setData(Qt.ItemDataRole.UserRole, int(it["variant_id"]))
            sku_item.setData(Qt.ItemDataRole.UserRole + 1, str(it["mode"]))
            sku_item.setData(Qt.ItemDataRole.UserRole + 2, int(it["value"]))
            self.pl_items_table.setItem(idx, 0, sku_item)
            self.pl_items_table.setItem(idx, 1, QTableWidgetItem(str(it["name_en"])))
            self.pl_items_table.setItem(idx, 2, QTableWidgetItem(str(it["attribute_signature"] or "Standard")))
            self.pl_items_table.setItem(idx, 3, QTableWidgetItem(str(it["mode"])))
            val_txt = (
                format_money_pkr(int(it["value"]), symbol=sym, decimals=dec)
                if it["mode"] == "FIXED"
                else f"{Decimal(it['value']) / Decimal('100')}%"
            )
            self.pl_items_table.setItem(idx, 4, QTableWidgetItem(val_txt))
            self.pl_items_table.setItem(
                idx, 5, QTableWidgetItem(format_money_pkr(int(it["retail_price_paisa"]), symbol=sym, decimals=dec))
            )

    def _on_pl_item_double_clicked(self) -> None:
        row = self.pl_items_table.currentRow()
        if row < 0:
            return
        it = self.pl_items_table.item(row, 0)
        self.pl_sku_edit.setText(it.text())
        mode = str(it.data(Qt.ItemDataRole.UserRole + 1))
        raw_val = int(it.data(Qt.ItemDataRole.UserRole + 2))
        self.pl_mode_combo.setCurrentText(mode)
        self.pl_val_edit.setText(str(Decimal(raw_val) / Decimal("100")))
        self.pl_val_edit.setFocus()
        self.pl_val_edit.selectAll()

    def _render_history(self) -> None:
        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        q = self.hist_search.text().strip().lower()
        rows = (
            [r for r in self._history_rows if q in str(r["sku"]).lower() or q in str(r["name_en"]).lower()]
            if q
            else self._history_rows
        )
        self.hist_table.setRowCount(len(rows))
        for idx, h in enumerate(rows):
            self.hist_table.setItem(idx, 0, QTableWidgetItem(str(h["created_at"])[:19]))
            self.hist_table.setItem(idx, 1, QTableWidgetItem(str(h["sku"])))
            self.hist_table.setItem(idx, 2, QTableWidgetItem(str(h["name_en"])))
            self.hist_table.setItem(idx, 3, QTableWidgetItem(str(h["field"])))
            self.hist_table.setItem(
                idx, 4, QTableWidgetItem(format_money_pkr(int(h["old_paisa"]), symbol=sym, decimals=dec))
            )
            self.hist_table.setItem(
                idx, 5, QTableWidgetItem(format_money_pkr(int(h["new_paisa"]), symbol=sym, decimals=dec))
            )

    def _on_create_price_list(self) -> None:
        try:
            self.product_service.create_price_list(
                self.actor_ctx, name=self.pl_name_edit.text(), priority=self.pl_prio_spin.value()
            )
            self.pl_name_edit.clear()
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Price List Error")

    def _on_save_price_list_item(self) -> None:
        pl_id = self.pl_select.currentData()
        if pl_id is None:
            QMessageBox.information(self, "Price List", "Create or select a Price List first.")
            return
        try:
            v = self.product_service.find_by_scan(self.actor_ctx, self.pl_sku_edit.text())
            mode = self.pl_mode_combo.currentText()
            if mode == "FIXED":
                val = pkr_to_paisa(self.pl_val_edit.text())
            else:
                val = int((Decimal(self.pl_val_edit.text().strip()) * Decimal("100")).to_integral_value())
            self.product_service.set_price_list_item(
                self.actor_ctx, price_list_id=int(pl_id), variant_id=int(v["id"]), mode=mode, value=val
            )
            self._refresh_selected_price_list_items()
            QMessageBox.information(self, "Saved", f"Updated price list rule for SKU {v['sku']}.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Save Rule Error")

    def _on_remove_price_list_item(self) -> None:
        pl_id = self.pl_select.currentData()
        row = self.pl_items_table.currentRow()
        if pl_id is None or row < 0:
            return
        vid = int(self.pl_items_table.item(row, 0).data(Qt.ItemDataRole.UserRole))
        sku = self.pl_items_table.item(row, 0).text()
        try:
            self.product_service.remove_price_list_item(
                self.actor_ctx, price_list_id=int(pl_id), variant_id=vid
            )
            self._refresh_selected_price_list_items()
            QMessageBox.information(self, "Rule Removed", f"Removed custom rule for SKU {sku}.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Remove Rule Error")

    def _on_create_promotion(self) -> None:
        try:
            now = datetime.now(timezone.utc)
            end = now + timedelta(days=self.promo_days_spin.value())
            ptype = self.promo_type_combo.currentText()
            if ptype == "FIXED":
                val = pkr_to_paisa(self.promo_val_edit.text())
            else:
                val = int((Decimal(self.promo_val_edit.text().strip()) * Decimal("100")).to_integral_value())
            scope = self.promo_scope_combo.currentText()
            tid = self.promo_target_combo.currentData()
            if scope != "ALL" and tid is None:
                QMessageBox.warning(self, "Target Required", f"Select a {scope} target for this promotion.")
                return
            self.product_service.create_promotion(
                self.actor_ctx,
                name=self.promo_name_edit.text(),
                scope=scope,
                target_id=int(tid) if tid is not None else None,
                discount_type=ptype,
                discount_value=val,
                start_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                end_at=end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            self.promo_name_edit.clear()
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Promotion Error")

    def _on_toggle_promotion(self) -> None:
        row = self.promo_table.currentRow()
        if row < 0:
            return
        item = self.promo_table.item(row, 0)
        promo_id = int(item.data(Qt.ItemDataRole.UserRole))
        currently_active = bool(item.data(Qt.ItemDataRole.UserRole + 1))
        try:
            self.product_service.set_promotion_active(
                self.actor_ctx, promotion_id=promo_id, is_active=not currently_active
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Promotion Toggle Error")

    def _on_bulk_update(self) -> None:
        try:
            cat_id = self.bulk_category.currentData()
            brand_id = self.bulk_brand.currentData()
            count = self.product_service.bulk_adjust_prices(
                self.actor_ctx,
                pct_change=self.bulk_pct.text().strip(),
                category_id=int(cat_id) if cat_id is not None else None,
                brand_id=int(brand_id) if brand_id is not None else None,
                field=self.bulk_field.currentText(),
            )
            self.refresh()
            QMessageBox.information(self, "Bulk Update Complete", f"Updated {count} variant prices.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Bulk Price Update Error")
