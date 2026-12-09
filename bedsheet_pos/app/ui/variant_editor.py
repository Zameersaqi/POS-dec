"""Product & Variant Matrix Editor Dialog (SCR-04).

Features:
- Parent Product Details & Retail Classification (Category, Brand, Unit, Tax, Min Price enforcement)
- Variant Identification, Global Sequential SKU (1001+) & Multi-Barcode Alias Manager
- 9-Axis Textile Matrix Attributes (Size, Color, Design Code, Fabric Type, Thread Count, Pieces)
- Batch Matrix Generator (Multi-Size × Multi-Color combinations in 1-click)
- Granular Pricing (Retail, Wholesale, Min Price) & Low-Stock Reorder Alerts
- Manager PIN escalation for SKU / Code overrides with tamper-evident audit logging
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import ValidationError
from app.domain.money import paisa_to_decimal_pkr, pkr_to_paisa
from app.services.auth_service import AuthService, SecurityContext
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog
from app.ui.theme import (
    BG_CANVAS,
    BG_MUTED,
    BG_SURFACE,
    BORDER_COLOR,
    PRIMARY,
    PRIMARY_HOVER,
    PRIMARY_LIGHT,
    TEXT_MAIN,
    TEXT_MUTED,
    card_style,
    danger_button_style,
    input_style,
    primary_button_style,
    secondary_button_style,
)


class _BatchMatrixDialog(QDialog):
    """Quick multi-Size x multi-Color generator for bedsheet sets and textile variants."""

    def __init__(
        self,
        *,
        sizes: list[str],
        colors: list[str],
        default_design: str = "",
        default_fabric: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Batch Variant Matrix Generator (Size × Color)")
        self.setMinimumWidth(540)
        self.combinations: list[dict[str, str]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        hdr = QLabel("Batch Variant Matrix Generator")
        hdr.setStyleSheet("font-size: 16px; font-weight: bold; color: #0f172a;")
        layout.addWidget(hdr)

        info = QLabel(
            "Select multiple Sizes and Colors below to create all SKU combinations at once "
            "using the current Retail / Wholesale / Min pricing."
        )
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        layout.addWidget(info)

        cols = QHBoxLayout()
        # Sizes checklist
        sz_box = QGroupBox("Sizes")
        sz_lay = QVBoxLayout(sz_box)
        self.size_list = QListWidget()
        for s in sizes:
            it = QListWidgetItem(s)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.size_list.addItem(it)
        sz_lay.addWidget(self.size_list)
        self.extra_sizes_edit = QLineEdit()
        self.extra_sizes_edit.setPlaceholderText("Extra sizes (comma-separated)")
        sz_lay.addWidget(self.extra_sizes_edit)
        cols.addWidget(sz_box)

        # Colors checklist
        cl_box = QGroupBox("Colors")
        cl_lay = QVBoxLayout(cl_box)
        self.color_list = QListWidget()
        for c in colors:
            it = QListWidgetItem(c)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.color_list.addItem(it)
        cl_lay.addWidget(self.color_list)
        self.extra_colors_edit = QLineEdit()
        self.extra_colors_edit.setPlaceholderText("Extra colors (comma-separated)")
        cl_lay.addWidget(self.extra_colors_edit)
        cols.addWidget(cl_box)
        layout.addLayout(cols)

        shared_form = QFormLayout()
        self.design_edit = QLineEdit(default_design)
        self.design_edit.setPlaceholderText("Optional Design Code shared across batch")
        self.fabric_edit = QLineEdit(default_fabric)
        self.fabric_edit.setPlaceholderText("Optional Fabric Type shared across batch")
        shared_form.addRow("Shared Design Code:", self.design_edit)
        shared_form.addRow("Shared Fabric Type:", self.fabric_edit)
        layout.addLayout(shared_form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(secondary_button_style())
        cancel_btn.clicked.connect(self.reject)
        gen_btn = QPushButton("Generate Combinations")
        gen_btn.setStyleSheet(primary_button_style())
        gen_btn.setDefault(True)
        gen_btn.clicked.connect(self._on_generate)
        btns.addWidget(cancel_btn)
        btns.addWidget(gen_btn)
        layout.addLayout(btns)

    def _on_generate(self) -> None:
        sel_sizes: list[str] = []
        for i in range(self.size_list.count()):
            it = self.size_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                sel_sizes.append(it.text().strip())
        for tok in self.extra_sizes_edit.text().split(","):
            if tok.strip() and tok.strip() not in sel_sizes:
                sel_sizes.append(tok.strip())

        sel_colors: list[str] = []
        for i in range(self.color_list.count()):
            it = self.color_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                sel_colors.append(it.text().strip())
        for tok in self.extra_colors_edit.text().split(","):
            if tok.strip() and tok.strip() not in sel_colors:
                sel_colors.append(tok.strip())

        if not sel_sizes and not sel_colors:
            QMessageBox.warning(self, "Select Attributes", "Select at least one Size or Color.")
            return

        size_axis = sel_sizes or [""]
        color_axis = sel_colors or [""]
        design = self.design_edit.text().strip()
        fabric = self.fabric_edit.text().strip()

        combos: list[dict[str, str]] = []
        for sz in size_axis:
            for cl in color_axis:
                entry: dict[str, str] = {}
                if sz:
                    entry["SIZE"] = sz
                if cl:
                    entry["COLOR"] = cl
                if design:
                    entry["DESIGN_CODE"] = design
                if fabric:
                    entry["FABRIC_TYPE"] = fabric
                if entry:
                    combos.append(entry)

        if not combos:
            QMessageBox.warning(self, "Empty Batch", "No valid attribute combinations were built.")
            return
        self.combinations = combos
        self.accept()


class VariantEditorDialog(QDialog):
    """SCR-04: Parent product + full variant matrix editor, barcode alias manager, and Owner-only SKU override."""

    def __init__(
        self,
        *,
        product_service: ProductService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        variant_id: int | None = None,
        product_id: int | None = None,
        clone_from_variant_id: int | None = None,
        default_category_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.product_service = product_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.variant_id = variant_id
        self.product_id = product_id
        self.clone_from_variant_id = clone_from_variant_id
        self.default_category_id = default_category_id

        self.created_variant_id: int | None = None
        self.created_sku: str = ""
        self.created_skus: list[str] = []

        self.setMinimumWidth(760)
        self.setMinimumHeight(640)
        self._attr_inputs: dict[str, QComboBox] = {}
        self._attr_values_by_code: dict[str, list[str]] = {}
        self._build_ui()
        self._populate()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(f"QScrollArea {{ border: 1px solid {BORDER_COLOR}; border-radius: 8px; background: {BG_CANVAS}; }}")
        if hasattr(scroll, "viewport") and scroll.viewport() is not None:
            scroll.viewport().setStyleSheet(f"background-color: {BG_CANVAS}; color: {TEXT_MAIN};")
        body = QWidget()
        body.setStyleSheet(f"background-color: {BG_CANVAS}; color: {TEXT_MAIN};")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        # Product Header Group
        self.product_group = QGroupBox("Parent Product Details")
        pform = QFormLayout(self.product_group)
        pform.setSpacing(8)

        self.cat_combo = QComboBox()
        self.cat_combo.currentIndexChanged.connect(self._on_category_changed)
        pform.addRow("Category *", self.cat_combo)

        self.name_en_edit = QLineEdit()
        self.name_en_edit.setPlaceholderText("e.g., Sapphire Luxury 4Pc Satin Bedsheet")
        pform.addRow("Product Name (English) *", self.name_en_edit)

        self.name_urdu_edit = QLineEdit()
        self.name_urdu_edit.setPlaceholderText("اردو نام (اختیاری)")
        self.name_urdu_edit.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        pform.addRow("Product Name (Urdu)", self.name_urdu_edit)

        self.short_name_edit = QLineEdit()
        self.short_name_edit.setPlaceholderText("Optional 28-char thermal receipt label")
        pform.addRow("Thermal Short Name", self.short_name_edit)

        self.brand_combo = QComboBox()
        self.brand_combo.setEditable(True)
        pform.addRow("Brand (type to add)", self.brand_combo)

        self.item_type_combo = QComboBox()
        self.item_type_combo.addItems(
            ["STANDARD", "ROLL_FABRIC", "VIRTUAL_BUNDLE", "PREASSEMBLED_BUNDLE", "SERVICE"]
        )
        pform.addRow("Item Type", self.item_type_combo)

        self.unit_combo = QComboBox()
        pform.addRow("Base Unit", self.unit_combo)

        self.tax_combo = QComboBox()
        pform.addRow("Tax Profile", self.tax_combo)

        self.enforce_min_chk = QCheckBox("Enforce Minimum Selling Price at POS")
        self.enforce_min_chk.setChecked(True)
        pform.addRow("", self.enforce_min_chk)
        layout.addWidget(self.product_group)

        # Variant Identification & Barcode Alias Manager
        code_group = QGroupBox("Variant Identification, Global SKU & Barcodes")
        cform = QFormLayout(code_group)
        cform.setSpacing(8)
        sku_row = QHBoxLayout()
        self.sku_edit = QLineEdit()
        self.sku_edit.setReadOnly(True)
        self.sku_edit.setStyleSheet("font-weight: bold; color: #4f46e5;")
        sku_row.addWidget(self.sku_edit)

        self.override_code_btn = QPushButton("Override Code (Owner PIN)")
        self.override_code_btn.setStyleSheet(secondary_button_style())
        self.override_code_btn.clicked.connect(self._on_override_code)
        self.override_code_btn.setVisible(
            self.variant_id is not None and self.actor_ctx.has_permission("products.edit_code")
        )
        sku_row.addWidget(self.override_code_btn)
        cform.addRow("Product Code (SKU)", sku_row)

        self.mfg_barcode_edit = QLineEdit()
        self.mfg_barcode_edit.setPlaceholderText("Optional manufacturer EAN/Code-128 barcode")
        cform.addRow("Manufacturer Barcode", self.mfg_barcode_edit)

        self.barcode_list = QListWidget()
        self.barcode_list.setMaximumHeight(88)
        self.barcode_list.setStyleSheet(f"border: 1px solid {BORDER_COLOR}; border-radius: 6px; padding: 4px;")
        self.barcode_list.setVisible(self.variant_id is not None)
        cform.addRow("Registered Barcodes", self.barcode_list)

        if self.variant_id is not None and self.actor_ctx.has_permission("products.edit"):
            bc_btns = QHBoxLayout()
            add_bc_btn = QPushButton("+ Add Alias")
            add_bc_btn.setStyleSheet(secondary_button_style())
            add_bc_btn.clicked.connect(self._on_add_barcode_alias)
            primary_bc_btn = QPushButton("Set Primary")
            primary_bc_btn.setStyleSheet(secondary_button_style())
            primary_bc_btn.clicked.connect(self._on_set_primary_barcode)
            del_bc_btn = QPushButton("Remove Alias")
            del_bc_btn.setStyleSheet(danger_button_style())
            del_bc_btn.clicked.connect(self._on_remove_barcode_alias)
            bc_btns.addWidget(add_bc_btn)
            bc_btns.addWidget(primary_bc_btn)
            bc_btns.addWidget(del_bc_btn)
            bc_btns.addStretch(1)
            cform.addRow("", bc_btns)
        layout.addWidget(code_group)

        # Variant Attributes Matrix (9 axes — 2-column grid for compact scanning)
        self.attr_group = QGroupBox("Variant Matrix Attributes (Size, Color, Design Code, Fabric Type, TC, Pieces)")
        attr_outer = QVBoxLayout(self.attr_group)
        attr_outer.setSpacing(8)
        attr_grid = QGridLayout()
        attr_grid.setHorizontalSpacing(14)
        attr_grid.setVerticalSpacing(8)

        attrs = self.product_service.list_attributes()
        for idx, attr in enumerate(attrs):
            code = str(attr["code"])
            vals = [str(v["value"]) for v in attr["values"]]
            self._attr_values_by_code[code] = vals

            combo = QComboBox()
            combo.setEditable(True)
            combo.addItem("")
            for val in vals:
                combo.addItem(val)
            r = idx // 2
            c_base = (idx % 2) * 2
            lbl = QLabel(f"{attr['name']}:")
            lbl.setStyleSheet("font-weight: 500; font-size: 12px;")
            attr_grid.addWidget(lbl, r, c_base)
            attr_grid.addWidget(combo, r, c_base + 1)
            self._attr_inputs[code] = combo
        attr_outer.addLayout(attr_grid)

        if self.variant_id is None and self.actor_ctx.has_permission("products.create"):
            batch_row = QHBoxLayout()
            self.batch_matrix_btn = QPushButton("Batch Add Matrix (Size × Color)...")
            self.batch_matrix_btn.setStyleSheet(secondary_button_style())
            self.batch_matrix_btn.setToolTip("Generate multiple variants at once using Size × Color combinations")
            self.batch_matrix_btn.clicked.connect(self._on_batch_matrix)
            batch_row.addWidget(self.batch_matrix_btn)
            batch_row.addStretch(1)
            attr_outer.addLayout(batch_row)

        layout.addWidget(self.attr_group)

        # Pricing Group (PKR)
        price_group = QGroupBox("Pricing, Reorder Level & Initial Stock (PKR)")
        pr_form = QFormLayout(price_group)
        pr_form.setSpacing(8)
        self.retail_edit = QLineEdit("0")
        self.wholesale_edit = QLineEdit("0")
        self.min_edit = QLineEdit("0")
        self.reorder_edit = QLineEdit("0")
        self.initial_stock_edit = QLineEdit("0")
        self.initial_stock_edit.setPlaceholderText("Opening stock quantity in inventory")
        pr_form.addRow("Retail Price (Rs.) *", self.retail_edit)
        pr_form.addRow("Wholesale Price (Rs.)", self.wholesale_edit)
        pr_form.addRow("Minimum Selling Price (Rs.)", self.min_edit)
        pr_form.addRow("Reorder Alert Level", self.reorder_edit)
        pr_form.addRow("Initial Stock Qty (Opening Inventory)", self.initial_stock_edit)
        layout.addWidget(price_group)

        scroll.setWidget(body)
        root.addWidget(scroll)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(secondary_button_style())
        cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save Product / Variant")
        self.save_btn.setStyleSheet(primary_button_style())
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(self.save_btn)
        root.addLayout(btns)

    def _populate(self) -> None:
        cats = self.product_service.list_categories(active_only=True)
        id_map = {c["id"]: c for c in cats}
        for c in cats:
            if c["parent_id"] and c["parent_id"] in id_map:
                label = f"{id_map[c['parent_id']]['name']}  >  {c['name']}"
            else:
                label = str(c["name"])
            self.cat_combo.addItem(label, c["id"])

        self.brand_combo.addItem("")
        for b in self.product_service.list_brands():
            self.brand_combo.addItem(str(b["name"]))

        for u in self.product_service.list_units():
            self.unit_combo.addItem(f"{u['code']} - {u['name']}", u["code"])

        for tp in self.product_service.list_tax_profiles():
            self.tax_combo.addItem(tp["name"], tp["id"])

        decimals = int(self.settings_service.get("reg.currency_decimals") or 0)

        if self.variant_id is not None:
            self.setWindowTitle("Edit Product, Variant Matrix & Barcodes (SCR-04)")
            v = self.product_service.get_variant(self.actor_ctx, self.variant_id)
            self.product_id = int(v["product_id"])
            self._select_combo_data(self.cat_combo, v["category_id"])
            self.name_en_edit.setText(str(v["name_en"]))
            self.name_urdu_edit.setText(str(v["name_urdu"]))
            self.short_name_edit.setText(str(v["short_name"]))
            self.brand_combo.setCurrentText(str(v.get("brand_name") or ""))
            self.item_type_combo.setCurrentText(str(v["item_type"]))
            self.item_type_combo.setEnabled(False)
            self._select_combo_data(self.unit_combo, v["unit_code"])
            self.unit_combo.setEnabled(False)
            self._select_combo_data(self.tax_combo, v["tax_profile_id"])
            self.enforce_min_chk.setChecked(bool(v["enforce_min_price"]))

            self.sku_edit.setText(str(v["sku"]))
            self.mfg_barcode_edit.setEnabled(False)
            self.mfg_barcode_edit.setPlaceholderText("Use '+ Add Alias' below to register extra barcodes")
            self._refresh_barcodes()

            attr_map = self.product_service.get_variant_attributes(self.actor_ctx, self.variant_id)
            for axis_code, val in attr_map.items():
                combo = self._attr_inputs.get(axis_code)
                if combo is not None:
                    combo.setCurrentText(val)

            self.retail_edit.setText(str(paisa_to_decimal_pkr(int(v["retail_price_paisa"]))))
            self.wholesale_edit.setText(str(paisa_to_decimal_pkr(int(v["wholesale_price_paisa"]))))
            self.min_edit.setText(str(paisa_to_decimal_pkr(int(v["min_price_paisa"]))))
            reorder_dec = Decimal(int(v["reorder_level_milli"])) / Decimal("1000")
            self.reorder_edit.setText(str(int(reorder_dec)) if reorder_dec == int(reorder_dec) else str(reorder_dec))
            self.initial_stock_edit.setEnabled(False)
            self.initial_stock_edit.setText("N/A (Managed via Stocktake/GRN)")

            can_edit_prod = self.actor_ctx.has_permission("products.edit")
            can_edit_price = self.actor_ctx.has_permission("products.edit_price")
            self.name_en_edit.setReadOnly(not can_edit_prod)
            self.name_urdu_edit.setReadOnly(not can_edit_prod)
            self.short_name_edit.setReadOnly(not can_edit_prod)
            self.cat_combo.setEnabled(can_edit_prod)
            self.brand_combo.setEnabled(can_edit_prod)
            self.tax_combo.setEnabled(can_edit_prod)
            self.enforce_min_chk.setEnabled(can_edit_prod)
            for combo in self._attr_inputs.values():
                combo.setEnabled(can_edit_prod)
            self.retail_edit.setReadOnly(not can_edit_price)
            self.wholesale_edit.setReadOnly(not can_edit_price)
            self.min_edit.setReadOnly(not can_edit_price)
            self.reorder_edit.setReadOnly(not can_edit_prod)
            self.save_btn.setEnabled(can_edit_prod or can_edit_price)
        elif self.clone_from_variant_id is not None:
            self.setWindowTitle("Clone Product & Variant Matrix (Fresh SKU)")
            v = self.product_service.get_variant(self.actor_ctx, self.clone_from_variant_id)
            self._select_combo_data(self.cat_combo, v["category_id"])
            self.name_en_edit.setText(f"{v['name_en']} (Copy)")
            self.name_urdu_edit.setText(str(v["name_urdu"]))
            self.short_name_edit.setText(str(v["short_name"]))
            self.brand_combo.setCurrentText(str(v.get("brand_name") or ""))
            self.item_type_combo.setCurrentText(str(v["item_type"]))
            self._select_combo_data(self.unit_combo, v["unit_code"])
            self._select_combo_data(self.tax_combo, v["tax_profile_id"])
            self.enforce_min_chk.setChecked(bool(v["enforce_min_price"]))
            self.sku_edit.setText("(Auto-generated next code, e.g. 1001)")

            attr_map = self.product_service.get_variant_attributes(self.actor_ctx, self.clone_from_variant_id)
            for axis_code, val in attr_map.items():
                combo = self._attr_inputs.get(axis_code)
                if combo is not None:
                    combo.setCurrentText(val)

            self.retail_edit.setText(str(paisa_to_decimal_pkr(int(v["retail_price_paisa"]))))
            self.wholesale_edit.setText(str(paisa_to_decimal_pkr(int(v["wholesale_price_paisa"]))))
            self.min_edit.setText(str(paisa_to_decimal_pkr(int(v["min_price_paisa"]))))
            self.reorder_edit.setText("0")
            self.initial_stock_edit.setText("0")
        elif self.product_id is not None:
            self.setWindowTitle("Add Sibling Variant to Existing Product")
            p = self.product_service.get_product(self.actor_ctx, self.product_id)
            self._select_combo_data(self.cat_combo, p["category_id"])
            self.name_en_edit.setText(str(p["name_en"]))
            self.name_urdu_edit.setText(str(p["name_urdu"]))
            self.short_name_edit.setText(str(p["short_name"]))
            self.brand_combo.setCurrentText(str(p.get("brand_name") or ""))
            self.item_type_combo.setCurrentText(str(p["item_type"]))
            self._select_combo_data(self.unit_combo, p["base_unit_code"])
            self._select_combo_data(self.tax_combo, p["tax_profile_id"])
            self.enforce_min_chk.setChecked(bool(p["enforce_min_price"]))
            self.sku_edit.setText("(Auto-generated next code, e.g. 1001)")

            self.name_en_edit.setReadOnly(True)
            self.name_urdu_edit.setReadOnly(True)
            self.short_name_edit.setReadOnly(True)
            self.cat_combo.setEnabled(False)
            self.brand_combo.setEnabled(False)
            self.item_type_combo.setEnabled(False)
            self.unit_combo.setEnabled(False)
            self.tax_combo.setEnabled(False)
            self.enforce_min_chk.setEnabled(False)

            siblings = self.product_service.list_variants_for_product(self.actor_ctx, self.product_id)
            if siblings:
                last_v = siblings[-1]
                self.retail_edit.setText(str(paisa_to_decimal_pkr(int(last_v["retail_price_paisa"]))))
                self.wholesale_edit.setText(str(paisa_to_decimal_pkr(int(last_v["wholesale_price_paisa"]))))
                self.min_edit.setText(str(paisa_to_decimal_pkr(int(last_v["min_price_paisa"]))))
                reorder_dec = Decimal(int(last_v["reorder_level_milli"])) / Decimal("1000")
                self.reorder_edit.setText(str(int(reorder_dec)) if reorder_dec == int(reorder_dec) else str(reorder_dec))
            self.initial_stock_edit.setText("0")
        else:
            self.setWindowTitle("New Product & Variant Setup")
            self.sku_edit.setText("(Auto-generated next code, e.g. 1001)")
            if self.default_category_id is not None:
                self._select_combo_data(self.cat_combo, self.default_category_id)
            elif self.cat_combo.count() > 0:
                self.cat_combo.setCurrentIndex(0)
            self._select_combo_data(self.unit_combo, "PCS")
            self.initial_stock_edit.setText("0")

    def _select_combo_data(self, combo: QComboBox, target_val: Any) -> None:
        if target_val is None:
            return
        idx = combo.findData(target_val)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _on_category_changed(self) -> None:
        cat_id = self.cat_combo.currentData()
        if cat_id is not None:
            tpl = self.product_service.get_category_pricing_template(self.actor_ctx, int(cat_id))
            if tpl and self.variant_id is None:
                if tpl.get("default_retail_paisa"):
                    self.retail_edit.setText(str(paisa_to_decimal_pkr(int(tpl["default_retail_paisa"]))))
                if tpl.get("default_wholesale_paisa"):
                    self.wholesale_edit.setText(str(paisa_to_decimal_pkr(int(tpl["default_wholesale_paisa"]))))

    def _refresh_barcodes(self) -> None:
        if self.variant_id is None:
            return
        self.barcode_list.clear()
        for b in self.product_service.list_variant_barcodes(self.actor_ctx, self.variant_id):
            tag = "PRIMARY" if b["is_primary"] else b["source"]
            item = QListWidgetItem(f"{b['barcode']}  [{tag}]")
            item.setData(Qt.ItemDataRole.UserRole, int(b["id"]))
            self.barcode_list.addItem(item)

    def _selected_barcode_id(self) -> int | None:
        it = self.barcode_list.currentItem()
        if it is None:
            return None
        bid = it.data(Qt.ItemDataRole.UserRole)
        return int(bid) if bid is not None else None

    def _on_add_barcode_alias(self) -> None:
        if self.variant_id is None:
            return
        code, ok = QInputDialog.getText(self, "Add Barcode Alias", "Scan or type manufacturer barcode:")
        if not ok or not code.strip():
            return
        try:
            self.product_service.add_barcode_alias(
                self.actor_ctx, variant_id=self.variant_id, barcode=code.strip(), source="MANUFACTURER"
            )
            self._refresh_barcodes()
        except Exception as exc:
            show_error_dialog(self, exc, title="Barcode Error")

    def _on_set_primary_barcode(self) -> None:
        if self.variant_id is None:
            return
        bid = self._selected_barcode_id()
        if bid is None:
            QMessageBox.information(self, "Select Barcode", "Select a registered barcode row first.")
            return
        try:
            self.product_service.set_primary_barcode(self.actor_ctx, variant_id=self.variant_id, barcode_id=bid)
            self._refresh_barcodes()
        except Exception as exc:
            show_error_dialog(self, exc, title="Set Primary Barcode")

    def _on_remove_barcode_alias(self) -> None:
        if self.variant_id is None:
            return
        bid = self._selected_barcode_id()
        if bid is None:
            QMessageBox.information(self, "Select Barcode", "Select a registered barcode row first.")
            return
        try:
            self.product_service.remove_barcode_alias(self.actor_ctx, variant_id=self.variant_id, barcode_id=bid)
            self._refresh_barcodes()
        except Exception as exc:
            show_error_dialog(self, exc, title="Remove Barcode")

    def _on_override_code(self) -> None:
        if self.variant_id is None:
            return
        new_code, ok1 = QInputDialog.getText(
            self, "Override Product Code", "Enter new positive integer code:", text=self.sku_edit.text()
        )
        if not ok1 or not new_code.strip():
            return
        reason, ok2 = QInputDialog.getText(self, "Audit Reason", "Reason for overriding Product Code:")
        if not ok2 or not reason.strip():
            return
        dlg = ManagerPinDialog(
            self.auth_service,
            action_label="Override Product Code",
            required_permission="products.edit_code",
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            eff_reason = dlg.reason or reason.strip()
            self.product_service.override_variant_code(
                self.actor_ctx,
                variant_id=self.variant_id,
                new_code=new_code.strip(),
                approver_username=dlg.username_edit.text(),
                approver_pin=dlg.pin_edit.text(),
                reason=eff_reason,
            )
            self.sku_edit.setText(str(int(new_code.strip())))
            self._refresh_barcodes()
            QMessageBox.information(self, "Code Updated", "Product Code override recorded in audit log.")
        except Exception as exc:
            show_error_dialog(self, exc, title="Code Override Error")

    def _collect_attributes(self) -> dict[str, str]:
        attrs: dict[str, str] = {}
        for axis_code, combo in self._attr_inputs.items():
            val = combo.currentText().strip()
            if val:
                attrs[axis_code] = val
        return attrs

    def _parse_pricing_fields(self) -> tuple[int, int, int, int, Decimal]:
        try:
            ret_p = pkr_to_paisa((self.retail_edit.text() or "0").strip())
            wh_p = pkr_to_paisa((self.wholesale_edit.text() or "0").strip())
            min_p = pkr_to_paisa((self.min_edit.text() or "0").strip())
            reo_dec = Decimal((self.reorder_edit.text() or "0").strip())
            init_text = self.initial_stock_edit.text().strip()
            init_stock = Decimal(init_text if init_text and not init_text.startswith("N/A") else "0")
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError("Enter valid numeric amounts for prices, reorder level, and initial stock.") from exc
        if reo_dec < Decimal("0"):
            raise ValidationError("Reorder alert level cannot be negative.")
        if init_stock < Decimal("0"):
            raise ValidationError("Initial stock quantity cannot be negative.")
        reo_milli = int((reo_dec * Decimal("1000")).to_integral_value())
        return ret_p, wh_p, min_p, reo_milli, init_stock

    def _on_batch_matrix(self) -> None:
        if self.variant_id is not None:
            return
        sizes = self._attr_values_by_code.get("SIZE", ["Single", "Double", "Queen", "King"])
        colors = self._attr_values_by_code.get("COLOR", ["White", "Cream", "Maroon", "Navy", "Grey"])
        design_combo = self._attr_inputs.get("DESIGN_CODE")
        fabric_combo = self._attr_inputs.get("FABRIC_TYPE")
        dlg = _BatchMatrixDialog(
            sizes=sizes,
            colors=colors,
            default_design=design_combo.currentText().strip() if design_combo else "",
            default_fabric=fabric_combo.currentText().strip() if fabric_combo else "",
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.combinations:
            return

        try:
            ret_p, wh_p, min_p, reo_milli, init_stock = self._parse_pricing_fields()
            created_skus: list[str] = []
            created_ids: list[int] = []

            target_product_id = self.product_id
            for idx, attr_set in enumerate(dlg.combinations):
                if target_product_id is None and idx == 0:
                    target_product_id, vid, sku = self.product_service.create_product_with_variant(
                        self.actor_ctx,
                        category_id=int(self.cat_combo.currentData()),
                        name_en=self.name_en_edit.text(),
                        name_urdu=self.name_urdu_edit.text(),
                        short_name=self.short_name_edit.text(),
                        brand_name=self.brand_combo.currentText(),
                        item_type=self.item_type_combo.currentText(),
                        base_unit_code=str(self.unit_combo.currentData()),
                        tax_profile_id=self.tax_combo.currentData(),
                        enforce_min_price=self.enforce_min_chk.isChecked(),
                        attributes=attr_set,
                        retail_price_paisa=ret_p,
                        wholesale_price_paisa=wh_p,
                        min_price_paisa=min_p,
                        reorder_level_milli=reo_milli,
                        initial_stock_qty=init_stock,
                    )
                else:
                    assert target_product_id is not None
                    vid, sku = self.product_service.create_variant(
                        self.actor_ctx,
                        product_id=target_product_id,
                        attributes=attr_set,
                        retail_price_paisa=ret_p,
                        wholesale_price_paisa=wh_p,
                        min_price_paisa=min_p,
                        reorder_level_milli=reo_milli,
                        initial_stock_qty=init_stock,
                    )
                created_ids.append(vid)
                created_skus.append(sku)

            self.product_id = target_product_id
            self.created_skus = created_skus
            self.created_variant_id = created_ids[-1] if created_ids else None
            self.created_sku = created_skus[-1] if created_skus else ""
            QMessageBox.information(
                self,
                "Batch Matrix Created",
                f"Created {len(created_skus)} variants (SKUs: {', '.join(created_skus)}).",
            )
            self.accept()
        except Exception as exc:
            show_error_dialog(self, exc, title="Batch Matrix Error")

    def _on_save(self) -> None:
        try:
            ret_p, wh_p, min_p, reo_milli, init_stock = self._parse_pricing_fields()

            if self.variant_id is not None and self.product_id is not None:
                if self.actor_ctx.has_permission("products.edit"):
                    self.product_service.update_product(
                        self.actor_ctx,
                        product_id=self.product_id,
                        name_en=self.name_en_edit.text(),
                        name_urdu=self.name_urdu_edit.text(),
                        short_name=self.short_name_edit.text(),
                        category_id=int(self.cat_combo.currentData()),
                        brand_name=self.brand_combo.currentText(),
                        tax_profile_id=self.tax_combo.currentData(),
                        enforce_min_price=self.enforce_min_chk.isChecked(),
                    )
                    self.product_service.update_variant_attributes(
                        self.actor_ctx,
                        variant_id=self.variant_id,
                        attributes=self._collect_attributes(),
                    )
                if self.actor_ctx.has_permission("products.edit_price"):
                    self.product_service.update_variant_prices(
                        self.actor_ctx,
                        variant_id=self.variant_id,
                        retail_price_paisa=ret_p,
                        wholesale_price_paisa=wh_p,
                        min_price_paisa=min_p,
                        reorder_level_milli=reo_milli,
                    )
                self.created_variant_id = self.variant_id
                self.created_sku = self.sku_edit.text()
            elif self.product_id is not None:
                vid, sku = self.product_service.create_variant(
                    self.actor_ctx,
                    product_id=self.product_id,
                    attributes=self._collect_attributes(),
                    retail_price_paisa=ret_p,
                    wholesale_price_paisa=wh_p,
                    min_price_paisa=min_p,
                    reorder_level_milli=reo_milli,
                    manufacturer_barcode=self.mfg_barcode_edit.text(),
                    initial_stock_qty=init_stock,
                )
                self.created_variant_id = vid
                self.created_sku = sku
            else:
                _, vid, sku = self.product_service.create_product_with_variant(
                    self.actor_ctx,
                    category_id=int(self.cat_combo.currentData()),
                    name_en=self.name_en_edit.text(),
                    name_urdu=self.name_urdu_edit.text(),
                    short_name=self.short_name_edit.text(),
                    brand_name=self.brand_combo.currentText(),
                    item_type=self.item_type_combo.currentText(),
                    base_unit_code=str(self.unit_combo.currentData()),
                    tax_profile_id=self.tax_combo.currentData(),
                    enforce_min_price=self.enforce_min_chk.isChecked(),
                    attributes=self._collect_attributes(),
                    retail_price_paisa=ret_p,
                    wholesale_price_paisa=wh_p,
                    min_price_paisa=min_p,
                    reorder_level_milli=reo_milli,
                    manufacturer_barcode=self.mfg_barcode_edit.text(),
                    initial_stock_qty=init_stock,
                )
                self.created_variant_id = vid
                self.created_sku = sku

            self.accept()
        except Exception as exc:
            show_error_dialog(self, exc, title="Save Product / Variant")
