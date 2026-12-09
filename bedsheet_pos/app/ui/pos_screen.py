"""Main POS Billing Counter Screen (SCR-02) with Keyboard Enter-Chain, Customer Picker, Roll Cutter & Quick Catalogue."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Callable

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QKeySequence, QShortcut, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.errors import BedsheetPOSError, ProductNotFoundError, ValidationError
from app.domain.cart import CartCalculation, CartCalculator, CartLine, CartState
from app.domain.money import format_money_pkr, paisa_to_decimal_pkr, pkr_to_paisa
from app.domain.pos_workflow import CartFocusStateMachine, WorkflowStage
from app.domain.quantity import format_qty_milli, to_milli
from app.repositories.sales_repo import SalesRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.hold_service import HoldService
from app.services.inventory_service import InventoryService
from app.services.order_service import OrderService
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService
from app.ui.error_dialog import show_error_dialog
from app.ui.keyboard_workflow import AutoSelectDelegate, AutoSelectEventFilter, CartFocusController
from app.ui.pin_dialog import ManagerPinDialog
from app.ui.theme import (
    danger_button_style,
    primary_button_style,
    secondary_button_style,
    success_button_style,
)


class QuickCustomItemDialog(QDialog):
    """Sleek fast counter dialog to bill uncataloged items in 2 seconds."""

    def __init__(self, currency_symbol: str = "Rs.", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Quick Custom Item (Ctrl+Q)")
        self.setMinimumWidth(380)
        self.setStyleSheet("background-color: #ffffff; color: #0f172a;")

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit("General Item")
        self.name_edit.selectAll()
        form.addRow("Item Name:", self.name_edit)

        self.qty_spin = QSpinBox()
        self.qty_spin.setRange(1, 9999)
        self.qty_spin.setValue(1)
        form.addRow("Quantity:", self.qty_spin)

        self.unit_combo = QComboBox()
        self.unit_combo.addItems(["PCS", "MTR", "SET", "GAZ"])
        form.addRow("Unit:", self.unit_combo)

        self.price_spin = QSpinBox()
        self.price_spin.setRange(0, 10000000)
        self.price_spin.setPrefix(f"{currency_symbol} ")
        self.price_spin.setValue(500)
        self.price_spin.selectAll()
        form.addRow("Unit Rate:", self.price_spin)

        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = QPushButton("Cancel (Esc)")
        self.cancel_btn.setStyleSheet(secondary_button_style())
        self.cancel_btn.clicked.connect(self.reject)
        self.add_btn = QPushButton("Add to Cart (Enter)")
        self.add_btn.setStyleSheet(primary_button_style())
        self.add_btn.setDefault(True)
        self.add_btn.clicked.connect(self.accept)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.add_btn)
        lay.addLayout(btns)


class HeldCartsDialog(QDialog):
    """Modal dialog for resuming or discarding parked F6 held sales."""

    def __init__(self, held_rows: list[dict[str, Any]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Resume Held Sale (F7)")
        self.setMinimumSize(580, 340)
        self.selected_hold_id: int | None = None
        self.discard_hold_id: int | None = None

        layout = QVBoxLayout(self)
        self.list_widget = QListWidget()
        for r in held_rows:
            text = (
                f"{r['hold_no']}  |  {r['label']}  |  By {r.get('created_by_username') or '-'}  "
                f"|  {str(r['created_at'])[:16]}"
            )
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, int(r["id"]))
            self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)
        self.list_widget.itemDoubleClicked.connect(lambda _it: self._on_resume())
        layout.addWidget(self.list_widget)

        btns = QHBoxLayout()
        discard_btn = QPushButton("Discard Selected (Del)")
        discard_btn.clicked.connect(self._on_discard)
        btns.addWidget(discard_btn)
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        resume_btn = QPushButton("Resume Sale (Enter)")
        resume_btn.setDefault(True)
        resume_btn.clicked.connect(self._on_resume)
        btns.addWidget(cancel_btn)
        btns.addWidget(resume_btn)
        layout.addLayout(btns)

        QShortcut(QKeySequence("Delete"), self.list_widget, activated=self._on_discard)

    def _on_resume(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is None:
            return
        self.selected_hold_id = int(cur.data(Qt.ItemDataRole.UserRole))
        self.accept()

    def _on_discard(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is None:
            return
        self.discard_hold_id = int(cur.data(Qt.ItemDataRole.UserRole))
        self.accept()


class CustomerPickerDialog(QDialog):
    """F4 Customer Selection & Quick-Create Dialog for POS Counter."""

    def __init__(
        self,
        *,
        order_service: OrderService,
        settings_service: SettingsService,
        actor_ctx: SecurityContext,
        current_customer_id: int = 1,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.order_service = order_service
        self.settings_service = settings_service
        self.actor_ctx = actor_ctx
        self.selected_customer: tuple[int, str, int | None] | None = None
        self._rows: list[dict[str, Any]] = []
        self._sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        self._dec = int(self.settings_service.get("reg.currency_decimals") or 0)

        self.setWindowTitle("Select Customer / Khata Account (F4)")
        self.setModal(True)
        self.setMinimumSize(780, 500)

        self._build_ui()
        self._load_customers("")
        self._preselect(current_customer_id)

    def _fmt(self, paisa: int) -> str:
        return format_money_pkr(paisa, symbol=self._sym, decimals=self._dec)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search customer by name, Urdu name, phone, or city...")
        self.search_edit.textChanged.connect(self._load_customers)
        self.search_edit.returnPressed.connect(self._on_pick_current)
        search_row.addWidget(self.search_edit, 1)

        walkin_btn = QPushButton("Walk-In Customer (Reset)")
        walkin_btn.clicked.connect(self._on_walkin)
        search_row.addWidget(walkin_btn)

        if self.actor_ctx.has_permission("customers.manage"):
            self.toggle_add_btn = QPushButton("+ Quick Add Customer")
            self.toggle_add_btn.setCheckable(True)
            self.toggle_add_btn.toggled.connect(self._on_toggle_quick_add)
            search_row.addWidget(self.toggle_add_btn)
        root.addLayout(search_row)

        # Collapsible Quick-Add Drawer
        self.quick_add_box = QGroupBox("Quick Create Customer Account")
        self.quick_add_box.setVisible(False)
        qform = QFormLayout(self.quick_add_box)
        self.qa_name = QLineEdit()
        self.qa_phone = QLineEdit()
        self.qa_city = QLineEdit()
        self.qa_limit = QLineEdit("0")
        qform.addRow("Full Name*:", self.qa_name)
        qform.addRow("Phone:", self.qa_phone)
        qform.addRow("City:", self.qa_city)
        qform.addRow("Credit Limit (PKR):", self.qa_limit)
        qa_save = QPushButton("Save & Select Customer")
        qa_save.clicked.connect(self._on_quick_create)
        qform.addRow("", qa_save)
        root.addWidget(self.quick_add_box)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["ID", "Customer Name", "Phone", "City", "Credit Limit", "Price List"])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemDoubleClicked.connect(lambda _it: self._on_pick_current())
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel_btn = QPushButton("Cancel (Esc)")
        cancel_btn.clicked.connect(self.reject)
        select_btn = QPushButton("Select Customer (Enter)")
        select_btn.setDefault(True)
        select_btn.clicked.connect(self._on_pick_current)
        footer.addWidget(cancel_btn)
        footer.addWidget(select_btn)
        root.addLayout(footer)

    def _load_customers(self, query: str) -> None:
        self._rows = self.order_service.list_customers(self.actor_ctx, query=query, active_only=True)
        self.table.setRowCount(len(self._rows))
        for idx, c in enumerate(self._rows):
            self.table.setItem(idx, 0, QTableWidgetItem(str(c["id"])))
            disp = str(c["name"])
            if c.get("urdu_name"):
                disp = f"{disp} ({c['urdu_name']})"
            if int(c.get("is_walkin") or 0) == 1:
                disp += " [Default]"
            self.table.setItem(idx, 1, QTableWidgetItem(disp))
            self.table.setItem(idx, 2, QTableWidgetItem(str(c.get("phone") or "-")))
            self.table.setItem(idx, 3, QTableWidgetItem(str(c.get("city") or "-")))
            self.table.setItem(idx, 4, QTableWidgetItem(self._fmt(int(c.get("credit_limit_paisa") or 0))))
            pl_id = c.get("price_list_id")
            self.table.setItem(idx, 5, QTableWidgetItem(f"PL #{pl_id}" if pl_id is not None else "Standard"))
        if self._rows:
            self.table.selectRow(0)

    def _preselect(self, customer_id: int) -> None:
        for idx, c in enumerate(self._rows):
            if int(c["id"]) == customer_id:
                self.table.selectRow(idx)
                break

    def _on_toggle_quick_add(self, checked: bool) -> None:
        self.quick_add_box.setVisible(checked)
        if checked:
            self.qa_name.setFocus()

    def _on_quick_create(self) -> None:
        try:
            name = self.qa_name.text().strip()
            limit_p = pkr_to_paisa(self.qa_limit.text().strip() or "0")
            cid = self.order_service.create_customer(
                self.actor_ctx,
                name=name,
                phone=self.qa_phone.text().strip(),
                city=self.qa_city.text().strip(),
                credit_limit_paisa=limit_p,
            )
            self.selected_customer = (cid, name, None)
            self.accept()
        except BedsheetPOSError as exc:
            show_error_dialog(self, exc, title="Create Customer Error")

    def _on_walkin(self) -> None:
        self.selected_customer = (1, "Walk-In Customer", None)
        self.accept()

    def _on_pick_current(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._rows)):
            return
        c = self._rows[row]
        pl_id = int(c["price_list_id"]) if c.get("price_list_id") is not None else None
        self.selected_customer = (int(c["id"]), str(c["name"]), pl_id)
        self.accept()


class _RollCutDialog(QDialog):
    """FIFO Thaan Roll Selector & Decimal Meter Cut Dialog with remaining-length validation."""

    def __init__(
        self,
        *,
        variant: dict[str, Any],
        rolls: list[dict[str, Any]],
        in_cart_roll_usage_milli: dict[int, int] | None = None,
        initial_roll_id: int | None = None,
        initial_qty_milli: int = 1000,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.variant = variant
        self.rolls = rolls
        self.in_cart_usage = in_cart_roll_usage_milli or {}
        self.selected_roll: dict[str, Any] | None = None
        self.cut_length_milli: int = 0

        self.setWindowTitle(f"Select Thaan Roll & Cut Length — {variant['sku']}")
        self.setModal(True)
        self.setMinimumSize(640, 420)

        root = QVBoxLayout(self)
        head = QLabel(f"{variant['name_en']} ({variant.get('attribute_signature') or ''}) — FIFO Active & Remnant Rolls")
        head.setStyleSheet("font-weight: 700; font-size: 13px;")
        head.setWordWrap(True)
        root.addWidget(head)

        self.table = QTableWidget(len(rolls), 6)
        self.table.setHorizontalHeaderLabels(["Roll Code", "Status", "Mill Lot", "Remaining", "In Cart", "Available"])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, 6):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_preview)
        self.table.itemDoubleClicked.connect(lambda _it: self._on_confirm())

        init_row = 0
        for idx, r in enumerate(rolls):
            rid = int(r["id"])
            rem = int(r["remaining_length_milli"])
            used = int(self.in_cart_usage.get(rid, 0))
            avail = max(0, rem - used)
            unit_code = str(r["unit_code"])
            if initial_roll_id is not None and rid == initial_roll_id:
                init_row = idx

            self.table.setItem(idx, 0, QTableWidgetItem(str(r["roll_code"])))
            st_item = QTableWidgetItem(str(r["status"]))
            if r["status"] == "REMNANT":
                st_item.setForeground(QColor("#B45309"))
            self.table.setItem(idx, 1, st_item)
            self.table.setItem(idx, 2, QTableWidgetItem(str(r.get("mill_lot") or "-")))
            self.table.setItem(idx, 3, QTableWidgetItem(f"{format_qty_milli(rem, decimal_places=3, is_continuous=True)} {unit_code}"))
            self.table.setItem(idx, 4, QTableWidgetItem(f"{format_qty_milli(used, decimal_places=3, is_continuous=True)}"))
            self.table.setItem(idx, 5, QTableWidgetItem(f"{format_qty_milli(avail, decimal_places=3, is_continuous=True)} {unit_code}"))

        root.addWidget(self.table, 1)

        cut_box = QGroupBox("Cut Length Entry")
        cbox_l = QVBoxLayout(cut_box)
        entry_r = QHBoxLayout()
        entry_r.addWidget(QLabel("Cut Length:"))
        self.length_edit = QLineEdit(format_qty_milli(initial_qty_milli, decimal_places=3, is_continuous=True))
        self.length_edit.installEventFilter(AutoSelectEventFilter(parent=self))
        self.length_edit.textChanged.connect(self._update_preview)
        self.length_edit.returnPressed.connect(self._on_confirm)
        entry_r.addWidget(self.length_edit, 1)

        for preset in ("1.5", "2.0", "2.5", "3.0", "4.0", "5.0"):
            pb = QPushButton(f"{preset}")
            pb.clicked.connect(lambda _c=False, v=preset: self._set_length_text(v))
            entry_r.addWidget(pb)

        rem_btn = QPushButton("Full Remaining")
        rem_btn.clicked.connect(self._set_full_remaining)
        entry_r.addWidget(rem_btn)
        cbox_l.addLayout(entry_r)

        self.preview_lbl = QLabel("")
        cbox_l.addWidget(self.preview_lbl)
        root.addWidget(cut_box)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel (Esc)")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Confirm Roll Cut (Enter)")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_confirm)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        root.addLayout(btns)

        if rolls:
            self.table.selectRow(init_row)
        self.length_edit.setFocus()
        self.length_edit.selectAll()
        self._update_preview()

    def _current_roll(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self.rolls):
            return self.rolls[row]
        return None

    def _set_length_text(self, val: str) -> None:
        self.length_edit.setText(val)
        self.length_edit.setFocus()

    def _set_full_remaining(self) -> None:
        roll = self._current_roll()
        if roll is None:
            return
        avail = max(0, int(roll["remaining_length_milli"]) - int(self.in_cart_usage.get(int(roll["id"]), 0)))
        self.length_edit.setText(format_qty_milli(avail, decimal_places=3, is_continuous=True))

    def _update_preview(self) -> None:
        roll = self._current_roll()
        if roll is None:
            self.preview_lbl.setText("No roll selected.")
            return
        avail = max(0, int(roll["remaining_length_milli"]) - int(self.in_cart_usage.get(int(roll["id"]), 0)))
        unit = str(roll["unit_code"])
        try:
            req = to_milli(self.length_edit.text().strip() or "0")
            after = avail - req
            if req <= 0:
                self.preview_lbl.setStyleSheet("color: #B91C1C; font-weight: 600;")
                self.preview_lbl.setText("Enter a positive cut length.")
            elif req > avail:
                self.preview_lbl.setStyleSheet("color: #B91C1C; font-weight: 600;")
                self.preview_lbl.setText(
                    f"Cut ({format_qty_milli(req, decimal_places=3, is_continuous=True)}) exceeds available "
                    f"{format_qty_milli(avail, decimal_places=3, is_continuous=True)} {unit}."
                )
            else:
                self.preview_lbl.setStyleSheet("color: #15803D; font-weight: 600;")
                self.preview_lbl.setText(
                    f"After cut: {format_qty_milli(after, decimal_places=3, is_continuous=True)} {unit} remaining on {roll['roll_code']}."
                )
        except Exception:
            self.preview_lbl.setStyleSheet("color: #B91C1C;")
            self.preview_lbl.setText("Invalid decimal length format.")

    def _on_confirm(self) -> None:
        roll = self._current_roll()
        if roll is None:
            return
        try:
            req = to_milli(self.length_edit.text().strip())
        except Exception as exc:
            show_error_dialog(self, ValidationError(f"Invalid cut length: {exc}"), title="Roll Cut")
            return
        avail = max(0, int(roll["remaining_length_milli"]) - int(self.in_cart_usage.get(int(roll["id"]), 0)))
        if req <= 0:
            show_error_dialog(self, ValidationError("Cut length must be greater than zero."), title="Roll Cut")
            return
        if req > avail:
            show_error_dialog(
                self,
                ValidationError(
                    f"Requested {format_qty_milli(req, decimal_places=3, is_continuous=True)} exceeds available "
                    f"{format_qty_milli(avail, decimal_places=3, is_continuous=True)} on {roll['roll_code']}."
                ),
                title="Insufficient Roll Length",
            )
            return
        self.selected_roll = roll
        self.cut_length_milli = req
        self.accept()


class POSScreen(QWidget):
    """SCR-02: High-speed POS billing counter with deterministic calculation, keyboard Enter-chain, & Quick Catalogue."""

    def __init__(
        self,
        *,
        auth_service: AuthService,
        settings_service: SettingsService,
        product_service: ProductService,
        inventory_service: InventoryService,
        hold_service: HoldService,
        actor_ctx: SecurityContext,
        order_service: OrderService | None = None,
        on_checkout_requested: Callable[[CartState, CartCalculation], bool] | None = None,
        on_select_customer_requested: Callable[[CartState], tuple[int, str, int | None] | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.product_service = product_service
        self.inventory_service = inventory_service
        self.hold_service = hold_service
        self.order_service = order_service
        self.actor_ctx = actor_ctx
        self.on_checkout_requested = on_checkout_requested
        self.on_select_customer_requested = on_select_customer_requested

        self.cart = CartState(
            price_tier=str(self.settings_service.get("pos.default_price_tier") or "RETAIL")
        )
        self.last_calc: CartCalculation = CartCalculator.compute(self.cart)
        self.state_machine = CartFocusStateMachine(
            enter_chain_mode=str(self.settings_service.get("pos.enter_chain_mode") or "PRICE_DISC_BILL"),
            include_qty_disc=bool(self.settings_service.get("pos.enter_chain_include_qty_disc")),
        )
        self._suppress_table_signals = False
        self._quick_grid_loaded = False

        self._build_ui()
        self.settings_service.subscribe(self._on_settings_changed)
        self._apply_live_settings()
        self._refresh_shift_indicator()
        self._reload_quick_catalogue()
        self.refresh_cart_display()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._refresh_shift_indicator()

    def refresh(self) -> None:
        self._refresh_shift_indicator()
        self._reload_quick_catalogue()
        self.refresh_cart_display()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Header Bar
        top_bar = QHBoxLayout()
        self.customer_lbl = QLabel("Customer: Walk-In Customer")
        self.customer_lbl.setStyleSheet("font-weight: bold; color: #0f172a;")
        top_bar.addWidget(self.customer_lbl)

        self.cust_btn = QPushButton("Select Customer (F4)")
        self.cust_btn.setStyleSheet(secondary_button_style())
        self.cust_btn.clicked.connect(self._on_select_customer)
        top_bar.addWidget(self.cust_btn)

        top_bar.addWidget(QLabel("Tier:"))
        self.tier_combo = QComboBox()
        self.tier_combo.addItems(["RETAIL", "WHOLESALE"])
        self.tier_combo.setCurrentText(self.cart.price_tier)
        self.tier_combo.currentTextChanged.connect(self._on_tier_changed)
        top_bar.addWidget(self.tier_combo)

        self.chain_lbl = QLabel("")
        top_bar.addWidget(self.chain_lbl)

        self.shift_badge = QLabel("")
        self.shift_badge.setStyleSheet("padding: 3px 8px; border-radius: 4px; font-weight: 600;")
        top_bar.addWidget(self.shift_badge)

        top_bar.addStretch(1)

        self.quick_grid_toggle = QPushButton("Quick Items")
        self.quick_grid_toggle.setStyleSheet(secondary_button_style())
        self.quick_grid_toggle.setCheckable(True)
        self.quick_grid_toggle.setChecked(True)
        self.quick_grid_toggle.toggled.connect(self._on_toggle_quick_grid)
        top_bar.addWidget(self.quick_grid_toggle)

        self.hold_btn = QPushButton("Hold (F6)")
        self.hold_btn.setStyleSheet(secondary_button_style())
        self.hold_btn.clicked.connect(self._on_hold_cart)
        top_bar.addWidget(self.hold_btn)

        self.resume_btn = QPushButton("Resume (F7)")
        self.resume_btn.setStyleSheet(secondary_button_style())
        self.resume_btn.clicked.connect(self._on_resume_cart)
        top_bar.addWidget(self.resume_btn)

        clear_btn = QPushButton("Clear Cart")
        clear_btn.setStyleSheet(danger_button_style())
        clear_btn.clicked.connect(self._on_clear_cart)
        top_bar.addWidget(clear_btn)
        root.addLayout(top_bar)

        # Scan / Search Bar (S0)
        scan_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Scan Barcode or Product Code (1001), or type name (Down/Enter) — Ctrl+F..."
        )
        self.search_input.returnPressed.connect(self._on_search_enter)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        self.search_input.installEventFilter(self)
        scan_row.addWidget(self.search_input, 4)

        add_btn = QPushButton("Add Item")
        add_btn.setStyleSheet(primary_button_style())
        add_btn.clicked.connect(self._on_search_enter)
        scan_row.addWidget(add_btn)

        self.quick_item_btn = QPushButton("+ Quick Item (Ctrl+Q)")
        self.quick_item_btn.setStyleSheet(secondary_button_style() + "QPushButton { font-weight: 600; color: #4f46e5 !important; }")
        self.quick_item_btn.clicked.connect(self._on_quick_custom_item)
        scan_row.addWidget(self.quick_item_btn)
        QShortcut(QKeySequence("Ctrl+Q"), self, activated=self._on_quick_custom_item)
        root.addLayout(scan_row)

        self.search_results = QListWidget()
        self.search_results.setMaximumHeight(120)
        self.search_results.setVisible(False)
        self.search_results.itemDoubleClicked.connect(self._on_pick_search_item)
        self.search_results.installEventFilter(self)
        root.addWidget(self.search_results)

        # Main 3-way Splitter: [Quick Catalogue Panel] | Cart Grid | Bill Summary Rail
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Quick-Tap Catalogue Panel (sorted by sort_order ASC)
        self.quick_panel = QFrame()
        self.quick_panel.setMinimumWidth(240)
        self.quick_panel.setMaximumWidth(360)
        self.quick_panel.setStyleSheet(
            "QFrame { background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; }"
        )
        q_lay = QVBoxLayout(self.quick_panel)
        q_lay.setContentsMargins(6, 6, 6, 6)

        q_head = QHBoxLayout()
        q_head.addWidget(QLabel("Quick Catalogue"))
        self.quick_cat_combo = QComboBox()
        self.quick_cat_combo.currentIndexChanged.connect(lambda: self._reload_quick_catalogue())
        q_head.addWidget(self.quick_cat_combo, 1)
        q_lay.addLayout(q_head)

        self.quick_scroll = QScrollArea()
        self.quick_scroll.setWidgetResizable(True)
        self.quick_scroll.setStyleSheet("background-color: #ffffff; border: none;")
        if hasattr(self.quick_scroll, "viewport") and self.quick_scroll.viewport() is not None:
            self.quick_scroll.viewport().setStyleSheet("background-color: #ffffff;")
        self.quick_scroll_inner = QWidget()
        self.quick_scroll_inner.setStyleSheet("background-color: #ffffff;")
        self.quick_grid = QGridLayout(self.quick_scroll_inner)
        self.quick_grid.setSpacing(6)
        self.quick_scroll.setWidget(self.quick_scroll_inner)
        q_lay.addWidget(self.quick_scroll, 1)
        splitter.addWidget(self.quick_panel)

        # Center Cart Table
        self.cart_table = QTableWidget(0, 8)
        self.cart_table.setHorizontalHeaderLabels([
            "Code",
            "Product",
            "Unit",
            "Qty",
            "Unit Price",
            "Line Disc",
            "Line Total",
            "Actions",
        ])
        hdr = self.cart_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col_idx in range(2, 8):
            hdr.setSectionResizeMode(col_idx, QHeaderView.ResizeMode.ResizeToContents)

        self.cart_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.cart_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cart_table.customContextMenuRequested.connect(self._on_cart_context_menu)
        self.cart_table.setItemDelegate(
            AutoSelectDelegate(
                enabled_fn=lambda: bool(self.settings_service.get("ui.auto_select_numeric_inputs")),
                parent=self.cart_table,
            )
        )
        self.cart_table.cellChanged.connect(self._on_cart_cell_changed)
        splitter.addWidget(self.cart_table)

        # Right Summary Rail
        rail = QGroupBox("Bill Summary")
        rail.setMinimumWidth(295)
        rlayout = QVBoxLayout(rail)
        form = QFormLayout()

        self.subtotal_lbl = QLabel("Rs. 0")
        self.line_disc_lbl = QLabel("Rs. 0")
        self.tax_lbl = QLabel("Rs. 0")

        disc_row = QHBoxLayout()
        self.order_disc_mode = QComboBox()
        self.order_disc_mode.addItems(["FIXED", "PCT"])
        self.order_disc_mode.currentIndexChanged.connect(self._on_order_discount_changed)
        self.order_disc_input = QLineEdit("0")
        self.order_disc_input.installEventFilter(
            AutoSelectEventFilter(
                enabled_fn=lambda: bool(self.settings_service.get("ui.auto_select_numeric_inputs")),
                parent=self.order_disc_input,
            )
        )
        self.order_disc_input.textChanged.connect(self._on_order_discount_live_text)
        self.order_disc_input.returnPressed.connect(self._on_order_discount_enter)
        disc_row.addWidget(self.order_disc_mode)
        disc_row.addWidget(self.order_disc_input)

        self.order_disc_val_lbl = QLabel("Rs. 0")
        self.grand_total_lbl = QLabel("Rs. 0")
        self.grand_total_lbl.setStyleSheet("font-size: 22px; font-weight: bold;")

        form.addRow("Subtotal:", self.subtotal_lbl)
        form.addRow("Line Discounts:", self.line_disc_lbl)
        form.addRow("Order Disc (S3):", disc_row)
        form.addRow("Order Disc Amt:", self.order_disc_val_lbl)
        form.addRow("GRAND TOTAL:", self.grand_total_lbl)
        rlayout.addLayout(form)

        self.warning_lbl = QLabel("")
        self.warning_lbl.setWordWrap(True)
        self.warning_lbl.setStyleSheet("color: #B45309; font-weight: 600;")
        rlayout.addWidget(self.warning_lbl)
        rlayout.addStretch(1)

        self.checkout_btn = QPushButton("Checkout / Bill (F8)")
        self.checkout_btn.setMinimumHeight(48)
        self.checkout_btn.setStyleSheet(
            success_button_style() + "QPushButton { font-size: 16px; font-weight: bold; border-radius: 8px; }"
        )
        self.checkout_btn.clicked.connect(self._on_checkout)
        rlayout.addWidget(self.checkout_btn)
        splitter.addWidget(rail)

        splitter.setSizes([250, 620, 300])
        root.addWidget(splitter, 1)

        self.focus_controller = CartFocusController(
            host_widget=self,
            search_input=self.search_input,
            cart_table=self.cart_table,
            order_discount_input=self.order_disc_input,
            state_machine=self.state_machine,
            on_open_checkout=self._on_checkout,
            parent=self,
        )

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if watched is self.search_input and key == Qt.Key.Key_Down and self.search_results.isVisible():
                if self.search_results.count() > 0:
                    self.search_results.setFocus()
                    self.search_results.setCurrentRow(0)
                    return True
            if watched is self.search_results:
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    cur = self.search_results.currentItem()
                    if cur is not None:
                        self._on_pick_search_item(cur)
                        return True
                elif key == Qt.Key.Key_Escape:
                    self.search_results.setVisible(False)
                    self._focus_search()
                    return True
        return super().eventFilter(watched, event)

    def _on_settings_changed(self, _changed_keys: list[str]) -> None:
        self._apply_live_settings()
        self.refresh_cart_display()

    def _apply_live_settings(self) -> None:
        mode = str(self.settings_service.get("pos.enter_chain_mode") or "PRICE_DISC_BILL")
        incl = bool(self.settings_service.get("pos.enter_chain_include_qty_disc"))
        self.state_machine.configure(enter_chain_mode=mode, include_qty_disc=incl)
        self.chain_lbl.setText(f"[{mode}]")
        self.focus_controller.bind_shortcuts(
            {
                str(self.settings_service.get("keys.focus_search") or "Ctrl+F"): self._focus_search,
                str(self.settings_service.get("keys.select_customer") or "F4"): self._on_select_customer,
                str(self.settings_service.get("keys.hold_sale") or "F6"): self._on_hold_cart,
                str(self.settings_service.get("keys.resume_sale") or "F7"): self._on_resume_cart,
                str(self.settings_service.get("keys.checkout") or "F8"): self._on_checkout,
                "Ctrl+D": lambda: self.focus_controller.apply_stage_focus(
                    self.state_machine.focus_order_discount(has_cart_items=bool(self.cart.lines))
                ),
                "Esc": self._on_escape,
            }
        )

    def _refresh_shift_indicator(self) -> None:
        try:
            ws_id = self.settings_service.workstation.workstation_id
            with self.inventory_service.db.read_only() as conn:
                shift = SalesRepository().get_open_shift_for_workstation(conn, ws_id)
            if shift is not None:
                self.shift_badge.setText(f"Shift #{shift['id']} OPEN")
                self.shift_badge.setStyleSheet(
                    "background: #DCFCE7; color: #166534; padding: 3px 8px; border-radius: 4px; font-weight: 600;"
                )
            else:
                self.shift_badge.setText("Shift: NOT OPEN (Sales Allowed)")
                self.shift_badge.setStyleSheet(
                    "background: #FEF3C7; color: #92400E; padding: 3px 8px; border-radius: 4px; font-weight: 600;"
                )
        except Exception:  # noqa: BLE001
            self.shift_badge.setText("")

    def _on_toggle_quick_grid(self, checked: bool) -> None:
        self.quick_panel.setVisible(checked)
        if checked and not self._quick_grid_loaded:
            self._reload_quick_catalogue()

    def _populate_quick_categories(self) -> None:
        if self.quick_cat_combo.count() > 0:
            return
        self.quick_cat_combo.blockSignals(True)
        self.quick_cat_combo.clear()
        self.quick_cat_combo.addItem("All Categories", None)
        try:
            for c in self.product_service.list_categories(active_only=True):
                self.quick_cat_combo.addItem(str(c["name"]), int(c["id"]))
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.quick_cat_combo.blockSignals(False)

    def _reload_quick_catalogue(self) -> None:
        self._populate_quick_categories()
        while self.quick_grid.count() > 0:
            it = self.quick_grid.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()

        cat_id = self.quick_cat_combo.currentData()
        try:
            variants = self.product_service.search_variants(
                self.actor_ctx,
                category_id=int(cat_id) if cat_id is not None else None,
                limit=48,
            )
        except Exception:  # noqa: BLE001
            variants = []

        if not variants:
            empty_lbl = QLabel("No items in this category.\nClick '+ Quick Item (Ctrl+Q)' to add custom items.")
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setStyleSheet("color: #64748b; font-size: 12px; padding: 24px 8px; background: transparent;")
            self.quick_grid.addWidget(empty_lbl, 0, 0, 1, 2)
            self._quick_grid_loaded = True
            return

        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        for idx, v in enumerate(variants):
            price_key = "wholesale_price_paisa" if self.cart.price_tier == "WHOLESALE" else "retail_price_paisa"
            pr = format_money_pkr(int(v.get(price_key) or v["retail_price_paisa"]), symbol=sym, decimals=dec)
            sig = f" ({v['attribute_signature']})" if v.get("attribute_signature") else ""
            short = str(v["short_name"] or v["name_en"])[:24]
            btn = QPushButton(f"{short}{sig[:16]}\n#{v['sku']} • {pr}")
            btn.setMinimumHeight(52)
            btn.setStyleSheet(
                "QPushButton { background-color: #ffffff; color: #0f172a; border: 1px solid #cbd5e1; border-radius: 6px; text-align: left; padding: 4px 8px; font-size: 11px; font-weight: 500; }"
                "QPushButton:hover { background-color: #eef2ff; border-color: #6366f1; color: #4338ca; }"
                "QPushButton:pressed { background-color: #e0e7ff; }"
            )
            btn.clicked.connect(lambda _c=False, row_v=v: self._add_variant_to_cart(row_v))
            self.quick_grid.addWidget(btn, idx // 2, idx % 2)
        self.quick_grid.setRowStretch((len(variants) + 1) // 2 + 1, 1)
        self._quick_grid_loaded = True

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if self.cart_table.hasFocus() and self.cart_table.state() == QAbstractItemView.State.NoState:
            row = self.cart_table.currentRow()
            if row >= 0:
                if event.key() == Qt.Key.Key_Delete:
                    self._remove_cart_row(row)
                    return
                if event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                    self._nudge_qty(row, 1000)
                    return
                if event.key() == Qt.Key.Key_Minus:
                    self._nudge_qty(row, -1000)
                    return
        super().keyPressEvent(event)

    def _focus_search(self) -> None:
        self.focus_controller.apply_stage_focus(self.state_machine.focus_search())

    def _on_escape(self) -> None:
        self.search_results.setVisible(False)
        next_stage = self.state_machine.on_escape()
        self.focus_controller.apply_stage_focus(next_stage)

    def _on_search_text_changed(self, text: str) -> None:
        q = text.strip()
        if len(q) < 2:
            self.search_results.setVisible(False)
            return
        rows = self.product_service.search_variants(self.actor_ctx, query=q, limit=12)
        self.search_results.clear()
        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)
        for v in rows:
            price_key = "wholesale_price_paisa" if self.cart.price_tier == "WHOLESALE" else "retail_price_paisa"
            pr = format_money_pkr(int(v.get(price_key) or v["retail_price_paisa"]), symbol=sym, decimals=dec)
            lbl = f"{v['sku']}  |  {v['name_en']}  {v['attribute_signature']}  |  {pr}"
            item = QListWidgetItem(lbl)
            item.setData(Qt.ItemDataRole.UserRole, int(v["id"]))
            self.search_results.addItem(item)
        self.search_results.setVisible(len(rows) > 0)

    def _on_pick_search_item(self, item: QListWidgetItem) -> None:
        vid = int(item.data(Qt.ItemDataRole.UserRole))
        v = self.product_service.get_variant(self.actor_ctx, vid)
        self.search_results.setVisible(False)
        self.search_input.clear()
        self._add_variant_to_cart(v)

    def _on_search_enter(self) -> None:
        q = self.search_input.text().strip()
        if not q:
            if self.cart.lines:
                stage = self.state_machine.on_enter_from_empty_search(has_cart_items=True)
                self.focus_controller.apply_stage_focus(stage)
            return
        try:
            v = self.product_service.find_by_scan(self.actor_ctx, q)
            self.search_results.setVisible(False)
            self.search_input.clear()
            self._add_variant_to_cart(v)
        except ProductNotFoundError:
            if self.search_results.count() > 0:
                self._on_pick_search_item(self.search_results.item(0))
            else:
                QMessageBox.information(self, "Not Found", f"No product found for '{q}'.")

    def _roll_usage_in_cart(self, *, exclude_index: int | None = None) -> dict[int, int]:
        usage: dict[int, int] = {}
        for idx, ln in enumerate(self.cart.lines):
            if exclude_index is not None and idx == exclude_index:
                continue
            if ln.roll_id is not None:
                usage[ln.roll_id] = usage.get(ln.roll_id, 0) + ln.qty_milli
        return usage

    def _on_quick_custom_item(self) -> None:
        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dlg = QuickCustomItemDialog(currency_symbol=sym, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.name_edit.text().strip() or "General Item"
        qty = dlg.qty_spin.value()
        unit = dlg.unit_combo.currentText()
        rate_paisa = dlg.price_spin.value() * 100
        try:
            var_row = self.product_service.get_or_create_quick_item(
                self.actor_ctx,
                name=name,
                price_paisa=rate_paisa,
                unit_code=unit,
            )
            self._add_variant_to_cart(var_row, qty_milli=qty * 1000, price_paisa=rate_paisa)
        except Exception as exc:
            show_error_dialog(self, exc, title="Quick Item Error")

    def _add_variant_to_cart(
        self,
        v: dict[str, Any],
        *,
        qty_milli: int = 1000,
        price_paisa: int | None = None,
    ) -> None:
        vid = int(v["id"])
        if price_paisa is not None:
            effective_price = price_paisa
            min_price = 0
        else:
            price_res = self.product_service.resolve_variant_price(
                self.actor_ctx,
                variant_id=vid,
                tier=self.cart.price_tier,
                price_list_id=self.cart.price_list_id,
            )
            effective_price = price_res.effective_price_paisa
            min_price = price_res.min_price_paisa

        roll_id: int | None = None
        roll_code = ""

        if v.get("item_type") == "ROLL_FABRIC":
            rolls = self.inventory_service.list_rolls(self.actor_ctx, variant_id=vid, include_exhausted=False)
            if not rolls:
                QMessageBox.warning(self, "No Active Rolls", "No active or remnant rolls available for this fabric.")
                return
            dlg = _RollCutDialog(
                variant=v,
                rolls=rolls,
                in_cart_roll_usage_milli=self._roll_usage_in_cart(),
                parent=self,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted or dlg.selected_roll is None:
                return
            roll_id = int(dlg.selected_roll["id"])
            roll_code = str(dlg.selected_roll["roll_code"])
            qty_milli = dlg.cut_length_milli

        line = CartLine(
            variant_id=vid,
            sku=str(v["sku"]),
            product_name=str(v.get("name_en") or v.get("name", "Product")),
            product_name_urdu=str(v.get("name_urdu") or ""),
            attribute_signature=str(v.get("attribute_signature") or ""),
            item_type=str(v.get("item_type") or "STANDARD"),
            unit_id=int(v.get("base_unit_id") or v.get("unit_id") or 1),
            unit_code=str(v.get("unit_code") or "PCS"),
            is_continuous=bool(v.get("is_continuous", False)),
            decimal_places=int(v.get("decimal_places", 0)),
            roll_id=roll_id,
            roll_code=roll_code,
            qty_milli=qty_milli,
            unit_rate_paisa=effective_price,
            catalog_unit_rate_paisa=effective_price,
            min_price_paisa=min_price,
            enforce_min_price=bool(v.get("enforce_min_price", False)),
            wac_cost_paisa=int(v.get("wac_cost_paisa") or 0),
            tax_rate_bps=int(v.get("tax_rate_bps") or 0),
            tax_mode=str(v.get("tax_mode") or "EXCLUSIVE"),
        )
        policy = str(self.settings_service.get("pos.duplicate_scan_increment") or "INCREMENT_QTY")
        added = self.cart.add_or_increment_line(line, duplicate_policy=policy)
        line_idx = self.cart.lines.index(added)
        self.refresh_cart_display()

        self.search_input.setFocus()
        self.search_input.selectAll()

    def _validate_roll_qty(self, row: int, new_qty_milli: int) -> None:
        line = self.cart.lines[row]
        if line.roll_id is None:
            return
        rolls = self.inventory_service.list_rolls(self.actor_ctx, variant_id=line.variant_id, include_exhausted=False)
        roll = next((r for r in rolls if int(r["id"]) == line.roll_id), None)
        if roll is None:
            return
        usage_other = self._roll_usage_in_cart(exclude_index=row).get(line.roll_id, 0)
        avail = max(0, int(roll["remaining_length_milli"]) - usage_other)
        if new_qty_milli > avail:
            raise ValidationError(
                f"Cut length {format_qty_milli(new_qty_milli, decimal_places=3, is_continuous=True)} exceeds "
                f"remaining {format_qty_milli(avail, decimal_places=3, is_continuous=True)} on roll {line.roll_code}."
            )

    def _nudge_qty(self, row: int, delta_milli: int) -> None:
        if not (0 <= row < len(self.cart.lines)):
            return
        line = self.cart.lines[row]
        new_q = line.qty_milli + delta_milli
        if new_q <= 0:
            self._remove_cart_row(row)
            return
        try:
            self._validate_roll_qty(row, new_q)
            line.qty_milli = new_q
            self.refresh_cart_display()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Quantity Update Error")

    def _parse_line_discount(self, raw: str) -> tuple[str, int]:
        txt = raw.strip()
        if not txt or txt == "0":
            return "FIXED", 0
        if txt.endswith("%"):
            pct = Decimal(txt[:-1].strip() or "0")
            if pct < 0 or pct > 100:
                raise ValidationError("Percentage discount must be between 0% and 100%.")
            return "PCT", int((pct * Decimal("100")).quantize(Decimal("1")))
        return "FIXED", pkr_to_paisa(txt)

    def _authorize_below_min_price(self, line: CartLine) -> bool:
        enforce_global = bool(self.settings_service.get("prod.enforce_min_price"))
        if not (enforce_global and line.enforce_min_price and line.min_price_paisa > 0):
            return True
        if self.actor_ctx.has_permission("pos.override_price"):
            line.override_approver_id = self.actor_ctx.user_id
            return True
        dlg = ManagerPinDialog(
            self.auth_service,
            action_label=f"Price below minimum ({line.sku})",
            required_permission="pos.override_price",
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.approver_ctx is not None:
            line.override_approver_id = dlg.approver_ctx.user_id
            return True
        return False

    def _on_cart_cell_changed(self, row: int, col: int) -> None:
        if self._suppress_table_signals or not (0 <= row < len(self.cart.lines)):
            return
        line = self.cart.lines[row]
        item = self.cart_table.item(row, col)
        if item is None:
            return
        raw = item.text().strip()
        try:
            if col == CartFocusController.COL_QTY:
                new_qty_milli = to_milli(raw)
                if new_qty_milli <= 0:
                    raise ValidationError("Quantity must be greater than zero.")
                self._validate_roll_qty(row, new_qty_milli)
                line.qty_milli = new_qty_milli
                self.state_machine.active_line_index = row
                self.state_machine.stage = WorkflowStage.QTY
            elif col == CartFocusController.COL_PRICE:
                new_rate = pkr_to_paisa(raw)
                if new_rate < line.min_price_paisa and not self._authorize_below_min_price(line):
                    self.refresh_cart_display()
                    return
                line.unit_rate_paisa = new_rate
                line.price_override = new_rate != line.catalog_unit_rate_paisa
                if not line.price_override:
                    line.override_approver_id = None
                self.state_machine.active_line_index = row
                self.state_machine.stage = WorkflowStage.UNIT_PRICE
            elif col == CartFocusController.COL_DISC:
                d_mode, d_val = self._parse_line_discount(raw)
                line.line_disc_mode = d_mode
                line.line_disc_value = d_val
                self.state_machine.active_line_index = row
                self.state_machine.stage = WorkflowStage.LINE_DISC
            else:
                return
            self.refresh_cart_display()
            next_stage = self.state_machine.on_stage_enter_commit(valid=True)
            self.focus_controller.apply_stage_focus(next_stage)
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Cart Edit Error")
            self.refresh_cart_display()

    def _on_cart_context_menu(self, pos) -> None:
        row = self.cart_table.rowAt(pos.y())
        if not (0 <= row < len(self.cart.lines)):
            return
        line = self.cart.lines[row]
        menu = QMenu(self)

        act_inc = QAction("Increase Qty (+1)", self)
        act_inc.triggered.connect(lambda: self._nudge_qty(row, 1000))
        act_dec = QAction("Decrease Qty (-1)", self)
        act_dec.triggered.connect(lambda: self._nudge_qty(row, -1000))
        act_qty = QAction("Edit Quantity...", self)
        act_qty.triggered.connect(lambda: self._prompt_edit_cell(row, CartFocusController.COL_QTY))
        act_price = QAction("Edit Unit Price...", self)
        act_price.triggered.connect(lambda: self._prompt_edit_cell(row, CartFocusController.COL_PRICE))
        act_disc = QAction("Apply Line Discount (% or Rs.)...", self)
        act_disc.triggered.connect(lambda: self._prompt_line_discount(row))

        menu.addAction(act_inc)
        menu.addAction(act_dec)
        menu.addSeparator()
        menu.addAction(act_qty)
        menu.addAction(act_price)
        menu.addAction(act_disc)

        if line.item_type == "ROLL_FABRIC":
            act_roll = QAction("Change Thaan Roll / Cut Length...", self)
            act_roll.triggered.connect(lambda: self._change_line_roll(row))
            menu.addAction(act_roll)

        if line.price_override:
            act_reset = QAction("Reset to Catalog Price", self)
            act_reset.triggered.connect(lambda: self._reset_line_price(row))
            menu.addAction(act_reset)

        menu.addSeparator()
        act_rem = QAction("Remove Line (Del)", self)
        act_rem.triggered.connect(lambda: self._remove_cart_row(row))
        menu.addAction(act_rem)
        menu.exec(self.cart_table.viewport().mapToGlobal(pos))

    def _prompt_edit_cell(self, row: int, col: int) -> None:
        if not (0 <= row < self.cart_table.rowCount()):
            return
        self.cart_table.setCurrentCell(row, col)
        it = self.cart_table.item(row, col)
        if it is not None:
            self.cart_table.editItem(it)

    def _prompt_line_discount(self, row: int) -> None:
        if not (0 <= row < len(self.cart.lines)):
            return
        line = self.cart.lines[row]
        cur = (
            f"{Decimal(line.line_disc_value) / Decimal('100')}%"
            if line.line_disc_mode == "PCT"
            else str(paisa_to_decimal_pkr(line.line_disc_value))
        )
        raw, ok = QInputDialog.getText(
            self,
            f"Line Discount — {line.sku}",
            "Enter discount in PKR (e.g. 200) or Percentage (e.g. 10%):",
            text=cur,
        )
        if not ok:
            return
        try:
            mode, val = self._parse_line_discount(raw)
            line.line_disc_mode = mode
            line.line_disc_value = val
            self.refresh_cart_display()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Line Discount Error")

    def _change_line_roll(self, row: int) -> None:
        if not (0 <= row < len(self.cart.lines)):
            return
        line = self.cart.lines[row]
        v = self.product_service.get_variant(self.actor_ctx, line.variant_id)
        rolls = self.inventory_service.list_rolls(self.actor_ctx, variant_id=line.variant_id, include_exhausted=False)
        if not rolls:
            QMessageBox.warning(self, "No Active Rolls", "No active or remnant rolls available.")
            return
        dlg = _RollCutDialog(
            variant=v,
            rolls=rolls,
            in_cart_roll_usage_milli=self._roll_usage_in_cart(exclude_index=row),
            initial_roll_id=line.roll_id,
            initial_qty_milli=line.qty_milli,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_roll is not None:
            line.roll_id = int(dlg.selected_roll["id"])
            line.roll_code = str(dlg.selected_roll["roll_code"])
            line.qty_milli = dlg.cut_length_milli
            self.refresh_cart_display()

    def _reset_line_price(self, row: int) -> None:
        if not (0 <= row < len(self.cart.lines)):
            return
        line = self.cart.lines[row]
        line.unit_rate_paisa = line.catalog_unit_rate_paisa
        line.price_override = False
        line.override_approver_id = None
        self.refresh_cart_display()

    def _remove_cart_row(self, row: int) -> None:
        self.cart.remove_line(row)
        self.refresh_cart_display()
        self._focus_search()

    def _sync_order_discount_from_widgets(self) -> bool:
        raw = self.order_disc_input.text().strip() or "0"
        mode = self.order_disc_mode.currentText()
        self.cart.order_disc_mode = mode
        try:
            if mode == "PCT":
                self.cart.order_disc_value = max(0, int((Decimal(raw) * Decimal("100")).quantize(Decimal("1"))))
            else:
                self.cart.order_disc_value = max(0, pkr_to_paisa(raw))
            return True
        except Exception:
            return False

    def _on_order_discount_live_text(self) -> None:
        if self._sync_order_discount_from_widgets():
            self.refresh_cart_display()

    def _on_order_discount_changed(self) -> None:
        self._sync_order_discount_from_widgets()
        self.refresh_cart_display()

    def _on_order_discount_enter(self) -> None:
        try:
            raw = self.order_disc_input.text().strip() or "0"
            mode = self.order_disc_mode.currentText()
            self.cart.order_disc_mode = mode
            if mode == "PCT":
                self.cart.order_disc_value = int((Decimal(raw) * Decimal("100")).quantize(Decimal("1")))
            else:
                self.cart.order_disc_value = pkr_to_paisa(raw)
            self.refresh_cart_display()

            if self.last_calc.exceeds_max_discount_cap:
                QMessageBox.warning(self, "Discount Limit Exceeded", "Discount exceeds store maximum discount %.")
                return
            if self.last_calc.requires_discount_pin and not self.actor_ctx.has_permission("pos.approve_discount"):
                dlg = ManagerPinDialog(
                    self.auth_service,
                    action_label="Approve Discount Above Cashier Cap",
                    required_permission="pos.approve_discount",
                    parent=self,
                )
                if dlg.exec() != QDialog.DialogCode.Accepted or dlg.approver_ctx is None:
                    return
                self.cart.discount_approver_id = dlg.approver_ctx.user_id
            if self.last_calc.requires_discount_reason:
                reason, ok = QInputDialog.getText(
                    self, "Discount Reason", "Reason required for large discount:", text=self.cart.discount_reason
                )
                if not ok or not reason.strip():
                    return
                self.cart.discount_reason = reason.strip()

            self.refresh_cart_display()
            self.state_machine.stage = WorkflowStage.ORDER_DISCOUNT
            next_stage = self.state_machine.on_stage_enter_commit(valid=True)
            self.focus_controller.apply_stage_focus(next_stage)
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Discount Error")

    def _check_stock_warnings(self) -> list[str]:
        warnings: list[str] = []
        if bool(self.settings_service.get("pos.allow_negative_stock")):
            return warnings
        qty_by_variant: dict[int, int] = {}
        sku_by_variant: dict[int, str] = {}
        type_by_variant: dict[int, str] = {}
        for ln in self.cart.lines:
            if ln.item_type in ("SERVICE", "ROLL_FABRIC"):
                continue
            qty_by_variant[ln.variant_id] = qty_by_variant.get(ln.variant_id, 0) + ln.qty_milli
            sku_by_variant[ln.variant_id] = ln.sku
            type_by_variant[ln.variant_id] = ln.item_type

        for vid, req_milli in qty_by_variant.items():
            try:
                if type_by_variant[vid] == "VIRTUAL_BUNDLE":
                    with self.inventory_service.db.read_only() as conn:
                        avail = self.inventory_service.get_virtual_bundle_available_milli(conn, vid)
                else:
                    avail = self.inventory_service.get_stock_balance(vid, location_code="SELLABLE")["available_milli"]
                if req_milli > avail:
                    warnings.append(
                        f"Low stock SKU {sku_by_variant[vid]}: need {format_qty_milli(req_milli)}, avail {format_qty_milli(avail)}."
                    )
            except Exception:  # noqa: BLE001
                continue
        return warnings

    def refresh_cart_display(self) -> None:
        cashier_cap = Decimal(str(self.settings_service.get("disc.cashier_max_pct") or "5.0"))
        max_cap = Decimal(str(self.settings_service.get("disc.max_total_discount_pct") or "25.0"))
        reason_thresh = int(self.settings_service.get("disc.require_reason_above_paisa") or 500000)
        enforce_min = bool(self.settings_service.get("prod.enforce_min_price"))

        self.last_calc = CartCalculator.compute(
            self.cart,
            cashier_max_disc_pct=cashier_cap,
            max_total_disc_pct=max_cap,
            require_reason_above_paisa=reason_thresh,
            enforce_min_price_global=enforce_min,
        )

        sym = str(self.settings_service.get("reg.currency_symbol") or "Rs.")
        dec = int(self.settings_service.get("reg.currency_decimals") or 0)

        self._suppress_table_signals = True
        try:
            self.cart_table.setRowCount(len(self.last_calc.lines))
            for idx, cl in enumerate(self.last_calc.lines):
                ln = cl.source
                title = f"{ln.product_name} ({ln.attribute_signature})" if ln.attribute_signature else ln.product_name
                if ln.roll_code:
                    title += f" [Roll {ln.roll_code}]"
                if ln.price_override:
                    title += " *"

                disc_text = (
                    f"{Decimal(ln.line_disc_value) / Decimal('100'):g}%"
                    if ln.line_disc_mode == "PCT" and ln.line_disc_value > 0
                    else (
                        str(int(paisa_to_decimal_pkr(cl.line_disc_paisa)))
                        if dec == 0
                        else str(paisa_to_decimal_pkr(cl.line_disc_paisa))
                    )
                )

                for c_idx, text, editable in (
                    (0, ln.sku, False),
                    (1, title, False),
                    (2, ln.unit_code, False),
                    (3, format_qty_milli(ln.qty_milli, decimal_places=ln.decimal_places, is_continuous=ln.is_continuous), True),
                    (
                        4,
                        str(int(paisa_to_decimal_pkr(ln.unit_rate_paisa)))
                        if dec == 0
                        else str(paisa_to_decimal_pkr(ln.unit_rate_paisa)),
                        True,
                    ),
                    (5, disc_text, True),
                    (6, format_money_pkr(cl.line_total_paisa, symbol=sym, decimals=dec), False),
                ):
                    it = QTableWidgetItem(text)
                    if c_idx in (3, 4, 5, 6):
                        it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if not editable:
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if c_idx == 5 and cl.line_disc_paisa > 0:
                        it.setToolTip(f"Discount deducted: {format_money_pkr(cl.line_disc_paisa, symbol=sym, decimals=dec)}")
                    if cl.below_min_price and c_idx in (1, 4):
                        it.setForeground(QColor("#B91C1C"))
                    self.cart_table.setItem(idx, c_idx, it)

                act_w = QWidget()
                act_l = QHBoxLayout(act_w)
                act_l.setContentsMargins(2, 2, 2, 2)
                act_l.setSpacing(2)
                btn_style = (
                    "QPushButton { background-color: #f1f5f9; color: #0f172a; border: 1px solid #cbd5e1; "
                    "border-radius: 4px; font-weight: bold; font-size: 11px; padding: 2px; } "
                    "QPushButton:hover { background-color: #e2e8f0; border-color: #94a3b8; }"
                )
                del_style = (
                    "QPushButton { background-color: #fef2f2; color: #ef4444; border: 1px solid #fecaca; "
                    "border-radius: 4px; font-weight: bold; font-size: 11px; padding: 2px; } "
                    "QPushButton:hover { background-color: #fee2e2; border-color: #ef4444; }"
                )
                minus_b = QPushButton("-")
                minus_b.setFixedWidth(24)
                minus_b.setStyleSheet(btn_style)
                minus_b.clicked.connect(lambda _chk=False, r=idx: self._nudge_qty(r, -1000))
                plus_b = QPushButton("+")
                plus_b.setFixedWidth(24)
                plus_b.setStyleSheet(btn_style)
                plus_b.clicked.connect(lambda _chk=False, r=idx: self._nudge_qty(r, 1000))
                del_b = QPushButton("X")
                del_b.setFixedWidth(24)
                del_b.setStyleSheet(del_style)
                del_b.clicked.connect(lambda _chk=False, r=idx: self._remove_cart_row(r))
                act_l.addWidget(minus_b)
                act_l.addWidget(plus_b)
                act_l.addWidget(del_b)
                self.cart_table.setCellWidget(idx, 7, act_w)
        finally:
            self._suppress_table_signals = False

        pl_note = f" [Price List #{self.cart.price_list_id}]" if self.cart.price_list_id else ""
        self.customer_lbl.setText(f"Customer: {self.cart.customer_name}{pl_note}")
        self.subtotal_lbl.setText(format_money_pkr(self.last_calc.subtotal_paisa, symbol=sym, decimals=dec))
        self.line_disc_lbl.setText(format_money_pkr(self.last_calc.line_disc_paisa, symbol=sym, decimals=dec))
        self.order_disc_val_lbl.setText(format_money_pkr(self.last_calc.order_disc_paisa, symbol=sym, decimals=dec))
        self.grand_total_lbl.setText(format_money_pkr(self.last_calc.grand_total_paisa, symbol=sym, decimals=dec))

        warnings: list[str] = []
        if self.last_calc.exceeds_max_discount_cap:
            warnings.append("Discount exceeds store maximum cap.")
        elif self.last_calc.requires_discount_pin:
            warnings.append("Manager PIN required for discount above cashier cap.")
        if self.last_calc.requires_min_price_pin:
            warnings.append("Manager PIN required for item below minimum selling price.")
        warnings.extend(self._check_stock_warnings())
        self.warning_lbl.setText("\n".join(warnings))

    def _reprice_cart_lines(self) -> None:
        """Re-resolve catalog unit rates for non-overridden cart lines on tier or customer change."""
        for ln in self.cart.lines:
            price_res = self.product_service.resolve_variant_price(
                self.actor_ctx,
                variant_id=ln.variant_id,
                tier=self.cart.price_tier,
                price_list_id=self.cart.price_list_id,
            )
            ln.catalog_unit_rate_paisa = price_res.effective_price_paisa
            ln.min_price_paisa = price_res.min_price_paisa
            if not ln.price_override:
                ln.unit_rate_paisa = price_res.effective_price_paisa

    def _on_tier_changed(self, tier: str) -> None:
        self.cart.price_tier = tier
        self._reprice_cart_lines()
        self._reload_quick_catalogue()
        self.refresh_cart_display()

    def _on_select_customer(self) -> None:
        res: tuple[int, str, int | None] | None = None
        if self.on_select_customer_requested is not None:
            res = self.on_select_customer_requested(self.cart)
        elif self.order_service is not None:
            dlg = CustomerPickerDialog(
                order_service=self.order_service,
                settings_service=self.settings_service,
                actor_ctx=self.actor_ctx,
                current_customer_id=self.cart.customer_id,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                res = dlg.selected_customer
        else:
            QMessageBox.information(
                self, "Customer Selection", "Order service not attached in this view."
            )
            return

        if res is not None:
            self.cart.customer_id, self.cart.customer_name, self.cart.price_list_id = res
            self._reprice_cart_lines()
            self.refresh_cart_display()

    def _sync_order_disc_widgets_from_cart(self) -> None:
        self.order_disc_mode.blockSignals(True)
        self.order_disc_input.blockSignals(True)
        try:
            self.order_disc_mode.setCurrentText(self.cart.order_disc_mode)
            if self.cart.order_disc_mode == "PCT":
                self.order_disc_input.setText(str(Decimal(self.cart.order_disc_value) / Decimal("100")))
            else:
                self.order_disc_input.setText(str(paisa_to_decimal_pkr(self.cart.order_disc_value)))
        finally:
            self.order_disc_mode.blockSignals(False)
            self.order_disc_input.blockSignals(False)

    def _on_hold_cart(self) -> None:
        if not self.cart.lines:
            return
        label, ok = QInputDialog.getText(
            self, "Hold Sale (F6)", "Reference label (e.g. phone/name):", text=self.cart.customer_name
        )
        if not ok:
            return
        try:
            res = self.hold_service.hold_cart(self.actor_ctx, self.cart, label=label)
            self.cart.clear()
            self._sync_order_disc_widgets_from_cart()
            self.refresh_cart_display()
            self._focus_search()
            QMessageBox.information(self, "Sale Held", f"Cart parked under {res['hold_no']}.")
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Hold Sale")

    def _on_resume_cart(self) -> None:
        try:
            rows = self.hold_service.list_held_carts(self.actor_ctx)
            if not rows:
                QMessageBox.information(self, "No Held Sales", "There are no active held carts.")
                return
            dlg = HeldCartsDialog(rows, parent=self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            if dlg.discard_hold_id is not None:
                self.hold_service.discard_held_cart(self.actor_ctx, hold_id=dlg.discard_hold_id)
                return
            if dlg.selected_hold_id is not None:
                self.cart = self.hold_service.resume_held_cart(self.actor_ctx, hold_id=dlg.selected_hold_id)
                self.tier_combo.blockSignals(True)
                self.tier_combo.setCurrentText(self.cart.price_tier)
                self.tier_combo.blockSignals(False)
                self._sync_order_disc_widgets_from_cart()
                self.refresh_cart_display()
                self._focus_search()
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc, title="Resume Sale")

    def _on_clear_cart(self) -> None:
        self.cart.clear()
        self._sync_order_disc_widgets_from_cart()
        self.refresh_cart_display()
        self._focus_search()

    def _on_checkout(self) -> None:
        if not self.cart.lines:
            QMessageBox.information(self, "Empty Cart", "Scan or add at least one item before checkout.")
            return
        if self.on_checkout_requested is not None:
            completed = self.on_checkout_requested(self.cart, self.last_calc)
            if completed:
                self.cart.clear()
                self._sync_order_disc_widgets_from_cart()
                self.refresh_cart_display()
                self._refresh_shift_indicator()
                self._reload_quick_catalogue()
                next_stage = self.state_machine.on_stage_enter_commit(valid=True)
                self.focus_controller.apply_stage_focus(next_stage)
        else:
            QMessageBox.information(
                self,
                "Checkout Preview",
                f"Grand Total: {self.grand_total_lbl.text()} (Checkout callback not attached).",
            )
