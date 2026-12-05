"""Product & Variant Matrix Editor Dialog (SCR-04) with Owner-only code override (PIN)."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import paisa_to_decimal_pkr, pkr_to_paisa
from app.services.auth_service import AuthService, SecurityContext
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.pin_dialog import ManagerPinDialog


class VariantEditorDialog(QDialog):
    """SCR-04: Parent product + variant editor, barcode alias manager, and Owner-only SKU override."""

    def __init__(
        self,
        *,
        product_service: ProductService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        variant_id: int | None = None,
        product_id: int | None = None,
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
        self.default_category_id = default_category_id
        self.created_variant_id: int | None = None
        self.created_sku: str = ""

        self.setMinimumWidth(680)
        self.setMinimumHeight(560)
        self._attr_inputs: dict[str, QComboBox] = {}
        self._build_ui()
        self._populate()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)

        # Product Header Group
        self.product_group = QGroupBox("Parent Product Details")
        pform = QFormLayout(self.product_group)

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

        # Variant Identification & Global Sequence
        code_group = QGroupBox("Variant Identification & Global Product Code")
        cform = QFormLayout(code_group)
        sku_row = QHBoxLayout()
        self.sku_edit = QLineEdit()
        self.sku_edit.setReadOnly(True)
        sku_row.addWidget(self.sku_edit)
        self.override_code_btn = QPushButton("Override Code (Owner PIN)")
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
        self.barcode_list.setMaximumHeight(75)
        self.barcode_list.setVisible(self.variant_id is not None)
        cform.addRow("Registered Barcodes", self.barcode_list)
        if self.variant_id is not None and self.actor_ctx.has_permission("products.edit"):
            add_bc_btn = QPushButton("+ Add Barcode Alias")
            add_bc_btn.clicked.connect(self._on_add_barcode_alias)
            cform.addRow("", add_bc_btn)
        layout.addWidget(code_group)

        # Variant Attributes (9 axes)
        self.attr_group = QGroupBox("Variant Attributes (Color / Size / Design / Fabric / TC / Pieces)")
        aform = QFormLayout(self.attr_group)
        for attr in self.product_service.list_attributes():
            combo = QComboBox()
            combo.setEditable(True)
            combo.addItem("")
            for val in attr["values"]:
                combo.addItem(str(val["value"]))
            aform.addRow(str(attr["name"]), combo)
            self._attr_inputs[str(attr["code"])] = combo
        layout.addWidget(self.attr_group)

        # Pricing Group (PKR)
        price_group = QGroupBox("Pricing & Reorder Level (PKR)")
        pr_form = QFormLayout(price_group)
        self.retail_edit = QLineEdit("0")
        self.wholesale_edit = QLineEdit("0")
        self.min_edit = QLineEdit("0")
        self.reorder_edit = QLineEdit("0")
        pr_form.addRow("Retail Price (Rs.)", self.retail_edit)
        pr_form.addRow("Wholesale Price (Rs.)", self.wholesale_edit)
        pr_form.addRow("Minimum Selling Price (Rs.)", self.min_edit)
        pr_form.addRow("Reorder Alert Level", self.reorder_edit)
        layout.addWidget(price_group)

        scroll.setWidget(body)
        root.addWidget(scroll)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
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

        if self.variant_id is not None:
            self.setWindowTitle("Edit Variant & Barcodes (SCR-04)")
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
            self.attr_group.setEnabled(False)
            self._refresh_barcodes()

            decimals = int(self.settings_service.get("reg.currency_decimals") or 0)
            self.retail_edit.setText(self._fmt_edit_pkr(int(v["retail_price_paisa"]), decimals))
            self.wholesale_edit.setText(self._fmt_edit_pkr(int(v["wholesale_price_paisa"]), decimals))
            self.min_edit.setText(self._fmt_edit_pkr(int(v["min_price_paisa"]), decimals))
            self.reorder_edit.setText(str(Decimal(int(v["reorder_level_milli"])) / Decimal("1000")))

        elif self.product_id is not None:
            self.setWindowTitle("Add New Variant to Product (SCR-04)")
            with self.product_service.db.read_only() as conn:
                p = self.product_service.repo.get_product(conn, self.product_id)
            if p:
                self._select_combo_data(self.cat_combo, p["category_id"])
                self.name_en_edit.setText(str(p["name_en"]))
                self.product_group.setEnabled(False)
            next_code = self.product_service.get_next_product_code_preview()
            self.sku_edit.setText(f"Auto-assigned on save (Next: {next_code})")
        else:
            self.setWindowTitle("New Product & Variant (SCR-04)")
            if self.default_category_id is not None:
                self._select_combo_data(self.cat_combo, self.default_category_id)
            next_code = self.product_service.get_next_product_code_preview()
            self.sku_edit.setText(f"Auto-assigned on save (Next: {next_code})")

    @staticmethod
    def _fmt_edit_pkr(paisa: int, decimals: int) -> str:
        val = paisa_to_decimal_pkr(paisa)
        return str(int(val)) if decimals == 0 and val == int(val) else str(val)

    @staticmethod
    def _select_combo_data(combo: QComboBox, target: Any) -> None:
        idx = combo.findData(target)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _on_category_changed(self) -> None:
        if self.variant_id is not None or self.product_id is not None:
            return
        cat_id = self.cat_combo.currentData()
        if cat_id is None:
            return
        tpl = self.product_service.default_template_for_category(int(cat_id))
        self.item_type_combo.setCurrentText(str(tpl["item_type"]))
        self._select_combo_data(self.unit_combo, tpl["unit_code"])

    def _refresh_barcodes(self) -> None:
        if self.variant_id is None:
            return
        self.barcode_list.clear()
        with self.product_service.db.read_only() as conn:
            for b in self.product_service.repo.list_barcodes_for_variant(conn, self.variant_id):
                tag = "PRIMARY" if b["is_primary"] else b["source"]
                self.barcode_list.addItem(f"{b['barcode']}  [{tag}]")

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
        dlg = ManagerPinDialog(action_label="Override Product Code", parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.product_service.override_variant_code(
                self.actor_ctx,
                variant_id=self.variant_id,
                new_code=new_code.strip(),
                approver_username=dlg.username,
                approver_pin=dlg.pin,
                reason=reason.strip(),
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

    def _on_save(self) -> None:
        try:
            ret_p = pkr_to_paisa(self.retail_edit.text() or "0")
            wh_p = pkr_to_paisa(self.wholesale_edit.text() or "0")
            min_p = pkr_to_paisa(self.min_edit.text() or "0")
            reo_milli = int((Decimal((self.reorder_edit.text() or "0").strip()) * Decimal("1000")))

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
                )
                self.created_variant_id = vid
                self.created_sku = sku

            self.accept()
        except Exception as exc:
            show_error_dialog(self, exc, title="Save Product / Variant")
