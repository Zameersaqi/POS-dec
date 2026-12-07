"""Product & Variant Catalogue Management Screen (SCR-03).

Features:
- Dual View System: Modern Visual Product Cards Grid + High-Density Detailed Table
- Category Tree (12 Retail Families + Subcategory CRUD)
- Drag-and-Drop / Keyboard Row Reordering (persisted sort_order)
- Quick Rename (F2), 1-Click Duplicate (Ctrl+D), Bulk % Pricing (Ctrl+B)
- Safe Delete vs Immutable Archive / Restore Protection
- Purposeful non-blocking toast notifications and high-contrast retail badges
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QColor, QDropEvent, QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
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
from app.ui.animations import show_toast
from app.ui.error_dialog import show_error_dialog
from app.ui.theme import (
    BG_CANVAS,
    BG_MUTED,
    BG_SUBTLE,
    BG_SURFACE,
    BORDER_COLOR,
    BORDER_FOCUS,
    DANGER,
    DANGER_LIGHT,
    DANGER_TEXT,
    PRIMARY,
    PRIMARY_HOVER,
    PRIMARY_LIGHT,
    SUCCESS,
    SUCCESS_LIGHT,
    SUCCESS_TEXT,
    TEXT_MAIN,
    TEXT_MUTED,
    TEXT_SECONDARY,
    WARNING,
    WARNING_LIGHT,
    WARNING_TEXT,
    badge_html,
    card_style,
    danger_button_style,
    input_style,
    primary_button_style,
    secondary_button_style,
    table_style,
)
from app.ui.variant_editor import VariantEditorDialog


# =============================================================================
# Modern Visual Product Card Component
# =============================================================================
class ProductCardWidget(QFrame):
    """Modern elevated product card for high-visual retail browsing."""

    clicked = Signal(dict)
    double_clicked = Signal(dict)

    def __init__(
        self,
        meta: dict[str, Any],
        *,
        sym: str,
        dec: int,
        show_cost: bool,
        on_edit: Callable[[dict[str, Any]], None],
        on_add_variant: Callable[[dict[str, Any]], None],
        on_duplicate: Callable[[dict[str, Any]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.meta = meta
        self._is_selected = False
        self.on_edit = on_edit
        self.on_add_variant = on_add_variant
        self.on_duplicate = on_duplicate

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(250, 190)
        self.setMaximumHeight(230)
        self._apply_border()

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        # Header Row: SKU Badge + Category Pill
        hdr = QHBoxLayout()
        sku_lbl = QLabel(f"#{meta['sku']}")
        sku_lbl.setStyleSheet(
            f"background-color: {PRIMARY_LIGHT}; color: {PRIMARY}; font-weight: bold; "
            f"border-radius: 4px; padding: 2px 6px; font-size: 11px;"
        )
        hdr.addWidget(sku_lbl)

        cat_lbl = QLabel(meta.get("category_name", "General"))
        cat_lbl.setStyleSheet(
            f"background-color: {BG_MUTED}; color: {TEXT_MUTED}; font-weight: 500; "
            f"border-radius: 4px; padding: 2px 6px; font-size: 11px;"
        )
        hdr.addWidget(cat_lbl)
        hdr.addStretch(1)

        unit_lbl = QLabel(meta.get("unit_code", "Pcs"))
        unit_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; font-weight: 600;")
        hdr.addWidget(unit_lbl)
        root.addLayout(hdr)

        # Product Title (English + optional Urdu)
        name_en = meta.get("name_en", "")
        if not meta.get("is_active", True):
            name_en = f"[ARCHIVED] {name_en}"
        title_lbl = QLabel(name_en)
        title_lbl.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {TEXT_MAIN};")
        title_lbl.setWordWrap(True)
        root.addWidget(title_lbl)

        name_urdu = meta.get("name_urdu", "")
        if name_urdu:
            urdu_lbl = QLabel(name_urdu)
            urdu_lbl.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            urdu_lbl.setStyleSheet(f"font-size: 12px; color: {TEXT_MUTED};")
            root.addWidget(urdu_lbl)

        # Attributes Signature
        attrs = meta.get("attribute_signature") or "Standard"
        attr_lbl = QLabel(f"• {attrs}")
        attr_lbl.setStyleSheet(f"font-size: 11px; color: {TEXT_SECONDARY};")
        root.addWidget(attr_lbl)

        root.addStretch(1)

        # Pricing & Stock Row
        stats_row = QHBoxLayout()
        price_col = QVBoxLayout()
        ret_paisa = int(meta.get("retail_price_paisa", 0))
        ret_str = format_money_pkr(ret_paisa, symbol=sym, decimals=dec)
        ret_lbl = QLabel(ret_str)
        ret_lbl.setStyleSheet(f"font-size: 15px; font-weight: 800; color: {PRIMARY};")
        price_col.addWidget(ret_lbl)

        if show_cost and meta.get("wac_cost_paisa") is not None:
            cost_str = format_money_pkr(int(meta["wac_cost_paisa"]), symbol=sym, decimals=dec)
            cost_lbl = QLabel(f"Cost: {cost_str}")
            cost_lbl.setStyleSheet(f"font-size: 10px; color: {TEXT_MUTED};")
            price_col.addWidget(cost_lbl)
        stats_row.addLayout(price_col)
        stats_row.addStretch(1)

        # Stock status pill
        avail_milli = int(meta.get("available_milli", 0))
        reorder_milli = int(meta.get("reorder_level_milli", 0))
        qty = Decimal(avail_milli) / Decimal("1000")
        qty_str = str(int(qty)) if qty == int(qty) else f"{qty:.2f}".rstrip("0").rstrip(".")

        if avail_milli <= 0:
            stock_pill = QLabel("Out of Stock")
            stock_pill.setStyleSheet(
                f"background: {DANGER_LIGHT}; color: {DANGER_TEXT}; border: 1px solid {DANGER}; "
                f"border-radius: 10px; padding: 2px 8px; font-size: 11px; font-weight: bold;"
            )
        elif reorder_milli > 0 and avail_milli <= reorder_milli:
            stock_pill = QLabel(f"Low: {qty_str}")
            stock_pill.setStyleSheet(
                f"background: {WARNING_LIGHT}; color: {WARNING_TEXT}; border: 1px solid {WARNING}; "
                f"border-radius: 10px; padding: 2px 8px; font-size: 11px; font-weight: bold;"
            )
        else:
            stock_pill = QLabel(f"Stock: {qty_str}")
            stock_pill.setStyleSheet(
                f"background: {SUCCESS_LIGHT}; color: {SUCCESS_TEXT}; border: 1px solid {SUCCESS}; "
                f"border-radius: 10px; padding: 2px 8px; font-size: 11px; font-weight: bold;"
            )
        stats_row.addWidget(stock_pill)
        root.addLayout(stats_row)

        # Card Quick-Actions Bar
        actions = QHBoxLayout()
        edit_btn = QPushButton("Edit")
        edit_btn.setFixedHeight(26)
        edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        edit_btn.setStyleSheet(
            f"QPushButton {{ background: {BG_MUTED}; color: {TEXT_MAIN}; border: 1px solid {BORDER_COLOR}; "
            f"border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 600; }} "
            f"QPushButton:hover {{ background: #e2e8f0; }}"
        )
        edit_btn.clicked.connect(lambda: self.on_edit(self.meta))
        actions.addWidget(edit_btn)

        var_btn = QPushButton("+Var")
        var_btn.setFixedHeight(26)
        var_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        var_btn.setStyleSheet(
            f"QPushButton {{ background: {BG_MUTED}; color: {TEXT_MAIN}; border: 1px solid {BORDER_COLOR}; "
            f"border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 600; }} "
            f"QPushButton:hover {{ background: #e2e8f0; }}"
        )
        var_btn.clicked.connect(lambda: self.on_add_variant(self.meta))
        actions.addWidget(var_btn)

        dup_btn = QPushButton("Copy")
        dup_btn.setFixedHeight(26)
        dup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        dup_btn.setStyleSheet(
            f"QPushButton {{ background: {BG_MUTED}; color: {TEXT_MAIN}; border: 1px solid {BORDER_COLOR}; "
            f"border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 600; }} "
            f"QPushButton:hover {{ background: #e2e8f0; }}"
        )
        dup_btn.clicked.connect(lambda: self.on_duplicate(self.meta))
        actions.addWidget(dup_btn)
        actions.addStretch(1)
        root.addLayout(actions)

    def set_selected(self, selected: bool) -> None:
        self._is_selected = selected
        self._apply_border()

    def _apply_border(self) -> None:
        if self._is_selected:
            self.setStyleSheet(
                f"ProductCardWidget {{ background-color: #ffffff; border: 2px solid {PRIMARY}; "
                f"border-radius: 10px; }}"
            )
        else:
            self.setStyleSheet(
                f"ProductCardWidget {{ background-color: #ffffff; border: 1px solid {BORDER_COLOR}; "
                f"border-radius: 10px; }} ProductCardWidget:hover {{ border-color: #94a3b8; background-color: #fafbfc; }}"
            )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit(self.meta)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self.double_clicked.emit(self.meta)
        super().mouseDoubleClickEvent(event)


# =============================================================================
# Drag-and-Drop Reorderable Products Table
# =============================================================================
class _ReorderableProductsTable(QTableWidget):
    """QTableWidget supporting Drag-and-Drop row reordering without destructive cell overwrites."""

    def __init__(
        self,
        on_row_dropped: Callable[[int, int], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(0, 9, parent)
        self._on_row_dropped = on_row_dropped
        self._reorder_enabled = True
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        vp = self.viewport()
        if vp is not None and hasattr(vp, "setAcceptDrops"):
            vp.setAcceptDrops(True)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def set_reorder_enabled(self, enabled: bool) -> None:
        self._reorder_enabled = enabled
        self.setDragEnabled(enabled)
        self.setAcceptDrops(enabled)

    def dropEvent(self, event: QDropEvent) -> None:
        if not self._reorder_enabled or event.source() is not self:
            event.ignore()
            return
        src_row = self.currentRow()
        idx = self.indexAt(event.position().toPoint())
        dst_row = idx.row()
        if dst_row < 0:
            dst_row = self.rowCount() - 1
        event.ignore()
        if src_row >= 0 and dst_row >= 0 and src_row != dst_row:
            self._on_row_dropped(src_row, dst_row)


# =============================================================================
# Quick Rename Dialog (F2)
# =============================================================================
class _QuickRenameDialog(QDialog):
    """Lightweight modal to rename English Name, Urdu Name, & Thermal Short Name."""

    def __init__(
        self,
        *,
        name_en: str,
        name_urdu: str,
        short_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Quick Rename Product")
        self.setMinimumWidth(480)
        self.setStyleSheet(card_style())

        lay = QVBoxLayout(self)
        hdr = QLabel("Rename Product & Receipt Print Labels")
        hdr.setStyleSheet("font-size: 16px; font-weight: bold; color: #0f172a;")
        lay.addWidget(hdr)

        form = QFormLayout()
        self.name_en_edit = QLineEdit(name_en)
        self.name_urdu_edit = QLineEdit(name_urdu)
        self.name_urdu_edit.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.short_name_edit = QLineEdit(short_name)
        self.short_name_edit.setPlaceholderText("Optional 28-char thermal receipt label")

        form.addRow("Product Name (English) *:", self.name_en_edit)
        form.addRow("Product Name (Urdu):", self.name_urdu_edit)
        form.addRow("Thermal Short Name:", self.short_name_edit)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(secondary_button_style())
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Save Name")
        ok_btn.setStyleSheet(primary_button_style())
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

    def _on_accept(self) -> None:
        if not self.name_en_edit.text().strip():
            QMessageBox.warning(self, "Validation", "Product Name (English) cannot be empty.")
            return
        self.accept()


# =============================================================================
# Duplicate Product Dialog (Ctrl+D)
# =============================================================================
class _DuplicateProductDialog(QDialog):
    """Modal supporting 1-click product duplication or customized cloned editor."""

    def __init__(self, *, source_name: str, sku: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Duplicate Product (Source SKU {sku})")
        self.setMinimumWidth(480)
        self.customize_in_editor = False

        lay = QVBoxLayout(self)
        hdr = QLabel(f"Duplicate Product: {source_name}")
        hdr.setStyleSheet("font-size: 16px; font-weight: bold; color: #0f172a;")
        lay.addWidget(hdr)

        form = QFormLayout()
        self.new_name_edit = QLineEdit(f"{source_name} (Copy)")
        self.copy_all_chk = QCheckBox("Copy all active sibling variants & attributes (fresh 1001+ SKUs)")
        self.copy_all_chk.setChecked(True)
        form.addRow("New Product Name *:", self.new_name_edit)
        form.addRow("", self.copy_all_chk)
        lay.addLayout(form)

        note = QLabel("Stock balances and WAC cost are always initialized at 0 on duplicated items.")
        note.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")
        note.setWordWrap(True)
        lay.addWidget(note)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(secondary_button_style())
        cancel_btn.clicked.connect(self.reject)
        edit_btn = QPushButton("Customize First...")
        edit_btn.setStyleSheet(secondary_button_style())
        edit_btn.clicked.connect(self._on_customize)
        dup_btn = QPushButton("Duplicate Now")
        dup_btn.setStyleSheet(primary_button_style())
        dup_btn.setDefault(True)
        dup_btn.clicked.connect(self._on_instant)
        btns.addWidget(cancel_btn)
        btns.addWidget(edit_btn)
        btns.addWidget(dup_btn)
        lay.addLayout(btns)

    def _on_customize(self) -> None:
        self.customize_in_editor = True
        self.accept()

    def _on_instant(self) -> None:
        if not self.new_name_edit.text().strip():
            QMessageBox.warning(self, "Validation", "New Product Name is required.")
            return
        self.customize_in_editor = False
        self.accept()


# =============================================================================
# Bulk Price Adjustment Dialog (Ctrl+B)
# =============================================================================
class _BulkPriceAdjustDialog(QDialog):
    """Bulk Percentage Price Adjustment dialog scoped to Selected Category or Full Catalogue."""

    def __init__(
        self,
        *,
        categories: list[dict[str, Any]],
        selected_category_id: int | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Bulk Percentage Price Update")
        self.setMinimumWidth(460)

        lay = QVBoxLayout(self)
        hdr = QLabel("Bulk Percentage Price Adjustment")
        hdr.setStyleSheet("font-size: 16px; font-weight: bold; color: #0f172a;")
        lay.addWidget(hdr)

        form = QFormLayout()
        self.scope_cat_combo = QComboBox()
        self.scope_cat_combo.addItem("All Active Categories", None)
        id_map = {int(c["id"]): c for c in categories}
        for c in categories:
            if c["parent_id"] and int(c["parent_id"]) in id_map:
                lbl = f"{id_map[int(c['parent_id'])]['name']} > {c['name']}"
            else:
                lbl = str(c["name"])
            self.scope_cat_combo.addItem(lbl, int(c["id"]))
        if selected_category_id is not None:
            idx = self.scope_cat_combo.findData(selected_category_id)
            if idx >= 0:
                self.scope_cat_combo.setCurrentIndex(idx)

        self.field_combo = QComboBox()
        self.field_combo.addItem("Retail Price", "retail")
        self.field_combo.addItem("Wholesale Price", "wholesale")

        self.pct_edit = QLineEdit("5")
        self.pct_edit.setPlaceholderText("e.g., 10 for +10%, -5 for -5%")

        form.addRow("Category Scope:", self.scope_cat_combo)
        form.addRow("Price Field:", self.field_combo)
        form.addRow("% Adjustment (+/-):", self.pct_edit)
        lay.addLayout(form)

        hint = QLabel("Prices round to nearest whole PKR and never violate enforced Minimum Price.")
        hint.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(secondary_button_style())
        cancel_btn.clicked.connect(self.reject)
        apply_btn = QPushButton("Apply Bulk Update")
        apply_btn.setStyleSheet(primary_button_style())
        apply_btn.setDefault(True)
        apply_btn.clicked.connect(self._on_apply)
        btns.addWidget(cancel_btn)
        btns.addWidget(apply_btn)
        lay.addLayout(btns)

    def _on_apply(self) -> None:
        raw = self.pct_edit.text().strip()
        try:
            pct = Decimal(raw)
        except (InvalidOperation, ValueError):
            QMessageBox.warning(self, "Invalid Percentage", "Enter a valid number like 10 or -5.")
            return
        if pct == Decimal("0"):
            QMessageBox.information(self, "No Change", "Enter a non-zero percentage adjustment.")
            return
        self.accept()


# =============================================================================
# SCR-03 Main Products Screen
# =============================================================================
class ProductsScreen(QWidget):
    """SCR-03: Modern Cards Grid + High-Density Table with full 360° product operations."""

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
        self._current_rows: list[dict[str, Any]] = []
        self._selected_meta: dict[str, Any] | None = None
        self._card_widgets: list[ProductCardWidget] = []

        self._build_ui()
        self._bind_shortcuts()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        # Top Header Bar
        top_bar = QHBoxLayout()
        title_col = QVBoxLayout()
        title = QLabel("Products & Catalogue (SCR-03)")
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #0f172a;")
        self.subtitle_lbl = QLabel("Manage Retail Bedsheets, Fabrics, Variants, Pricing & Stock")
        self.subtitle_lbl.setStyleSheet(f"font-size: 12px; color: {TEXT_MUTED};")
        title_col.addWidget(title)
        title_col.addWidget(self.subtitle_lbl)
        top_bar.addLayout(title_col)
        top_bar.addStretch(1)

        self.next_code_lbl = QLabel("")
        self.next_code_lbl.setStyleSheet(
            f"font-weight: 600; color: {PRIMARY}; background: {PRIMARY_LIGHT}; "
            f"border-radius: 6px; padding: 5px 10px; font-size: 12px; margin-right: 8px;"
        )
        top_bar.addWidget(self.next_code_lbl)

        self.import_btn = QPushButton("Import / Export (SCR-05)")
        self.import_btn.setStyleSheet(secondary_button_style())
        self.import_btn.clicked.connect(lambda: self.on_open_import() if self.on_open_import else None)
        self.import_btn.setVisible(self.actor_ctx.has_permission("products.import"))
        top_bar.addWidget(self.import_btn)

        self.pricing_btn = QPushButton("Pricing & Promos (SCR-06)")
        self.pricing_btn.setStyleSheet(secondary_button_style())
        self.pricing_btn.clicked.connect(lambda: self.on_open_pricing() if self.on_open_pricing else None)
        top_bar.addWidget(self.pricing_btn)
        root.addLayout(top_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Panel: Hierarchical Category Tree (12 Families + CRUD)
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

        cat_hdr = QHBoxLayout()
        cat_lbl = QLabel("Categories (12 Families)")
        cat_lbl.setStyleSheet("font-weight: 600; font-size: 13px; color: #0f172a;")
        cat_hdr.addWidget(cat_lbl)
        cat_hdr.addStretch(1)

        add_cat_btn = QPushButton("+ Add")
        add_cat_btn.setStyleSheet(secondary_button_style())
        add_cat_btn.setVisible(self.actor_ctx.has_permission("products.create"))
        add_cat_btn.clicked.connect(self._on_add_category)
        cat_hdr.addWidget(add_cat_btn)

        ren_cat_btn = QPushButton("Rename")
        ren_cat_btn.setStyleSheet(secondary_button_style())
        ren_cat_btn.setVisible(self.actor_ctx.has_permission("products.edit"))
        ren_cat_btn.clicked.connect(self._on_rename_category)
        cat_hdr.addWidget(ren_cat_btn)
        left_layout.addLayout(cat_hdr)

        self.cat_tree = QTreeWidget()
        self.cat_tree.setHeaderHidden(True)
        self.cat_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cat_tree.customContextMenuRequested.connect(self._on_category_context_menu)
        self.cat_tree.currentItemChanged.connect(self._on_category_selected)
        left_layout.addWidget(self.cat_tree)
        splitter.addWidget(left_panel)

        # Right Panel: Filter Strip + View Switcher + Grid/Table + Action Bar
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(8)

        # Filters Row + View Toggle
        filters = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Ctrl+F: Search Code (1001), Barcode, Name, or Attribute...")
        self.search_edit.textChanged.connect(self.refresh_grid)
        filters.addWidget(self.search_edit, 3)

        self.type_filter = QComboBox()
        self.type_filter.addItems(
            ["All Types", "STANDARD", "ROLL_FABRIC", "VIRTUAL_BUNDLE", "PREASSEMBLED_BUNDLE", "SERVICE"]
        )
        self.type_filter.currentIndexChanged.connect(self.refresh_grid)
        filters.addWidget(self.type_filter)

        self.brand_filter = QComboBox()
        self.brand_filter.currentIndexChanged.connect(self.refresh_grid)
        filters.addWidget(self.brand_filter)

        self.show_inactive_chk = QCheckBox("Archived")
        self.show_inactive_chk.stateChanged.connect(self.refresh_grid)
        filters.addWidget(self.show_inactive_chk)

        # Cards vs Table Toggle Segmented Buttons
        view_toggle_box = QHBoxLayout()
        self.card_view_btn = QPushButton("🗂 Cards Grid")
        self.card_view_btn.setCheckable(True)
        self.card_view_btn.setChecked(True)
        self.card_view_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.table_view_btn = QPushButton("📋 Detailed Table")
        self.table_view_btn.setCheckable(True)
        self.table_view_btn.setChecked(False)
        self.table_view_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self._view_grp = QButtonGroup(self)
        self._view_grp.addButton(self.card_view_btn, 0)
        self._view_grp.addButton(self.table_view_btn, 1)
        self._view_grp.idClicked.connect(self._on_view_changed)

        self._style_view_toggle_buttons()
        view_toggle_box.addWidget(self.card_view_btn)
        view_toggle_box.addWidget(self.table_view_btn)
        filters.addLayout(view_toggle_box)
        right_layout.addLayout(filters)

        # Central View Stack: 0 = Cards Scroll Area, 1 = Detailed Table
        self.view_stack = QStackedWidget()

        # View 0: Cards Scroll Area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet(f"QScrollArea {{ border: 1px solid {BORDER_COLOR}; border-radius: 8px; background: {BG_CANVAS}; }}")
        if hasattr(self.scroll_area, "viewport") and self.scroll_area.viewport() is not None:
            self.scroll_area.viewport().setStyleSheet(f"background-color: {BG_CANVAS}; color: {TEXT_MAIN};")
        self.cards_container = QWidget()
        self.cards_container.setStyleSheet(f"background-color: {BG_CANVAS}; color: {TEXT_MAIN};")
        self.cards_grid = QGridLayout(self.cards_container)
        self.cards_grid.setContentsMargins(8, 8, 8, 8)
        self.cards_grid.setSpacing(10)
        self.scroll_area.setWidget(self.cards_container)
        self.view_stack.addWidget(self.scroll_area)

        # View 1: Detailed Reorderable Table
        self.table = _ReorderableProductsTable(self._on_table_row_dropped)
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
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        vh = self.table.verticalHeader()
        if vh is not None and hasattr(vh, "setVisible"):
            vh.setVisible(False)
        hdr = self.table.horizontalHeader()
        if hdr is not None and hasattr(hdr, "setSectionResizeMode"):
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
            hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)

        self.table.doubleClicked.connect(self._on_edit_selected)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.view_stack.addWidget(self.table)

        right_layout.addWidget(self.view_stack, 1)

        # Info Strip
        info_strip = QHBoxLayout()
        self.grid_status_lbl = QLabel("")
        self.grid_status_lbl.setStyleSheet(f"font-size: 12px; color: {TEXT_MUTED}; font-weight: 500;")
        info_strip.addWidget(self.grid_status_lbl)
        info_strip.addStretch(1)
        hint_lbl = QLabel("Double-Click Edit • F2 Rename • Ctrl+D Duplicate • Drag / Alt+↑↓ Reorder • Del Delete")
        hint_lbl.setStyleSheet(f"font-size: 11px; color: {TEXT_MUTED};")
        info_strip.addWidget(hint_lbl)
        right_layout.addLayout(info_strip)

        # Action Buttons Row
        actions = QHBoxLayout()
        can_create = self.actor_ctx.has_permission("products.create")
        can_edit = self.actor_ctx.has_permission("products.edit")
        can_price = self.actor_ctx.has_permission("products.edit_price")
        can_archive = self.actor_ctx.has_permission("products.archive")

        self.new_prod_btn = QPushButton("+ New Product (Ctrl+N)")
        self.new_prod_btn.setStyleSheet(primary_button_style())
        self.new_prod_btn.setVisible(can_create)
        self.new_prod_btn.clicked.connect(self._on_new_product)
        actions.addWidget(self.new_prod_btn)

        self.add_var_btn = QPushButton("+ Add Variant")
        self.add_var_btn.setStyleSheet(secondary_button_style())
        self.add_var_btn.setVisible(can_create)
        self.add_var_btn.clicked.connect(self._on_add_sibling_variant)
        actions.addWidget(self.add_var_btn)

        self.edit_btn = QPushButton("Edit")
        self.edit_btn.setStyleSheet(secondary_button_style())
        self.edit_btn.clicked.connect(self._on_edit_selected)
        actions.addWidget(self.edit_btn)

        self.rename_btn = QPushButton("Rename (F2)")
        self.rename_btn.setStyleSheet(secondary_button_style())
        self.rename_btn.setVisible(can_edit)
        self.rename_btn.clicked.connect(self._on_quick_rename)
        actions.addWidget(self.rename_btn)

        self.duplicate_btn = QPushButton("Duplicate (Ctrl+D)")
        self.duplicate_btn.setStyleSheet(secondary_button_style())
        self.duplicate_btn.setVisible(can_create)
        self.duplicate_btn.clicked.connect(self._on_duplicate_selected)
        actions.addWidget(self.duplicate_btn)

        self.move_up_btn = QPushButton("↑")
        self.move_up_btn.setStyleSheet(secondary_button_style())
        self.move_up_btn.setFixedWidth(32)
        self.move_up_btn.setToolTip("Move product up (Alt+Up)")
        self.move_up_btn.setVisible(can_edit)
        self.move_up_btn.clicked.connect(lambda: self._on_move_step(-1))
        actions.addWidget(self.move_up_btn)

        self.move_down_btn = QPushButton("↓")
        self.move_down_btn.setStyleSheet(secondary_button_style())
        self.move_down_btn.setFixedWidth(32)
        self.move_down_btn.setToolTip("Move product down (Alt+Down)")
        self.move_down_btn.setVisible(can_edit)
        self.move_down_btn.clicked.connect(lambda: self._on_move_step(1))
        actions.addWidget(self.move_down_btn)

        self.bulk_price_btn = QPushButton("Bulk Price (Ctrl+B)")
        self.bulk_price_btn.setStyleSheet(secondary_button_style())
        self.bulk_price_btn.setVisible(can_price)
        self.bulk_price_btn.clicked.connect(self._on_bulk_price_adjust)
        actions.addWidget(self.bulk_price_btn)

        self.archive_btn = QPushButton("Delete / Archive (Del)")
        self.archive_btn.setStyleSheet(danger_button_style())
        self.archive_btn.setVisible(can_archive)
        self.archive_btn.clicked.connect(self._on_safe_delete_or_archive)
        actions.addWidget(self.archive_btn)
        actions.addStretch(1)
        right_layout.addLayout(actions)

        splitter.addWidget(right_panel)
        splitter.setSizes([240, 880])
        root.addWidget(splitter, 1)

    def _style_view_toggle_buttons(self) -> None:
        active_style = f"""
            QPushButton {{
                background-color: {PRIMARY};
                color: #ffffff;
                font-weight: 600;
                font-size: 12px;
                padding: 5px 12px;
                border: 1px solid {PRIMARY_HOVER};
                border-radius: 6px;
            }}
        """
        inactive_style = f"""
            QPushButton {{
                background-color: #ffffff;
                color: {TEXT_SECONDARY};
                font-weight: 500;
                font-size: 12px;
                padding: 5px 12px;
                border: 1px solid {BORDER_COLOR};
                border-radius: 6px;
            }}
            QPushButton:hover {{
                background-color: #f8fafc;
                border-color: #94a3b8;
            }}
        """
        self.card_view_btn.setStyleSheet(active_style if self.card_view_btn.isChecked() else inactive_style)
        self.table_view_btn.setStyleSheet(active_style if self.table_view_btn.isChecked() else inactive_style)

    def _on_view_changed(self, view_id: int) -> None:
        self.view_stack.setCurrentIndex(view_id)
        self._style_view_toggle_buttons()

    def _bind_shortcuts(self) -> None:
        def bind(seq: str, cb: Callable[[], None], target: QWidget | None = None) -> None:
            sc = QShortcut(QKeySequence(seq), target or self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(cb)

        bind("Ctrl+F", lambda: self.search_edit.setFocus())
        bind("Ctrl+N", self._on_new_product)
        bind("Ctrl+Shift+N", self._on_add_sibling_variant)
        bind("Ctrl+D", self._on_duplicate_selected)
        bind("Ctrl+B", self._on_bulk_price_adjust)
        bind("F2", self._on_quick_rename)
        bind("Return", self._on_edit_selected)
        bind("Delete", self._on_safe_delete_or_archive)
        bind("Alt+Up", lambda: self._on_move_step(-1))
        bind("Alt+Down", lambda: self._on_move_step(1))

    # =========================================================================
    # Refresh & Tree/Grid Loading
    # =========================================================================
    def refresh(self) -> None:
        self.refresh_all()

    def refresh_all(self) -> None:
        self._load_category_tree()
        self._load_brands_filter()
        self.refresh_grid()

    def _load_brands_filter(self) -> None:
        current_brand_id = self.brand_filter.currentData()
        self.brand_filter.blockSignals(True)
        self.brand_filter.clear()
        self.brand_filter.addItem("All Brands", None)
        for b in self.product_service.list_brands(active_only=True):
            self.brand_filter.addItem(str(b["name"]), int(b["id"]))
        if current_brand_id is not None:
            idx = self.brand_filter.findData(current_brand_id)
            if idx >= 0:
                self.brand_filter.setCurrentIndex(idx)
        self.brand_filter.blockSignals(False)

    def _load_category_tree(self) -> None:
        prev_cat_id = self._selected_category_id
        self.cat_tree.blockSignals(True)
        self.cat_tree.clear()
        all_item = QTreeWidgetItem(["All Categories"])
        all_item.setData(0, Qt.ItemDataRole.UserRole, None)
        self.cat_tree.addTopLevelItem(all_item)

        cats = self.product_service.list_categories(active_only=True)
        nodes: dict[int, QTreeWidgetItem] = {}
        selected_node: QTreeWidgetItem = all_item
        for cat in cats:
            cid = int(cat["id"])
            node = QTreeWidgetItem([str(cat["name"])])
            node.setData(0, Qt.ItemDataRole.UserRole, cid)
            nodes[cid] = node
            if prev_cat_id is not None and cid == prev_cat_id:
                selected_node = node
            pid = cat["parent_id"]
            if pid is None or int(pid) not in nodes:
                self.cat_tree.addTopLevelItem(node)
            else:
                nodes[int(pid)].addChild(node)

        p = selected_node.parent()
        while p is not None:
            p.setExpanded(True)
            p = p.parent()
        self.cat_tree.setCurrentItem(selected_node)
        self.cat_tree.scrollToItem(selected_node)
        self.cat_tree.blockSignals(False)

    def _on_category_selected(self, current: QTreeWidgetItem | None, _prev: QTreeWidgetItem | None) -> None:
        self._selected_category_id = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        self.refresh_grid()

    def refresh_grid(self, *, select_variant_id: int | None = None) -> None:
        next_code = self.product_service.get_next_product_code_preview()
        self.next_code_lbl.setText(f"Next Product Code: {next_code}")

        q_text = self.search_edit.text().strip()
        itype = self.type_filter.currentText()
        brand_id = self.brand_filter.currentData()
        variants = self.product_service.search_variants(
            self.actor_ctx,
            query=q_text,
            category_id=self._selected_category_id,
            brand_id=int(brand_id) if brand_id is not None else None,
            item_type=None if itype == "All Types" else itype,
            include_inactive=self.show_inactive_chk.isChecked(),
        )
        self._current_rows = variants

        can_reorder = self.actor_ctx.has_permission("products.edit") and not q_text
        self.table.set_reorder_enabled(can_reorder)
        self.move_up_btn.setEnabled(can_reorder)
        self.move_down_btn.setEnabled(can_reorder)

        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        show_cost = self.actor_ctx.has_permission("products.view_cost")
        self.table.setColumnHidden(7, not show_cost)

        # Clear Table & Cards
        self.table.clearSpans()
        self.table.setRowCount(0)
        self._clear_cards()

        if not variants:
            self.table.setRowCount(1)
            empty_it = QTableWidgetItem("No matching products found. Click '+ New Product' to add one.")
            empty_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_it.setForeground(QColor("#64748b"))
            empty_it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.table.setItem(0, 0, empty_it)
            self.table.setSpan(0, 0, 1, 9 if show_cost else 8)

            empty_card_lbl = QLabel("No matching products found. Click '+ New Product' to add one.")
            empty_card_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_card_lbl.setStyleSheet("font-size: 14px; color: #64748b; padding: 40px;")
            self.cards_grid.addWidget(empty_card_lbl, 0, 0, 1, 3)

            self.grid_status_lbl.setText("0 variants displayed")
            self._selected_meta = None
            return

        # Populate Cards Grid (responsive 3 columns)
        cols_count = 3
        self.table.setRowCount(len(variants))
        target_row_to_select = -1

        for r_idx, v in enumerate(variants):
            is_active = bool(v["is_active"]) and bool(v.get("product_is_active", 1))
            meta = {
                "variant_id": int(v["id"]),
                "product_id": int(v["product_id"]),
                "is_active": bool(v["is_active"]),
                "product_is_active": bool(v.get("product_is_active", 1)),
                "sku": str(v["sku"]),
                "name_en": str(v["name_en"]),
                "name_urdu": str(v.get("name_urdu") or ""),
                "short_name": str(v.get("short_name") or ""),
                "category_name": str(v.get("category_name") or ""),
                "unit_code": str(v.get("unit_code") or "Pcs"),
                "retail_price_paisa": int(v.get("retail_price_paisa", 0)),
                "wholesale_price_paisa": int(v.get("wholesale_price_paisa", 0)),
                "wac_cost_paisa": v.get("wac_cost_paisa"),
                "available_milli": int(v.get("available_milli", 0)),
                "reorder_level_milli": int(v.get("reorder_level_milli", 0)),
                "attribute_signature": str(v.get("attribute_signature") or "Standard"),
            }

            if select_variant_id is not None and int(v["id"]) == select_variant_id:
                target_row_to_select = r_idx
                self._selected_meta = meta

            # Card creation
            card = ProductCardWidget(
                meta,
                sym=sym,
                dec=dec,
                show_cost=show_cost,
                on_edit=self._on_card_edit,
                on_add_variant=self._on_card_add_variant,
                on_duplicate=self._on_card_duplicate,
            )
            card.clicked.connect(self._on_card_clicked)
            card.double_clicked.connect(self._on_card_edit)
            row_pos = r_idx // cols_count
            col_pos = r_idx % cols_count
            self.cards_grid.addWidget(card, row_pos, col_pos)
            self._card_widgets.append(card)

            # Table row creation
            code_item = QTableWidgetItem(str(v["sku"]))
            code_item.setData(Qt.ItemDataRole.UserRole, meta)

            display_name = str(v["name_en"]) if is_active else f"[ARCHIVED] {v['name_en']}"
            name_item = QTableWidgetItem(display_name)
            attr_item = QTableWidgetItem(str(v["attribute_signature"] or "Standard"))
            cat_item = QTableWidgetItem(str(v["category_name"]))
            unit_item = QTableWidgetItem(str(v["unit_code"]))

            ret_item = QTableWidgetItem(format_money_pkr(int(v["retail_price_paisa"]), symbol=sym, decimals=dec))
            ret_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            wh_item = QTableWidgetItem(format_money_pkr(int(v["wholesale_price_paisa"]), symbol=sym, decimals=dec))
            wh_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            cost_str = (
                format_money_pkr(int(v["wac_cost_paisa"]), symbol=sym, decimals=dec)
                if v["wac_cost_paisa"] is not None
                else "Hidden"
            )
            cost_item = QTableWidgetItem(cost_str)
            cost_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            qty = Decimal(int(v["available_milli"])) / Decimal("1000")
            qty_str = str(int(qty)) if qty == int(qty) else f"{qty:.3f}".rstrip("0").rstrip(".")
            qty_item = QTableWidgetItem(qty_str)
            qty_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            row_items = [code_item, name_item, attr_item, cat_item, unit_item, ret_item, wh_item, cost_item, qty_item]
            if not is_active:
                for it in row_items:
                    it.setForeground(QColor("#94a3b8"))
            elif int(v["reorder_level_milli"]) > 0 and int(v["available_milli"]) <= int(v["reorder_level_milli"]):
                qty_item.setForeground(QColor("#cf222e" if int(v["available_milli"]) <= 0 else "#9a6700"))

            for c_idx, it in enumerate(row_items):
                self.table.setItem(r_idx, c_idx, it)

        if target_row_to_select >= 0:
            self.table.selectRow(target_row_to_select)
            self._sync_selected_card(select_variant_id)
        elif self.table.rowCount() > 0:
            self.table.selectRow(0)
            first_meta = self.table.item(0, 0).data(Qt.ItemDataRole.UserRole)
            self._selected_meta = first_meta
            self._sync_selected_card(first_meta["variant_id"])

        prod_count = len({int(v["product_id"]) for v in variants})
        self.grid_status_lbl.setText(f"{len(variants)} variants across {prod_count} products")

    def _clear_cards(self) -> None:
        while self.cards_grid.count() > 0:
            item = self.cards_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._card_widgets.clear()

    def _on_card_clicked(self, meta: dict[str, Any]) -> None:
        self._selected_meta = meta
        self._sync_selected_card(meta["variant_id"])
        # Sync to table row
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if it and it.data(Qt.ItemDataRole.UserRole) and it.data(Qt.ItemDataRole.UserRole).get("variant_id") == meta["variant_id"]:
                self.table.blockSignals(True)
                self.table.selectRow(row)
                self.table.blockSignals(False)
                break

    def _sync_selected_card(self, variant_id: int | None) -> None:
        for card in self._card_widgets:
            card.set_selected(card.meta.get("variant_id") == variant_id)

    def _on_table_selection_changed(self) -> None:
        meta = self._selected_variant_meta()
        if meta:
            self._selected_meta = meta
            self._sync_selected_card(meta["variant_id"])

    def _selected_variant_meta(self) -> dict[str, Any] | None:
        if self.view_stack.currentIndex() == 0 and self._selected_meta is not None:
            return self._selected_meta
        row = self.table.currentRow()
        if row < 0:
            return self._selected_meta
        item = self.table.item(row, 0)
        if item is None or not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return self._selected_meta
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, dict) else self._selected_meta

    # =========================================================================
    # Card Quick-Action Callbacks
    # =========================================================================
    def _on_card_edit(self, meta: dict[str, Any]) -> None:
        self._selected_meta = meta
        self._on_edit_selected()

    def _on_card_add_variant(self, meta: dict[str, Any]) -> None:
        self._selected_meta = meta
        self._on_add_sibling_variant()

    def _on_card_duplicate(self, meta: dict[str, Any]) -> None:
        self._selected_meta = meta
        self._on_duplicate_selected()

    # =========================================================================
    # Category Actions
    # =========================================================================
    def _on_category_context_menu(self, pos: Any) -> None:
        menu = QMenu(self)
        if self.actor_ctx.has_permission("products.create"):
            act_add = QAction("+ Add Subcategory", self)
            act_add.triggered.connect(self._on_add_category)
            menu.addAction(act_add)
        if self._selected_category_id is not None and self.actor_ctx.has_permission("products.edit"):
            act_ren = QAction("Rename Selected Category", self)
            act_ren.triggered.connect(self._on_rename_category)
            menu.addAction(act_ren)
        if menu.actions():
            menu.exec(self.cat_tree.viewport().mapToGlobal(pos))

    def _on_add_category(self) -> None:
        if not self.actor_ctx.has_permission("products.create"):
            return
        name, ok = QInputDialog.getText(
            self, "New Category", "Category Name (added under currently selected category):"
        )
        if not ok or not name.strip():
            return
        try:
            self.product_service.create_category(
                self.actor_ctx, name=name.strip(), parent_id=self._selected_category_id
            )
            self._load_category_tree()
            show_toast(self, f"Category '{name.strip()}' created", level="success")
        except Exception as exc:
            show_error_dialog(self, exc, title="Add Category")

    def _on_rename_category(self) -> None:
        if not self.actor_ctx.has_permission("products.edit"):
            return
        if self._selected_category_id is None:
            QMessageBox.information(self, "Select Category", "Select a category (not 'All Categories') to rename.")
            return
        cur_item = self.cat_tree.currentItem()
        cur_name = cur_item.text(0) if cur_item else ""
        new_name, ok = QInputDialog.getText(self, "Rename Category", "New Category Name:", text=cur_name)
        if not ok or not new_name.strip():
            return
        try:
            self.product_service.update_category(
                self.actor_ctx, category_id=self._selected_category_id, name=new_name.strip()
            )
            self._load_category_tree()
            self.refresh_grid()
            show_toast(self, f"Category renamed to '{new_name.strip()}'", level="success")
        except Exception as exc:
            show_error_dialog(self, exc, title="Rename Category")

    # =========================================================================
    # Table Context Menu
    # =========================================================================
    def _on_table_context_menu(self, pos: Any) -> None:
        idx = self.table.indexAt(pos)
        if idx.isValid():
            self.table.selectRow(idx.row())
        meta = self._selected_variant_meta()
        if meta is None:
            return

        menu = QMenu(self)
        act_edit = QAction("Edit Product, Matrix & Barcodes (Enter)", self)
        act_edit.triggered.connect(self._on_edit_selected)
        menu.addAction(act_edit)

        if self.actor_ctx.has_permission("products.edit"):
            act_ren = QAction("Quick Rename (F2)", self)
            act_ren.triggered.connect(self._on_quick_rename)
            menu.addAction(act_ren)

        if self.actor_ctx.has_permission("products.create"):
            act_var = QAction("+ Add Sibling Variant (Ctrl+Shift+N)", self)
            act_var.triggered.connect(self._on_add_sibling_variant)
            menu.addAction(act_var)

            act_dup = QAction("Duplicate Product (Ctrl+D)", self)
            act_dup.triggered.connect(self._on_duplicate_selected)
            menu.addAction(act_dup)

        if self.actor_ctx.has_permission("products.edit") and not self.search_edit.text().strip():
            menu.addSeparator()
            act_up = QAction("Move Up (Alt+↑)", self)
            act_up.triggered.connect(lambda: self._on_move_step(-1))
            menu.addAction(act_up)
            act_dn = QAction("Move Down (Alt+↓)", self)
            act_dn.triggered.connect(lambda: self._on_move_step(1))
            menu.addAction(act_dn)

        if self.actor_ctx.has_permission("products.archive"):
            menu.addSeparator()
            if meta["is_active"]:
                act_del = QAction("Delete / Archive SKU (Del)", self)
                act_del.triggered.connect(self._on_safe_delete_or_archive)
                menu.addAction(act_del)
            else:
                act_res = QAction("Restore Active", self)
                act_res.triggered.connect(self._on_restore_selected)
                menu.addAction(act_res)
                act_perm = QAction("Safe Permanent Delete (Del)", self)
                act_perm.triggered.connect(self._on_safe_delete_or_archive)
                menu.addAction(act_perm)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    # =========================================================================
    # CRUD, Rename, Duplicate, Reorder, Bulk Price, Safe Delete / Archive
    # =========================================================================
    def _on_new_product(self) -> None:
        if not self.actor_ctx.has_permission("products.create"):
            return
        dlg = VariantEditorDialog(
            product_service=self.product_service,
            auth_service=self.auth_service,
            settings_service=self.settings_service,
            actor_ctx=self.actor_ctx,
            default_category_id=self._selected_category_id,
            parent=self,
        )
        if dlg.exec():
            self._load_brands_filter()
            self.refresh_grid(select_variant_id=dlg.created_variant_id)
            show_toast(self, "Product created successfully", level="success")

    def _on_add_sibling_variant(self) -> None:
        if not self.actor_ctx.has_permission("products.create"):
            return
        meta = self._selected_variant_meta()
        if meta is None:
            QMessageBox.information(self, "Select Product", "Select an existing variant or card first.")
            return
        dlg = VariantEditorDialog(
            product_service=self.product_service,
            auth_service=self.auth_service,
            settings_service=self.settings_service,
            actor_ctx=self.actor_ctx,
            product_id=meta["product_id"],
            parent=self,
        )
        if dlg.exec():
            self.refresh_grid(select_variant_id=dlg.created_variant_id)
            show_toast(self, "Variant added successfully", level="success")

    def _on_edit_selected(self) -> None:
        meta = self._selected_variant_meta()
        if meta is None:
            return
        dlg = VariantEditorDialog(
            product_service=self.product_service,
            auth_service=self.auth_service,
            settings_service=self.settings_service,
            actor_ctx=self.actor_ctx,
            variant_id=meta["variant_id"],
            parent=self,
        )
        if dlg.exec():
            self._load_brands_filter()
            self.refresh_grid(select_variant_id=meta["variant_id"])
            show_toast(self, "Product changes saved", level="success")

    def _on_quick_rename(self) -> None:
        if not self.actor_ctx.has_permission("products.edit"):
            return
        meta = self._selected_variant_meta()
        if meta is None:
            return
        dlg = _QuickRenameDialog(
            name_en=meta["name_en"],
            name_urdu=meta["name_urdu"],
            short_name=meta["short_name"],
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.product_service.update_product(
                self.actor_ctx,
                product_id=meta["product_id"],
                name_en=dlg.name_en_edit.text(),
                name_urdu=dlg.name_urdu_edit.text(),
                short_name=dlg.short_name_edit.text(),
            )
            self.refresh_grid(select_variant_id=meta["variant_id"])
            show_toast(self, "Product renamed successfully", level="success")
        except Exception as exc:
            show_error_dialog(self, exc, title="Quick Rename Error")

    def _on_duplicate_selected(self) -> None:
        if not self.actor_ctx.has_permission("products.create"):
            return
        meta = self._selected_variant_meta()
        if meta is None:
            return
        dlg = _DuplicateProductDialog(source_name=meta["name_en"], sku=meta["sku"], parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        if dlg.customize_in_editor:
            editor = VariantEditorDialog(
                product_service=self.product_service,
                auth_service=self.auth_service,
                settings_service=self.settings_service,
                actor_ctx=self.actor_ctx,
                clone_from_variant_id=meta["variant_id"],
                parent=self,
            )
            if editor.exec():
                self._load_brands_filter()
                self.refresh_grid(select_variant_id=editor.created_variant_id)
                show_toast(self, "Cloned product saved", level="success")
            return

        try:
            _new_pid, created = self.product_service.duplicate_product(
                self.actor_ctx,
                source_product_id=meta["product_id"],
                new_name_en=dlg.new_name_edit.text().strip(),
                copy_all_variants=dlg.copy_all_chk.isChecked(),
            )
            self._load_brands_filter()
            first_vid = created[0][0] if created else None
            self.refresh_grid(select_variant_id=first_vid)
            skus_txt = ", ".join(sku for _, sku in created)
            show_toast(self, f"Duplicated {len(created)} variant(s) ({skus_txt})", level="success")
        except Exception as exc:
            show_error_dialog(self, exc, title="Duplicate Product Error")

    def _ordered_visible_product_ids(self) -> list[int]:
        pids: list[int] = []
        seen: set[int] = set()
        for r in self._current_rows:
            pid = int(r["product_id"])
            if pid not in seen:
                seen.add(pid)
                pids.append(pid)
        return pids

    def _on_table_row_dropped(self, src_row: int, dst_row: int) -> None:
        if not self.actor_ctx.has_permission("products.edit") or self.search_edit.text().strip():
            return
        if src_row < 0 or dst_row < 0 or src_row >= len(self._current_rows) or dst_row >= len(self._current_rows):
            return
        src_pid = int(self._current_rows[src_row]["product_id"])
        dst_pid = int(self._current_rows[dst_row]["product_id"])
        src_vid = int(self._current_rows[src_row]["id"])
        if src_pid == dst_pid:
            return
        pids = self._ordered_visible_product_ids()
        if src_pid not in pids or dst_pid not in pids:
            return
        pids.remove(src_pid)
        dst_idx = pids.index(dst_pid)
        if src_row < dst_row:
            dst_idx += 1
        pids.insert(dst_idx, src_pid)
        try:
            self.product_service.reorder_products(self.actor_ctx, ordered_product_ids=pids)
            self.refresh_grid(select_variant_id=src_vid)
            show_toast(self, "Product display order updated", level="info")
        except Exception as exc:
            show_error_dialog(self, exc, title="Reorder Error")

    def _on_move_step(self, delta: int) -> None:
        if not self.actor_ctx.has_permission("products.edit") or self.search_edit.text().strip():
            return
        meta = self._selected_variant_meta()
        if meta is None:
            return
        pids = self._ordered_visible_product_ids()
        cur_pid = meta["product_id"]
        if cur_pid not in pids:
            return
        idx = pids.index(cur_pid)
        new_idx = idx + delta
        if new_idx < 0 or new_idx >= len(pids):
            return
        pids[idx], pids[new_idx] = pids[new_idx], pids[idx]
        try:
            self.product_service.reorder_products(self.actor_ctx, ordered_product_ids=pids)
            self.refresh_grid(select_variant_id=meta["variant_id"])
            show_toast(self, "Product position updated", level="info")
        except Exception as exc:
            show_error_dialog(self, exc, title="Reorder Error")

    def _on_bulk_price_adjust(self) -> None:
        if not self.actor_ctx.has_permission("products.edit_price"):
            return
        cats = self.product_service.list_categories(active_only=True)
        dlg = _BulkPriceAdjustDialog(
            categories=cats,
            selected_category_id=self._selected_category_id,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        cat_id = dlg.scope_cat_combo.currentData()
        cat_label = dlg.scope_cat_combo.currentText()
        field = str(dlg.field_combo.currentData())
        pct_str = dlg.pct_edit.text().strip()
        confirm = QMessageBox.question(
            self,
            "Confirm Bulk Price Update",
            f"Adjust {field.upper()} prices by {pct_str}% across '{cat_label}'?\n"
            "All changes are recorded in the append-only price history ledger.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            updated = self.product_service.bulk_adjust_prices(
                self.actor_ctx,
                pct_change=pct_str,
                category_id=int(cat_id) if cat_id is not None else None,
                field=field,
            )
            self.refresh_grid()
            show_toast(self, f"Updated {updated} variant price(s)", level="success")
        except Exception as exc:
            show_error_dialog(self, exc, title="Bulk Price Update Error")

    def _on_restore_selected(self) -> None:
        meta = self._selected_variant_meta()
        if meta is None:
            return
        try:
            if not meta["product_is_active"]:
                self.product_service.archive_product(self.actor_ctx, product_id=meta["product_id"], active=True)
            self.product_service.archive_variant(self.actor_ctx, variant_id=meta["variant_id"], active=True)
            self.refresh_grid(select_variant_id=meta["variant_id"])
            show_toast(self, "Product variant restored to active", level="success")
        except Exception as exc:
            show_error_dialog(self, exc, title="Restore Variant")

    def _on_safe_delete_or_archive(self) -> None:
        if not self.actor_ctx.has_permission("products.archive"):
            return
        meta = self._selected_variant_meta()
        if meta is None:
            return
        vid = meta["variant_id"]
        sku = meta["sku"]

        try:
            blockers = self.product_service.inspect_variant_deletion(self.actor_ctx, variant_id=vid)
            if not blockers:
                ans = QMessageBox.question(
                    self,
                    "Safe Permanent Delete",
                    f"SKU {sku} ({meta['name_en']}) has ZERO sales, stock, roll, or price-history records.\n\n"
                    "Permanently delete it from the database?\n(Choose 'No' if you prefer to only Archive/Hide it.)",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                )
                if ans == QMessageBox.StandardButton.Cancel:
                    return
                if ans == QMessageBox.StandardButton.Yes:
                    res = self.product_service.safe_delete_or_archive_variant(
                        self.actor_ctx, variant_id=vid, allow_archive_fallback=False
                    )
                    self.refresh_grid()
                    show_toast(
                        self,
                        f"SKU {sku} permanently deleted"
                        + (" (parent removed)" if res["product_deleted"] else ""),
                        level="info",
                    )
                    return
                # Fall through to archive when user chose 'No'
                self.product_service.archive_variant(self.actor_ctx, variant_id=vid, active=False)
                self.refresh_grid()
                show_toast(self, f"SKU {sku} archived", level="info")
                return

            # History exists -> safe archive / restore
            if not meta["is_active"]:
                ans = QMessageBox.question(
                    self,
                    "Restore Archived Variant?",
                    f"SKU {sku} is currently archived and has historical ledger records ({', '.join(blockers.keys())}).\n"
                    "Do you want to restore it to Active status?",
                )
                if ans == QMessageBox.StandardButton.Yes:
                    self._on_restore_selected()
                return

            blocker_list = ", ".join(f"{k}: {cnt}" for k, cnt in sorted(blockers.items()))
            ans = QMessageBox.question(
                self,
                "Archive Protected SKU",
                f"SKU {sku} cannot be permanently deleted because immutable/ledger records exist:\n"
                f"  {blocker_list}\n\n"
                "Archive (hide from POS/catalogue while preserving historical reports)?",
            )
            if ans == QMessageBox.StandardButton.Yes:
                self.product_service.safe_delete_or_archive_variant(
                    self.actor_ctx, variant_id=vid, allow_archive_fallback=True
                )
                self.refresh_grid()
                show_toast(self, f"SKU {sku} archived successfully", level="info")
        except Exception as exc:
            show_error_dialog(self, exc, title="Delete / Archive Variant")
