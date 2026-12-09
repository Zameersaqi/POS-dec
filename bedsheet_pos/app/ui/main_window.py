"""Main Application Window Shell hosting all 31 Screens, Top Ribbon Navigation, Switch Cashier, & Idle Auto-Lock."""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from app.ui.animations import AnimatedStackedWidget, show_toast
from app.ui.theme import (
    BORDER_COLOR,
    PRIMARY,
    PRIMARY_HOVER,
    PRIMARY_LIGHT,
    TEXT_MAIN,
    TEXT_MUTED,
    build_application_stylesheet,
)

from app.config.logger import get_logger
from app.config.paths import AppPaths
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.domain.money import format_money_pkr
from app.printing.print_manager import PrintManager
from app.services.auth_service import AuthService, SecurityContext
from app.services.backup_service import BackupService
from app.services.cash_service import CashAndStocktakeService
from app.services.diagnostics_service import DiagnosticsService
from app.services.hold_service import HoldService
from app.services.import_export_service import ImportExportService
from app.services.inventory_service import InventoryService
from app.services.order_service import OrderService
from app.services.product_service import ProductService
from app.services.purchase_service import PurchaseService
from app.services.report_service import ReportService
from app.services.return_service import ReturnService
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.ui.advance_orders import AdvanceOrdersScreen
from app.ui.backup_screen import BackupScreen
from app.ui.cash_shifts import CashShiftsScreen
from app.ui.checkout_dialog import CheckoutDialog
from app.ui.customer_ledger import CustomerLedgerScreen
from app.ui.customers import CustomersScreen
from app.ui.dashboard import DashboardScreen
from app.ui.delivery_screen import DeliveryScreen
from app.ui.diagnostics_screen import DiagnosticsScreen
from app.ui.error_dialog import show_error_dialog
from app.ui.expenses_screen import ExpensesScreen
from app.ui.goods_receipts import GoodsReceiptsScreen
from app.ui.import_wizard import ImportWizardScreen
from app.ui.inventory import InventoryScreen
from app.ui.login_dialog import LoginDialog
from app.ui.maintenance_screen import MaintenanceScreen
from app.ui.pos_screen import POSScreen
from app.ui.pricing_screen import PricingScreen
from app.ui.printer_manager_dialog import PrinterManagerDialog
from app.ui.products import ProductsScreen
from app.ui.purchase_orders import PurchaseOrdersScreen
from app.ui.purchase_returns import PurchaseReturnsScreen
from app.ui.quotations import QuotationsScreen
from app.ui.reports_hub import ReportsHubScreen
from app.ui.returns_screen import ReturnsScreen
from app.ui.rolls_screen import RollsScreen
from app.ui.sales_history import SalesHistoryScreen
from app.ui.settings.settings_center import SettingsCenterWidget
from app.ui.stitching_screen import StitchingScreen
from app.ui.stocktake_screen import StocktakeScreen
from app.ui.supplier_bills import SupplierBillsScreen
from app.ui.suppliers import SuppliersScreen
from app.ui.users_roles import UsersRolesWidget

_logger = get_logger(__name__)

_ROLE_DISPLAY_MAP: dict[str, str] = {
    "OWNER_ADMIN": "Owner Admin",
    "STORE_MANAGER": "Store Manager",
    "CASHIER": "Cashier",
    "INVENTORY_CLERK": "Inventory Clerk",
    "TAILOR": "Tailor / Stitching",
    "ACCOUNTANT": "Accountant / Auditor",
}


def format_role_codes(role_codes: frozenset[str] | set[str] | list[str] | tuple[str, ...]) -> str:
    """Render SecurityContext.role_codes cleanly for human-facing status bars."""
    if not role_codes:
        return "Staff"
    ordered = sorted(str(code).strip() for code in role_codes if str(code).strip())
    labels = [
        _ROLE_DISPLAY_MAP.get(code.upper(), code.replace("_", " ").title())
        for code in ordered
    ]
    return ", ".join(labels) if labels else "Staff"


@dataclass
class AppServices:
    db: DatabaseManager
    paths: AppPaths
    workstation: WorkstationIdentity
    auth_service: AuthService
    settings_service: SettingsService
    product_service: ProductService
    import_service: ImportExportService
    inventory_service: InventoryService
    hold_service: HoldService
    sales_service: SalesService
    print_manager: PrintManager
    purchase_service: PurchaseService
    order_service: OrderService
    return_service: ReturnService
    cash_service: CashAndStocktakeService
    report_service: ReportService
    backup_service: BackupService | None = None
    diagnostics_service: DiagnosticsService | None = None


class _ActivityFilter(QObject):
    def __init__(self, on_activity: Callable[[], None], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cb = on_activity

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() in (
            QEvent.Type.KeyPress,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseMove,
            QEvent.Type.Wheel,
        ):
            self._cb()
        return super().eventFilter(obj, event)


class _OpsPlaceholderScreen(QWidget):
    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lbl = QLabel(title)
        lbl.setStyleSheet("font-size: 16px; font-weight: bold;")
        lay.addWidget(lbl)
        lay.addWidget(QLabel("Module available via Operations Suite (Part 11)."))
        lay.addStretch(1)


class MainWindow(QMainWindow):
    """Unified multi-screen desktop shell with Top Ribbon navigation, switch-cashier lock, and idle auto-lock."""

    def __init__(
        self,
        services: AppServices,
        actor_ctx: SecurityContext,
        *,
        ops_screen_factories: dict[str, Callable[[SecurityContext], QWidget]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.services = services
        self.actor_ctx = actor_ctx
        self.ops_screen_factories = ops_screen_factories or {}
        self._screens: dict[str, QWidget] = {}
        self._factories: dict[str, Callable[[], QWidget]] = {}
        self._screen_category: dict[str, str] = {}
        self._code_to_action: dict[str, Any] = {}
        self._last_activity = monotonic()
        self._locked_modal_open = False

        self.setMinimumSize(1200, 740)
        from PySide6.QtGui import QIcon
        from app.config.paths import get_bundle_base_dir
        ico_path = get_bundle_base_dir() / "assets" / "logo.ico"
        if ico_path.exists():
            self.setWindowIcon(QIcon(str(ico_path)))
        self.setStyleSheet(build_application_stylesheet())
        self._build_chrome()
        self._rebuild_navigation()
        self._bind_global_shortcuts()
        self._install_idle_monitor()
        self._update_status_bar()

    def _build_chrome(self) -> None:
        shop_name = str(self.services.settings_service.get("shop.name") or "Bedsheet POS")
        self.setWindowTitle(f"{shop_name} — Bedsheet POS v3.3")

        tb = QToolBar("Top Bar")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.user_lbl = QLabel()
        self.user_lbl.setStyleSheet(
            f"font-weight: 600; padding: 5px 12px; background-color: {PRIMARY_LIGHT}; "
            f"color: {PRIMARY}; border-radius: 6px; font-size: 12px;"
        )
        tb.addWidget(self.user_lbl)
        tb.addSeparator()

        pos_btn = QPushButton("🛒 POS Counter (F2)")
        pos_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pos_btn.setStyleSheet(
            f"QPushButton {{ background-color: {PRIMARY}; color: #ffffff; font-weight: bold; "
            f"padding: 6px 14px; border-radius: 6px; border: 1px solid {PRIMARY_HOVER}; font-size: 13px; }} "
            f"QPushButton:hover {{ background-color: {PRIMARY_HOVER}; }}"
        )
        pos_btn.clicked.connect(lambda: self.navigate_to("SCR-02"))
        tb.addWidget(pos_btn)

        lock_btn = QPushButton("🔒 Lock Screen")
        lock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        lock_btn.setStyleSheet(
            "QPushButton { background: #ffffff; color: #334155; border: 1px solid #cbd5e1; "
            "padding: 6px 12px; border-radius: 6px; font-weight: 500; } "
            "QPushButton:hover { background: #f8fafc; border-color: #94a3b8; }"
        )
        lock_btn.clicked.connect(lambda: self.lock_or_switch_user(lock_only=True))
        tb.addWidget(lock_btn)

        switch_btn = QPushButton("👤 Switch Cashier")
        switch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        switch_btn.setStyleSheet(
            "QPushButton { background: #ffffff; color: #334155; border: 1px solid #cbd5e1; "
            "padding: 6px 12px; border-radius: 6px; font-weight: 500; } "
            "QPushButton:hover { background: #f8fafc; border-color: #94a3b8; }"
        )
        switch_btn.clicked.connect(lambda: self.lock_or_switch_user(lock_only=False))
        tb.addWidget(switch_btn)

        printer_btn = QPushButton("🖨 Printers (Ctrl+T)")
        printer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        printer_btn.setStyleSheet(
            "QPushButton { background: #ffffff; color: #334155; border: 1px solid #cbd5e1; "
            "padding: 6px 12px; border-radius: 6px; font-weight: 500; } "
            "QPushButton:hover { background: #f8fafc; border-color: #94a3b8; }"
        )
        printer_btn.clicked.connect(lambda: self.navigate_to("SCR-28"))
        tb.addWidget(printer_btn)

        help_btn = QPushButton("❓ Shortcuts (F1)")
        help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        help_btn.setStyleSheet(
            "QPushButton { background: #ffffff; color: #334155; border: 1px solid #cbd5e1; "
            "padding: 6px 12px; border-radius: 6px; font-weight: 500; } "
            "QPushButton:hover { background: #f8fafc; border-color: #94a3b8; }"
        )
        help_btn.clicked.connect(self._show_shortcuts_help)
        tb.addWidget(help_btn)

        central = QWidget()
        vl = QVBoxLayout(central)
        vl.setContentsMargins(8, 6, 8, 8)
        vl.setSpacing(6)

        # Top Category Ribbon Bar
        self.ribbon_bar = QHBoxLayout()
        self.ribbon_bar.setSpacing(6)
        self.category_buttons: dict[str, QPushButton] = {}

        categories = [
            ("Sales & POS", "🛒"),
            ("Inventory & Catalog", "📦"),
            ("Purchasing & Suppliers", "📋"),
            ("Customers & Workshop", "👥"),
            ("Finance & Admin", "📊"),
        ]

        for cat_name, icon in categories:
            btn = QPushButton(f"{icon}  {cat_name} ▾")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ background-color: #ffffff; color: {TEXT_MAIN}; border: 1px solid {BORDER_COLOR}; "
                f"border-radius: 6px; padding: 6px 14px; font-weight: 600; font-size: 13px; }} "
                f"QPushButton:hover {{ background-color: #f1f5f9; border-color: {PRIMARY}; color: {PRIMARY}; }}"
            )
            menu = QMenu(self)
            menu.setStyleSheet(
                f"QMenu {{ background-color: #ffffff; border: 1px solid {BORDER_COLOR}; border-radius: 6px; padding: 4px; font-size: 13px; color: {TEXT_MAIN}; }} "
                f"QMenu::item {{ padding: 6px 20px; border-radius: 4px; }} "
                f"QMenu::item:selected {{ background-color: {PRIMARY_LIGHT}; color: {PRIMARY}; font-weight: 600; }}"
            )
            btn.setMenu(menu)
            self.ribbon_bar.addWidget(btn)
            self.category_buttons[cat_name] = btn

        self.ribbon_bar.addStretch(1)
        vl.addLayout(self.ribbon_bar)

        self.stack = AnimatedStackedWidget()
        vl.addWidget(self.stack, 1)
        self.setCentralWidget(central)

    def _bind_global_shortcuts(self) -> None:
        sc_help = QShortcut(QKeySequence("F1"), self)
        sc_help.activated.connect(self._show_shortcuts_help)
        sc_printers = QShortcut(QKeySequence("Ctrl+T"), self)
        sc_printers.activated.connect(lambda: self.navigate_to("SCR-28"))
        sc_pos = QShortcut(QKeySequence("F2"), self)
        sc_pos.activated.connect(lambda: self.navigate_to("SCR-02"))

    def _show_shortcuts_help(self) -> None:
        QMessageBox.information(
            self,
            "Bedsheet POS — Offline Keyboard Shortcuts",
            "Global:\n"
            "  • F1 — Show Keyboard Shortcuts Help\n"
            "  • F2 — Open POS Counter\n"
            "  • Ctrl+T — Open Printer & Label Manager\n\n"
            "POS Counter (SCR-02):\n"
            "  • Ctrl+F — Focus Barcode / Product Search\n"
            "  • Enter — Advance Price -> Next Line -> Order Discount -> Checkout\n"
            "  • Up / Down / Left / Right — Navigate Cart Cells\n"
            "  • F4 — Select Customer / Tier\n"
            "  • F6 — Hold / Park Sale\n"
            "  • F7 — Resume Held Sale\n"
            "  • F8 — Checkout & Payment Split\n"
            "  • Delete — Remove Selected Cart Line\n\n"
            "Settings & Roles:\n"
            "  • Ctrl+K — Search Settings\n"
            "  • Ctrl+S — Save Changes",
        )

    def _screen_specs(self) -> list[tuple[str, str, str | None, Callable[[], QWidget]]]:
        s = self.services
        ctx = self.actor_ctx

        def make_ops(code: str, fallback_title: str) -> Callable[[], QWidget]:
            fac = self.ops_screen_factories.get(code)
            if fac is not None:
                return lambda: fac(ctx)
            return lambda: _OpsPlaceholderScreen(f"{fallback_title} ({code})")

        return [
            ("SCR-01", "Dashboard", "dashboard.view", lambda: DashboardScreen(
                report_service=s.report_service,
                settings_service=s.settings_service,
                workstation=s.workstation,
                actor_ctx=ctx,
                on_navigate=self.navigate_to,
            )),
            ("SCR-02", "POS Counter", "pos.create_sale", lambda: POSScreen(
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                product_service=s.product_service,
                inventory_service=s.inventory_service,
                hold_service=s.hold_service,
                actor_ctx=ctx,
                order_service=s.order_service,
                on_checkout_requested=self._handle_pos_checkout,
            )),
            ("SCR-03", "Products & SKUs", "products.view", lambda: ProductsScreen(
                product_service=s.product_service,
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                on_open_import=lambda: self.navigate_to("SCR-05"),
                on_open_pricing=lambda: self.navigate_to("SCR-06"),
            )),
            ("SCR-05", "Import Catalogue", "products.import", lambda: ImportWizardScreen(
                import_service=s.import_service, actor_ctx=ctx
            )),
            ("SCR-06", "Pricing & Promos", "products.edit_price", lambda: PricingScreen(
                product_service=s.product_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-07", "Thaan Rolls", "inventory.manage_rolls", lambda: RollsScreen(
                inventory_service=s.inventory_service,
                product_service=s.product_service,
                actor_ctx=ctx,
                print_manager=s.print_manager,
            )),
            ("SCR-08", "Stock & Bundles", "inventory.view", lambda: InventoryScreen(
                inventory_service=s.inventory_service, product_service=s.product_service, actor_ctx=ctx
            )),
            ("SCR-09", "Stocktake", "inventory.stocktake", lambda: StocktakeScreen(
                cash_service=s.cash_service,
                auth_service=s.auth_service,
                actor_ctx=ctx,
                product_service=s.product_service,
            )),
            ("SCR-10", "Purchase Orders", "purchases.create_po", lambda: PurchaseOrdersScreen(
                purchase_service=s.purchase_service,
                product_service=s.product_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
            )),
            ("SCR-11", "Goods Receipts (GRN)", "purchases.receive_grn", lambda: GoodsReceiptsScreen(
                purchase_service=s.purchase_service, product_service=s.product_service, actor_ctx=ctx
            )),
            ("SCR-12", "Supplier Bills", "purchases.post_bill", lambda: SupplierBillsScreen(
                purchase_service=s.purchase_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-13", "Sales History", "pos.reprint", lambda: SalesHistoryScreen(
                sales_service=s.sales_service,
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                print_manager=s.print_manager,
                actor_ctx=ctx,
                on_open_return=self._open_return_for_invoice,
            )),
            ("SCR-14", "Sales Returns", "pos.create_return", lambda: ReturnsScreen(
                sales_service=s.sales_service,
                return_service=s.return_service,
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                print_manager=s.print_manager,
            )),
            ("SCR-15", "Purchase Returns", "purchases.create_return", lambda: PurchaseReturnsScreen(
                purchase_service=s.purchase_service, product_service=s.product_service, actor_ctx=ctx
            )),
            ("SCR-16", "Suppliers", "suppliers.manage", lambda: SuppliersScreen(
                purchase_service=s.purchase_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-17", "Customers", "customers.manage", lambda: CustomersScreen(
                order_service=s.order_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                on_open_ledger=self._open_customer_ledger,
            )),
            ("SCR-18", "Customer Khata", "customers.manage", lambda: CustomerLedgerScreen(
                order_service=s.order_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                print_manager=s.print_manager,
            )),
            ("SCR-19", "Quotations", "pos.create_quote", lambda: QuotationsScreen(
                order_service=s.order_service,
                product_service=s.product_service,
                actor_ctx=ctx,
                print_manager=s.print_manager,
            )),
            ("SCR-20", "Advance Orders", "pos.create_order", lambda: AdvanceOrdersScreen(
                order_service=s.order_service,
                product_service=s.product_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                print_manager=s.print_manager,
            )),
            ("SCR-21", "Stitching Jobs", "orders.manage_stitching", lambda: StitchingScreen(
                order_service=s.order_service,
                product_service=s.product_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                auth_service=s.auth_service,
                print_manager=s.print_manager,
            )),
            ("SCR-22", "Delivery & COD", "orders.manage_delivery", lambda: DeliveryScreen(
                order_service=s.order_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                print_manager=s.print_manager,
            )),
            ("SCR-23", "Cash Shifts", "cash.open_shift", lambda: CashShiftsScreen(
                cash_service=s.cash_service,
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
                print_manager=s.print_manager,
            )),
            ("SCR-24", "Expenses", "expenses.create", lambda: ExpensesScreen(
                cash_service=s.cash_service,
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
            )),
            ("SCR-25", "Reports Hub", "reports.view", lambda: ReportsHubScreen(
                report_service=s.report_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-26", "Users & Roles", "admin.manage_users", lambda: UsersRolesWidget(s.auth_service, ctx)),
            ("SCR-27", "Settings Center", "settings.general", lambda: SettingsCenterWidget(s.settings_service, ctx)),
            ("SCR-29", "Backup & Restore", "admin.backup", (lambda: BackupScreen(backup_service=s.backup_service, actor_ctx=ctx)) if s.backup_service else make_ops("SCR-29", "Backup & Restore")),
            ("SCR-30", "DB Maintenance", "admin.database", (lambda: MaintenanceScreen(backup_service=s.backup_service, actor_ctx=ctx)) if s.backup_service else make_ops("SCR-30", "Database Maintenance")),
            ("SCR-31", "Diagnostics", "admin.diagnostics", (lambda: DiagnosticsScreen(diagnostics_service=s.diagnostics_service, actor_ctx=ctx)) if s.diagnostics_service else make_ops("SCR-31", "Diagnostics & Support Bundle")),
        ]

    def _get_category_for_code(self, code: str) -> str:
        sales_pos = {"SCR-01", "SCR-02", "SCR-13", "SCR-14", "SCR-19", "SCR-20"}
        inventory_cat = {"SCR-03", "SCR-05", "SCR-06", "SCR-07", "SCR-08", "SCR-09"}
        purchasing_sup = {"SCR-10", "SCR-11", "SCR-12", "SCR-15", "SCR-16"}
        customers_wk = {"SCR-17", "SCR-18", "SCR-21", "SCR-22"}
        if code in sales_pos:
            return "Sales & POS"
        elif code in inventory_cat:
            return "Inventory & Catalog"
        elif code in purchasing_sup:
            return "Purchasing & Suppliers"
        elif code in customers_wk:
            return "Customers & Workshop"
        else:
            return "Finance & Admin"

    def _rebuild_navigation(self) -> None:
        for btn in self.category_buttons.values():
            menu = btn.menu()
            if menu is not None:
                menu.clear()

        while self.stack.count() > 0:
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()

        self._screens.clear()
        self._factories.clear()
        self._screen_category.clear()
        self._code_to_action.clear()

        for code, title, perm, factory in self._screen_specs():
            if perm and not self.actor_ctx.has_permission(perm):
                continue
            self._factories[code] = factory
            cat_name = self._get_category_for_code(code)
            self._screen_category[code] = cat_name
            if cat_name in self.category_buttons:
                btn = self.category_buttons[cat_name]
                menu = btn.menu()
                if menu is not None:
                    action = menu.addAction(f"{title} ({code})")
                    action.setData(code)
                    action.triggered.connect(lambda checked=False, c=code: self.navigate_to(c))
                    self._code_to_action[code] = action

        if "SCR-01" in self._factories:
            self.navigate_to("SCR-01")
        elif self._factories:
            first_code = next(iter(self._factories.keys()))
            self.navigate_to(first_code)

    def navigate_to(self, scr_code: str) -> None:
        if scr_code == "SCR-28":
            if not self.actor_ctx.has_permission("settings.manage_printers"):
                QMessageBox.warning(self, "Permission Denied", "Requires settings.manage_printers permission.")
                return
            dlg = PrinterManagerDialog(
                print_manager=self.services.print_manager, actor_ctx=self.actor_ctx, parent=self
            )
            dlg.exec()
            return

        if scr_code not in self._factories:
            QMessageBox.warning(self, "Navigation", f"Screen {scr_code} not found or permission denied.")
            return

        if scr_code not in self._screens:
            try:
                widget = self._factories[scr_code]()
                self._screens[scr_code] = widget
                self.stack.addWidget(widget)
            except Exception as exc:
                _logger.exception("Failed to initialize screen %s", scr_code, extra={"correlation_id": "-"})
                show_error_dialog(self, exc, title=f"Screen Init Error ({scr_code})")
                return

        target = self._screens[scr_code]
        target_idx = self.stack.indexOf(target)
        if hasattr(self.stack, "slide_or_fade_to_index") and target_idx >= 0:
            self.stack.slide_or_fade_to_index(target_idx)
        else:
            self.stack.setCurrentWidget(target)

        refresh_fn = getattr(target, "refresh", None) or getattr(target, "reload", None)
        if callable(refresh_fn):
            try:
                refresh_fn()
            except Exception as exc:  # noqa: BLE001
                _logger.exception("Screen refresh failed for %s", scr_code, extra={"correlation_id": "-"})
                show_error_dialog(self, exc, title=f"Refresh Error ({scr_code})")

        active_cat = self._screen_category.get(scr_code)
        for cat_name, btn in self.category_buttons.items():
            if cat_name == active_cat:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {PRIMARY_LIGHT}; color: {PRIMARY}; border: 1px solid {PRIMARY}; "
                    f"border-radius: 6px; padding: 6px 14px; font-weight: 700; font-size: 13px; }} "
                    f"QPushButton:hover {{ background-color: {PRIMARY_LIGHT}; border-color: {PRIMARY}; color: {PRIMARY}; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: #ffffff; color: {TEXT_MAIN}; border: 1px solid {BORDER_COLOR}; "
                    f"border-radius: 6px; padding: 6px 14px; font-weight: 600; font-size: 13px; }} "
                    f"QPushButton:hover {{ background-color: #f1f5f9; border-color: {PRIMARY}; color: {PRIMARY}; }}"
                )

    def _open_return_for_invoice(self, invoice_no: str) -> None:
        if not self.actor_ctx.has_permission("pos.create_return"):
            QMessageBox.warning(self, "Permission Denied", "Requires pos.create_return permission.")
            return
        self.navigate_to("SCR-14")
        target = self._screens.get("SCR-14")
        if target is not None and hasattr(target, "load_invoice_no"):
            target.load_invoice_no(invoice_no)

    def _open_customer_ledger(self, customer_id: int) -> None:
        if not self.actor_ctx.has_permission("customers.manage"):
            QMessageBox.warning(self, "Permission Denied", "Requires customers.manage permission.")
            return
        self.navigate_to("SCR-18")
        target = self._screens.get("SCR-18")
        if target is not None and hasattr(target, "select_customer"):
            target.select_customer(customer_id)

    def _handle_pos_checkout(self, cart: Any, calc: Any) -> bool:
        try:
            dlg = CheckoutDialog(
                sales_service=self.services.sales_service,
                auth_service=self.services.auth_service,
                settings_service=self.services.settings_service,
                actor_ctx=self.actor_ctx,
                cart=cart,
                calc=calc,
                print_manager=self.services.print_manager,
                parent=self,
            )
            accepted = dlg.exec() == CheckoutDialog.DialogCode.Accepted
            if accepted and dlg.checkout_result is not None:
                res = dlg.checkout_result
                sym = str(self.services.settings_service.get("reg.currency_symbol") or "Rs.")
                dec = int(self.services.settings_service.get("reg.currency_decimals") or 0)
                total_str = format_money_pkr(res.grand_total_paisa, symbol=sym, decimals=dec)
                change_str = format_money_pkr(res.change_paisa, symbol=sym, decimals=dec)
                status_msg = f"Sale Posted: {res.invoice_no} | Total: {total_str} | Change Due: {change_str}"
                if dlg.print_warning:
                    status_msg += f" | Print skipped ({dlg.print_warning})"
                self.statusBar().showMessage(status_msg, 12_000)
                if dlg.print_warning:
                    show_toast(
                        self,
                        f"Invoice {res.invoice_no} saved! Printer offline — reprint anytime from Sales History.",
                        level="warning",
                        duration_ms=4000,
                    )
                elif res.change_paisa > 0:
                    QMessageBox.information(
                        self,
                        "Sale Completed",
                        f"Invoice {res.invoice_no} posted.\n\nTotal: {total_str}\nChange Due: {change_str}",
                    )
            return accepted
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)
            return False

    def _update_status_bar(self) -> None:
        role_display = format_role_codes(self.actor_ctx.role_codes)
        ws_id = self.services.workstation.workstation_id
        self.user_lbl.setText(f" User: {self.actor_ctx.full_name} ({role_display}) | WS: {ws_id} ")
        self.statusBar().showMessage(f"Ready | Workstation: {ws_id} | Role: {role_display}")

    def _install_idle_monitor(self) -> None:
        app = QApplication.instance()
        if app is not None:
            self._act_filter = _ActivityFilter(self._touch_activity, self)
            app.installEventFilter(self._act_filter)
        self._idle_timer = QTimer(self)
        self._idle_timer.setInterval(15_000)
        self._idle_timer.timeout.connect(self._check_idle)
        self._idle_timer.start()

    def _touch_activity(self) -> None:
        self._last_activity = monotonic()

    def _check_idle(self) -> None:
        if self._locked_modal_open:
            return
        idle_mins = int(self.services.settings_service.get("sec.idle_lock_minutes"))
        if idle_mins <= 0:
            return
        if (monotonic() - self._last_activity) >= (idle_mins * 60):
            self.lock_or_switch_user(lock_only=True)

    def lock_or_switch_user(self, *, lock_only: bool = False) -> None:
        self._locked_modal_open = True
        try:
            max_fail = int(self.services.settings_service.get("sec.max_failed_logins"))
            dlg = LoginDialog(
                self.services.auth_service,
                max_failed_logins=max_fail,
                lock_mode=lock_only,
                locked_username=self.actor_ctx.username if lock_only else "",
                parent=self,
            )
            if dlg.exec() == LoginDialog.DialogCode.Accepted and dlg.security_context is not None:
                self.actor_ctx = dlg.security_context
                self.services.settings_service.set_active_user(self.actor_ctx.user_id)
                self._touch_activity()
                self._rebuild_navigation()
                self._update_status_bar()
        finally:
            self._locked_modal_open = False
