"""Product & Variant Catalogue Management Screen (SCR-03)."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.domain.money import format_money_pkr
from app.services.auth_service import AuthService, SecurityContext
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.variant_editor import VariantEditorDialog


class ProductsScreen(QWidget):
    """SCR-03: 12-family category tree sidebar, numeric SKU grid, RBAC cost masking, and quick actions."""

    def __init__(
        self,
        *,
        product_service: ProductService,
        auth_service: AuthService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        on_open_import: Any = None,
        on_open_pricing: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.product_service = product_service
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.on_open_import = on_open_import
        self.on_open_pricing = on_open_pricing
        self._selected_category_id: int | None = None
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        top_bar = QHBoxLayout()
        title = QLabel("Product & Variant Catalogue")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top_bar.addWidget(title)
        top_bar.addStretch(1)

        self.next_code_lbl = QLabel("")
        top_bar.addWidget(self.next_code_lbl)

        self.import_btn = QPushButton("Import / Export (SCR-05)")
        self.import_btn.clicked.connect(lambda: self.on_open_import() if self.on_open_import else None)
        self.import_btn.setVisible(self.actor_ctx.has_permission("products.import"))
        top_bar.addWidget(self.import_btn)

        self.pricing_btn = QPushButton("Pricing & Promos (SCR-06)")
        self.pricing_btn.clicked.connect(lambda: self.on_open_pricing() if self.on_open_pricing else None)
        top_bar.addWidget(self.pricing_btn)
        root.addLayout(top_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left panel: Hierarchical Category Tree
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        cat_hdr = QHBoxLayout()
        cat_hdr.addWidget(QLabel("Categories (12 Families)"))
        add_cat_btn = QPushButton("+ Category")
        add_cat_btn.setVisible(self.actor_ctx.has_permission("products.create"))
        add_cat_btn.clicked.connect(self._on_add_category)
        cat_hdr.addWidget(add_cat_btn)
        left_layout.addLayout(cat_hdr)

        self.cat_tree = QTreeWidget()
        self.cat_tree.setHeaderHidden(True)
        self.cat_tree.currentItemChanged.connect(self._on_category_selected)
        left_layout.addWidget(self.cat_tree)
        splitter.addWidget(left_panel)

        # Right panel: Filters + Variant Grid + Actions
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(6, 0, 0, 0)

        filters = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search by Product Code (1001), Barcode, English or Urdu name...")
        self.search_edit.textChanged.connect(self.refresh_grid)
        filters.addWidget(self.search_edit, 3)

        self.type_filter = QComboBox()
        self.type_filter.addItems(["All Types", "STANDARD", "ROLL_FABRIC", "VIRTUAL_BUNDLE", "PREASSEMBLED_BUNDLE", "SERVICE"])
        self.type_filter.currentIndexChanged.connect(self.refresh_grid)
        filters.addWidget(self.type_filter)

        self.show_inactive_chk = QCheckBox("Archived")
        self.show_inactive_chk.stateChanged.connect(self.refresh_grid)
        filters.addWidget(self.show_inactive_chk)
        right_layout.addLayout(filters)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "Code",
            "Product Name",
            "Attributes",
            "Category",
            "Unit",
            "Retail Price",
            "Wholesale",
            "WAC Cost",
            "Available",
        ])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.doubleClicked.connect(self._on_edit_selected)
        right_layout.addWidget(self.table)

        actions = QHBoxLayout()
        self.new_prod_btn = QPushButton("+ New Product & Variant")
        self.new_prod_btn.setVisible(self.actor_ctx.has_permission("products.create"))
        self.new_prod_btn.clicked.connect(self._on_new_product)
        actions.addWidget(self.new_prod_btn)

        self.add_var_btn = QPushButton("+ Add Sibling Variant")
        self.add_var_btn.setVisible(self.actor_ctx.has_permission("products.create"))
        self.add_var_btn.clicked.connect(self._on_add_sibling_variant)
        actions.addWidget(self.add_var_btn)

        self.edit_btn = QPushButton("Edit Variant / Barcodes")
        self.edit_btn.clicked.connect(self._on_edit_selected)
        actions.addWidget(self.edit_btn)

        self.archive_btn = QPushButton("Archive / Restore")
        self.archive_btn.setVisible(self.actor_ctx.has_permission("products.archive"))
        self.archive_btn.clicked.connect(self._on_toggle_archive)
        actions.addWidget(self.archive_btn)
        actions.addStretch(1)
        right_layout.addLayout(actions)

        splitter.addWidget(right_panel)
        splitter.setSizes([250, 750])
        root.addWidget(splitter)

    def refresh_all(self) -> None:
        self._load_category_tree()
        self.refresh_grid()

    def _load_category_tree(self) -> None:
        self.cat_tree.blockSignals(True)
        self.cat_tree.clear()
        all_item = QTreeWidgetItem(["All Categories"])
        all_item.setData(0, Qt.ItemDataRole.UserRole, None)
        self.cat_tree.addTopLevelItem(all_item)

        cats = self.product_service.list_categories(active_only=True)
        nodes: dict[int, QTreeWidgetItem] = {}
        for cat in cats:
            node = QTreeWidgetItem([str(cat["name"])])
            node.setData(0, Qt.ItemDataRole.UserRole, int(cat["id"]))
            nodes[int(cat["id"])] = node
            pid = cat["parent_id"]
            if pid is None or pid not in nodes:
                self.cat_tree.addTopLevelItem(node)
            else:
                nodes[int(pid)].addChild(node)
        self.cat_tree.setCurrentItem(all_item)
        self.cat_tree.blockSignals(False)

    def _on_category_selected(self, current: QTreeWidgetItem | None, _prev: QTreeWidgetItem | None) -> None:
        self._selected_category_id = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        self.refresh_grid()

    def refresh_grid(self) -> None:
        next_code = self.product_service.get_next_product_code_preview()
        self.next_code_lbl.setText(f"Next Product Code: {next_code}")

        itype = self.type_filter.currentText()
        variants = self.product_service.search_variants(
            self.actor_ctx,
            query=self.search_edit.text(),
            category_id=self._selected_category_id,
            item_type=None if itype == "All Types" else itype,
            include_inactive=self.show_inactive_chk.isChecked(),
        )
        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        show_cost = self.actor_ctx.has_permission("products.view_cost")
        self.table.setColumnHidden(7, not show_cost)

        self.table.setRowCount(len(variants))
        for r_idx, v in enumerate(variants):
            code_item = QTableWidgetItem(str(v["sku"]))
            code_item.setData(Qt.ItemDataRole.UserRole, (int(v["id"]), int(v["product_id"]), bool(v["is_active"])))
            self.table.setItem(r_idx, 0, code_item)
            self.table.setItem(r_idx, 1, QTableWidgetItem(str(v["name_en"])))
            self.table.setItem(r_idx, 2, QTableWidgetItem(str(v["attribute_signature"])))
            self.table.setItem(r_idx, 3, QTableWidgetItem(str(v["category_name"])))
            self.table.setItem(r_idx, 4, QTableWidgetItem(str(v["unit_code"])))
            self.table.setItem(r_idx, 5, QTableWidgetItem(format_money_pkr(int(v["retail_price_paisa"]), symbol=sym, decimals=dec)))
            self.table.setItem(r_idx, 6, QTableWidgetItem(format_money_pkr(int(v["wholesale_price_paisa"]), symbol=sym, decimals=dec)))
            cost_str = format_money_pkr(int(v["wac_cost_paisa"]), symbol=sym, decimals=dec) if v["wac_cost_paisa"] is not None else "Hidden"
            self.table.setItem(r_idx, 7, QTableWidgetItem(cost_str))
            qty = Decimal(int(v["available_milli"])) / Decimal("1000")
            self.table.setItem(r_idx, 8, QTableWidgetItem(str(int(qty)) if qty == int(qty) else f"{qty:.3f}"))

    def _selected_variant_meta(self) -> tuple[int, int, bool] | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _on_add_category(self) -> None:
        name, ok = QInputDialog.getText(self, "New Category", "Category Name (added under currently selected category):")
        if not ok or not name.strip():
            return
        try:
            self.product_service.create_category(
                self.actor_ctx, name=name.strip(), parent_id=self._selected_category_id
            )
            self._load_category_tree()
        except Exception as exc:
            show_error_dialog(self, exc, title="Add Category")

    def _on_new_product(self) -> None:
        dlg = VariantEditorDialog(
            product_service=self.product_service,
            auth_service=self.auth_service,
            settings_service=self.settings_service,
            actor_ctx=self.actor_ctx,
            default_category_id=self._selected_category_id,
            parent=self,
        )
        if dlg.exec():
            self.refresh_all()

    def _on_add_sibling_variant(self) -> None:
        meta = self._selected_variant_meta()
        if meta is None:
            QMessageBox.information(self, "Select Product", "Select an existing variant row first.")
            return
        _, product_id, _ = meta
        dlg = VariantEditorDialog(
            product_service=self.product_service,
            auth_service=self.auth_service,
            settings_service=self.settings_service,
            actor_ctx=self.actor_ctx,
            product_id=product_id,
            parent=self,
        )
        if dlg.exec():
            self.refresh_grid()

    def _on_edit_selected(self) -> None:
        meta = self._selected_variant_meta()
        if meta is None:
            return
        variant_id, _, _ = meta
        dlg = VariantEditorDialog(
            product_service=self.product_service,
            auth_service=self.auth_service,
            settings_service=self.settings_service,
            actor_ctx=self.actor_ctx,
            variant_id=variant_id,
            parent=self,
        )
        if dlg.exec():
            self.refresh_all()

    def _on_toggle_archive(self) -> None:
        meta = self._selected_variant_meta()
        if meta is None:
            return
        variant_id, _, is_active = meta
        try:
            self.product_service.archive_variant(self.actor_ctx, variant_id=variant_id, active=not is_active)
            self.refresh_grid()
        except Exception as exc:
            show_error_dialog(self, exc, title="Archive Variant")
