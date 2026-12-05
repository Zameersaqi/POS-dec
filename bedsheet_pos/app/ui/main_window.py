"""Main Application Window Shell hosting all 31 Screens, RBAC navigation, Switch Cashier, & Idle Auto-Lock."""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from app.config.paths import AppPaths
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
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
    """Unified multi-screen desktop shell with RBAC sidebar, switch-cashier lock, and idle auto-lock."""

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
        self._last_activity = monotonic()
        self._locked_modal_open = False

        self.setMinimumSize(1200, 740)
        self._build_chrome()
        self._rebuild_navigation()
        self._install_idle_monitor()
        self._update_status_bar()

    def _build_chrome(self) -> None:
        shop_name = str(self.services.settings_service.get("shop.name") or "Bedsheet POS")
        self.setWindowTitle(f"{shop_name} — Bedsheet POS v3.3")

        tb = QToolBar("Top Bar")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.user_lbl = QLabel()
        tb.addWidget(self.user_lbl)
        tb.addSeparator()

        lock_btn = QPushButton("Lock Screen")
        lock_btn.clicked.connect(lambda: self.lock_or_switch_user(lock_only=True))
        tb.addWidget(lock_btn)

        switch_btn = QPushButton("Switch Cashier")
        switch_btn.clicked.connect(lambda: self.lock_or_switch_user(lock_only=False))
        tb.addWidget(switch_btn)

        printer_btn = QPushButton("Printers (SCR-28)")
        printer_btn.clicked.connect(lambda: self.navigate_to("SCR-28"))
        tb.addWidget(printer_btn)

        central = QWidget()
        hl = QHBoxLayout(central)
        hl.setContentsMargins(4, 4, 4, 4)

        self.nav_list = QListWidget()
        self.nav_list.setMaximumWidth(235)
        self.nav_list.currentRowChanged.connect(self._on_nav_row)
        hl.addWidget(self.nav_list)

        self.stack = QStackedWidget()
        hl.addWidget(self.stack, 1)
        self.setCentralWidget(central)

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
                inventory_service=s.inventory_service, product_service=s.product_service, actor_ctx=ctx
            )),
            ("SCR-08", "Stock & Bundles", "inventory.view", lambda: InventoryScreen(
                inventory_service=s.inventory_service, product_service=s.product_service, actor_ctx=ctx
            )),
            ("SCR-09", "Stocktake", "inventory.stocktake", lambda: StocktakeScreen(
                cash_service=s.cash_service, auth_service=s.auth_service, actor_ctx=ctx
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
            )),
            ("SCR-14", "Sales Returns", "pos.create_return", lambda: ReturnsScreen(
                sales_service=s.sales_service,
                return_service=s.return_service,
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
            )),
            ("SCR-15", "Purchase Returns", "purchases.create_return", lambda: PurchaseReturnsScreen(
                purchase_service=s.purchase_service, product_service=s.product_service, actor_ctx=ctx
            )),
            ("SCR-16", "Suppliers", "suppliers.manage", lambda: SuppliersScreen(
                purchase_service=s.purchase_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-17", "Customers", "customers.manage", lambda: CustomersScreen(
                order_service=s.order_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-18", "Customer Khata", "customers.manage", lambda: CustomerLedgerScreen(
                order_service=s.order_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-19", "Quotations", "pos.create_quote", lambda: QuotationsScreen(
                order_service=s.order_service, product_service=s.product_service, actor_ctx=ctx
            )),
            ("SCR-20", "Advance Orders", "pos.create_order", lambda: AdvanceOrdersScreen(
                order_service=s.order_service,
                product_service=s.product_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
            )),
            ("SCR-21", "Stitching Jobs", "orders.manage_stitching", lambda: StitchingScreen(
                order_service=s.order_service,
                product_service=s.product_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
            )),
            ("SCR-22", "Delivery & COD", "orders.manage_delivery", lambda: DeliveryScreen(
                order_service=s.order_service, settings_service=s.settings_service, actor_ctx=ctx
            )),
            ("SCR-23", "Cash Shifts", "cash.open_shift", lambda: CashShiftsScreen(
                cash_service=s.cash_service,
                auth_service=s.auth_service,
                settings_service=s.settings_service,
                actor_ctx=ctx,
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

    def _rebuild_navigation(self) -> None:
        self.nav_list.clear()
        while self.stack.count() > 0:
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()
        self._screens.clear()
        self._factories: dict[str, Callable[[], QWidget]] = {}

        for code, title, perm, factory in self._screen_specs():
            if perm and not self.actor_ctx.has_permission(perm):
                continue
            item = QListWidgetItem(f"{title} ({code})")
            item.setData(Qt.ItemDataRole.UserRole, code)
            self.nav_list.addItem(item)
            self._factories[code] = factory

        if self.nav_list.count() > 0:
            self.nav_list.setCurrentRow(0)

    def _on_nav_row(self, row: int) -> None:
        if row < 0:
            return
        item = self.nav_list.item(row)
        code = str(item.data(Qt.ItemDataRole.UserRole))
        if code not in self._screens:
            widget = self._factories[code]()
            self._screens[code] = widget
            self.stack.addWidget(widget)
        target = self._screens[code]
        self.stack.setCurrentWidget(target)
        if hasattr(target, "refresh") and callable(getattr(target, "refresh")):
            try:
                target.refresh()
            except Exception:  # noqa: BLE001
                pass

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
        for i in range(self.nav_list.count()):
            if self.nav_list.item(i).data(Qt.ItemDataRole.UserRole) == scr_code:
                self.nav_list.setCurrentRow(i)
                return

    def _handle_pos_checkout(self, cart: Any, calc: Any) -> bool:
        try:
            dlg = CheckoutDialog(
                sales_service=self.services.sales_service,
                auth_service=self.services.auth_service,
                settings_service=self.services.settings_service,
                actor_ctx=self.actor_ctx,
                cart=cart,
                calc=calc,
                parent=self,
            )
            return dlg.exec() == CheckoutDialog.DialogCode.Accepted
        except Exception as exc:  # noqa: BLE001
            show_error_dialog(self, exc)
            return False

    def _update_status_bar(self) -> None:
        self.user_lbl.setText(
            f" User: {self.actor_ctx.full_name} ({self.actor_ctx.role_code}) | WS: {self.services.workstation.workstation_id} "
        )
        self.statusBar().showMessage(
            f"Ready | Workstation: {self.services.workstation.workstation_id} | Role: {self.actor_ctx.role_code}"
        )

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
                locked_username=self.actor_ctx.username if lock_only else None,
                parent=self,
            )
            if dlg.exec() == LoginDialog.DialogCode.Accepted and dlg.authenticated_ctx is not None:
                self.actor_ctx = dlg.authenticated_ctx
                self._touch_activity()
                self._rebuild_navigation()
                self._update_status_bar()
        finally:
            self._locked_modal_open = False
