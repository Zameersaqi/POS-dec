"""Bedsheet POS v3.3 Desktop Entrypoint & Isolated Service Container Bootstrap."""
from __future__ import annotations

import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

_project_root = str(Path(__file__).resolve().parents[1])
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from app import APP_VERSION
from app.config.errors import BackupError, BedsheetPOSError, MigrationError
from app.config.logger import configure_logging, get_logger
from app.config.paths import AppPaths, resolve_app_paths
from app.config.workstation import WorkstationIdentity, load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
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


@dataclass
class HeadlessContainer:
    paths: AppPaths
    workstation: WorkstationIdentity
    db: DatabaseManager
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
    backup_service: BackupService
    diagnostics_service: DiagnosticsService

    def shutdown(self) -> None:
        self.print_manager.shutdown()
        self.db.close_thread_connection()


def bootstrap_application(override_root: Path | str | None = None) -> HeadlessContainer:
    """Initialize isolated %LOCALAPPDATA%\\BedsheetPOS runtime, run WAL migrations, and build services."""
    paths = resolve_app_paths(override_root, ensure=True)
    configure_logging(paths)
    logger = get_logger(__name__)
    logger.info("Bootstrapping Bedsheet POS v%s at %s", APP_VERSION, paths.root_dir)

    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir, require_backup=True)

    workstation = load_or_create_workstation_identity(paths.workstation_file)
    auth_service = AuthService(db)
    auth_service.ensure_default_admin()
    settings_service = SettingsService(db, auth_service, workstation, paths=paths)
    settings_service.initialize_workstation()

    # Reconfigure logger verbosity & retention from workstation settings
    configure_logging(
        paths,
        level=str(settings_service.get("diag.log_level")),
        retention_files=int(settings_service.get("diag.log_retention_files")),
    )

    if bool(settings_service.get("db.integrity_check_on_start")):
        with db.read_only() as conn:
            chk = conn.execute("PRAGMA quick_check;").fetchone()
            if not chk or str(chk[0]).lower() != "ok":
                raise BackupError(
                    f"Database startup quick_check failed ({chk[0] if chk else 'unknown'}). Restore from backup."
                )

    product_service = ProductService(db, auth_service, settings_service)
    import_service = ImportExportService(db, auth_service, settings_service, product_service)
    inventory_service = InventoryService(db, auth_service, settings_service)
    hold_service = HoldService(db, auth_service, settings_service, workstation)
    sales_service = SalesService(db, auth_service, settings_service, inventory_service, workstation)
    print_manager = PrintManager(db, auth_service, settings_service, workstation, paths=paths)
    print_manager.ensure_initialized()
    purchase_service = PurchaseService(db, auth_service, settings_service, inventory_service, workstation)
    order_service = OrderService(
        db, auth_service, settings_service, inventory_service, sales_service, workstation
    )
    return_service = ReturnService(db, auth_service, settings_service, inventory_service, workstation)
    cash_service = CashAndStocktakeService(
        db, auth_service, settings_service, workstation, inventory_repo=inventory_service.repo
    )
    report_service = ReportService(db, auth_service, settings_service, paths=paths)
    backup_service = BackupService(
        db, auth_service, settings_service, paths, inventory_service=inventory_service
    )
    diagnostics_service = DiagnosticsService(db, auth_service, settings_service, workstation, paths)

    return HeadlessContainer(
        paths=paths,
        workstation=workstation,
        db=db,
        auth_service=auth_service,
        settings_service=settings_service,
        product_service=product_service,
        import_service=import_service,
        inventory_service=inventory_service,
        hold_service=hold_service,
        sales_service=sales_service,
        print_manager=print_manager,
        purchase_service=purchase_service,
        order_service=order_service,
        return_service=return_service,
        cash_service=cash_service,
        report_service=report_service,
        backup_service=backup_service,
        diagnostics_service=diagnostics_service,
    )


def main(argv: list[str] | None = None) -> int:
    from PySide6.QtWidgets import QApplication

    from app.ui.error_dialog import show_error_dialog
    from app.ui.login_dialog import LoginDialog
    from app.ui.main_window import AppServices, MainWindow
    from app.ui.setup_wizard import SetupWizardDialog

    logger = get_logger(__name__)
    import ctypes
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AroojCloth.BedsheetPOS.v3")
        except Exception:
            pass

    qt_app = QApplication(argv if argv is not None else sys.argv)
    qt_app.setApplicationName("Bedsheet POS")
    qt_app.setApplicationVersion(APP_VERSION)

    from PySide6.QtGui import QIcon
    from app.config.paths import get_bundle_base_dir
    ico_path = get_bundle_base_dir() / "assets" / "logo.ico"
    if ico_path.exists():
        qt_app.setWindowIcon(QIcon(str(ico_path)))

    from app.ui.theme import apply_forced_light_theme, build_application_stylesheet
    apply_forced_light_theme(qt_app)
    if hasattr(qt_app, "setStyleSheet"):
        qt_app.setStyleSheet(build_application_stylesheet())

    c: HeadlessContainer | None = None
    try:
        try:
            c = bootstrap_application()
        except (MigrationError, BackupError, BedsheetPOSError, Exception) as exc:  # noqa: BLE001
            corr_id = exc.correlation_id if isinstance(exc, BedsheetPOSError) else f"BOOT-{uuid.uuid4().hex[:8].upper()}"
            logger.exception(
                "Startup Error [ref=%s]",
                corr_id,
                exc_info=(type(exc), exc, exc.__traceback__),
                extra={"correlation_id": corr_id},
            )
            show_error_dialog(None, exc, title="Startup Error")
            return 1

        setup_done = bool(c.settings_service.get("shop.setup_completed"))
        actor_ctx: SecurityContext | None = None

        if not setup_done:
            wiz = SetupWizardDialog(c.settings_service)
            if wiz.exec() != SetupWizardDialog.DialogCode.Accepted or wiz.owner_ctx is None:
                return 0
            actor_ctx = wiz.owner_ctx
        else:
            max_fails = int(c.settings_service.get("sec.max_failed_logins"))
            login = LoginDialog(c.auth_service, max_failed_logins=max_fails)
            if login.exec() != LoginDialog.DialogCode.Accepted or login.security_context is None:
                return 0
            actor_ctx = login.security_context

        if actor_ctx is None:
            return 0

        c.settings_service.set_active_user(actor_ctx.user_id)
        app_services = AppServices(
            db=c.db,
            paths=c.paths,
            workstation=c.workstation,
            auth_service=c.auth_service,
            settings_service=c.settings_service,
            product_service=c.product_service,
            import_service=c.import_service,
            inventory_service=c.inventory_service,
            hold_service=c.hold_service,
            sales_service=c.sales_service,
            print_manager=c.print_manager,
            purchase_service=c.purchase_service,
            order_service=c.order_service,
            return_service=c.return_service,
            cash_service=c.cash_service,
            report_service=c.report_service,
            backup_service=c.backup_service,
            diagnostics_service=c.diagnostics_service,
        )
        win = MainWindow(app_services, actor_ctx)
        win.show()
        return int(qt_app.exec())
    except Exception as exc:  # noqa: BLE001
        corr_id = exc.correlation_id if isinstance(exc, BedsheetPOSError) else f"FATAL-{uuid.uuid4().hex[:8].upper()}"
        logger.exception(
            "Fatal Application Error [ref=%s]",
            corr_id,
            exc_info=(type(exc), exc, exc.__traceback__),
            extra={"correlation_id": corr_id},
        )
        show_error_dialog(None, exc, title="Fatal Application Error")
        return 1
    finally:
        if c is not None:
            try:
                c.shutdown()
            except Exception:  # noqa: BLE001
                logger.exception("Error during application shutdown", extra={"correlation_id": "-"})


if __name__ == "__main__":
    raise SystemExit(main())
