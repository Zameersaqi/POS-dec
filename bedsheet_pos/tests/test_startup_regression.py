"""Regression tests for startup/login context handoff, logging redaction, AST settings integrity, and new helpers."""
from __future__ import annotations

import ast
import logging
import sys
import types
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from app.config.errors import PermissionDeniedError
from app.config.logger import configure_logging, get_logger
from app.config.settings_registry import SettingsRegistry
from app.main import bootstrap_application

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _install_pyside6_stub() -> dict[str, Any]:
    """Install minimal PySide6 stubs ONLY when PySide6 is not available in headless CI."""
    saved: dict[str, Any] = {}
    for mod in list(sys.modules):
        if mod == "PySide6" or mod.startswith("PySide6."):
            saved[mod] = sys.modules.pop(mod)

    class _DummySignal:
        def connect(self, *args, **kwargs) -> None:
            return None

        def __call__(self, *args, **kwargs) -> Any:
            return None

    class _DummyObj:
        class DialogCode:
            Accepted = 1
            Rejected = 0

        class EchoMode:
            Password = 2
            Normal = 0

        class ResizeMode:
            Stretch = 1
            ResizeToContents = 2

        class Orientation:
            Horizontal = 1
            Vertical = 2

        class SelectionBehavior:
            SelectRows = 1

        class SelectionMode:
            SingleSelection = 1

        class DragDropMode:
            InternalMove = 1

        class DropAction:
            MoveAction = 1

        class EditTrigger:
            NoEditTriggers = 0

        class StandardButton:
            Yes = 1
            No = 2
            Ok = 4

        class AlignmentFlag:
            AlignRight = 2
            AlignVCenter = 128
            AlignCenter = 4

        class ContextMenuPolicy:
            CustomContextMenu = 3

        class ItemFlag:
            NoItemFlags = 0
            ItemIsEnabled = 1
            ItemIsSelectable = 2

        class ItemDataRole:
            UserRole = 256

        class CursorShape:
            PointingHandCursor = 13

        class Shape:
            NoFrame = 0

        class FocusReason:
            OtherFocusReason = 7

        class ShortcutContext:
            WidgetWithChildrenShortcut = 1

        def __init__(self, *args, **kwargs) -> None:
            self._text = str(args[0]) if args and isinstance(args[0], str) else ""
            self._checked = False
            self._items: list[tuple[str, Any]] = []
            self._idx = 0
            self.clicked = _DummySignal()
            self.toggled = _DummySignal()
            self.textChanged = _DummySignal()
            self.returnPressed = _DummySignal()
            self.currentIndexChanged = _DummySignal()
            self.currentTextChanged = _DummySignal()
            self.currentRowChanged = _DummySignal()
            self.activated = _DummySignal()
            self.timeout = _DummySignal()
            self.itemSelectionChanged = _DummySignal()
            self.itemDoubleClicked = _DummySignal()
            self.cellDoubleClicked = _DummySignal()
            self.customContextMenuRequested = _DummySignal()
            self.valueChanged = _DummySignal()

        def __getattr__(self, _name: str):
            return _DummySignal()

        def setText(self, txt: str) -> None:
            self._text = txt

        def text(self) -> str:
            return self._text

        def setChecked(self, v: bool) -> None:
            self._checked = bool(v)

        def isChecked(self) -> bool:
            return self._checked

        def addItem(self, label: str, data: Any = None) -> None:
            self._items.append((label, data))

        def count(self) -> int:
            return len(self._items)

        def accept(self) -> None:
            return None

        def reject(self) -> None:
            return None

        def exec(self) -> int:
            return 1

    class _StubModule(types.ModuleType):
        def __getattr__(self, name: str):
            return _DummyObj

    qtcore = _StubModule("PySide6.QtCore")
    qtcore.QDate = _DummyObj
    qtcore.QEvent = types.SimpleNamespace(Type=types.SimpleNamespace(KeyPress=1, MouseButtonPress=2, MouseMove=3, Wheel=4))
    qtcore.QObject = _DummyObj
    qtcore.QTimer = _DummyObj
    qtcore.Qt = _DummyObj

    qtgui = _StubModule("PySide6.QtGui")
    qtwidgets = _StubModule("PySide6.QtWidgets")

    pyside = _StubModule("PySide6")
    pyside.QtCore = qtcore
    pyside.QtGui = qtgui
    pyside.QtWidgets = qtwidgets
    sys.modules["PySide6"] = pyside
    sys.modules["PySide6.QtCore"] = qtcore
    sys.modules["PySide6.QtGui"] = qtgui
    sys.modules["PySide6.QtWidgets"] = qtwidgets
    return saved


def _restore_modules(saved: dict[str, Any]) -> None:
    for mod in list(sys.modules):
        if mod == "PySide6" or mod.startswith("PySide6."):
            sys.modules.pop(mod, None)
    sys.modules.update(saved)


def test_role_codes_formatting_and_security_context(tmp_path: Path) -> None:
    """Verify SecurityContext uses role_codes (not role_code) and format_role_codes renders cleanly."""
    c = bootstrap_application(override_root=tmp_path / "app_data")
    try:
        owner_ctx = c.settings_service.complete_first_run_setup(
            shop_name="Al-Noor Fabrics",
            owner_username="owner",
            owner_full_name="Owner Admin",
            owner_password="OwnerSecret#2026",
            owner_pin="4321",
        )
        assert not hasattr(owner_ctx, "role_code")
        assert "OWNER_ADMIN" in owner_ctx.role_codes

        saved = _install_pyside6_stub()
        try:
            sys.modules.pop("app.ui.main_window", None)
            from app.ui.main_window import format_role_codes

            assert format_role_codes(owner_ctx.role_codes) == "Owner Admin"
            assert format_role_codes(frozenset({"CASHIER", "TAILOR"})) == "Cashier, Tailor / Stitching"
            assert format_role_codes(frozenset()) == "Staff"
        finally:
            sys.modules.pop("app.ui.main_window", None)
            _restore_modules(saved)
    finally:
        c.shutdown()


def test_login_dialog_security_context_and_main_handoff(tmp_path: Path) -> None:
    """Regression: LoginDialog sets security_context and main.py passes non-None actor_ctx to MainWindow."""
    c = bootstrap_application(override_root=tmp_path / "app_data")
    try:
        c.settings_service.complete_first_run_setup(
            shop_name="Al-Noor Fabrics",
            owner_username="owner",
            owner_full_name="Owner Admin",
            owner_password="OwnerSecret#2026",
            owner_pin="4321",
        )

        saved = _install_pyside6_stub()
        try:
            for mod in ("app.ui.login_dialog", "app.ui.main_window", "app.main"):
                sys.modules.pop(mod, None)
            from app.ui.login_dialog import LoginDialog
            import app.main as main_mod

            dlg = LoginDialog(c.auth_service)
            dlg.username_edit.setText("owner")
            dlg.password_edit.setText("OwnerSecret#2026")
            dlg._on_login()
            assert dlg.security_context is not None
            assert dlg.security_context.username == "owner"

            captured: dict[str, Any] = {}

            class _FakeMainWindow:
                def __init__(self, services, actor_ctx):
                    captured["services"] = services
                    captured["actor_ctx"] = actor_ctx
                    captured["role_codes"] = actor_ctx.role_codes

                def show(self) -> None:
                    captured["shown"] = True

            class _FakeApp:
                def __init__(self, _argv):
                    pass

                def setApplicationName(self, _n: str) -> None:
                    return None

                def setApplicationVersion(self, _v: str) -> None:
                    return None

                def setStyleSheet(self, _s: str) -> None:
                    return None

                def setWindowIcon(self, _icon) -> None:
                    return None

                def exec(self) -> int:
                    return 0

            class _FakeLoginFactory:
                DialogCode = LoginDialog.DialogCode

                def __new__(cls, *_args, **_kwargs):
                    return dlg

            with (
                patch.object(main_mod, "bootstrap_application", return_value=c),
                patch("PySide6.QtWidgets.QApplication", _FakeApp),
                patch("app.ui.login_dialog.LoginDialog", _FakeLoginFactory),
                patch("app.ui.main_window.MainWindow", _FakeMainWindow),
            ):
                rc = main_mod.main([])

            assert rc == 0
            assert captured.get("shown") is True
            assert captured["actor_ctx"] is dlg.security_context
            assert "OWNER_ADMIN" in captured["role_codes"]
        finally:
            for mod in ("app.ui.login_dialog", "app.ui.main_window", "app.main"):
                sys.modules.pop(mod, None)
            _restore_modules(saved)
    finally:
        c.shutdown()


def test_ast_no_stale_attributes_or_unknown_settings() -> None:
    """Static AST invariant: no .authenticated_ctx/.role_code attributes, valid setting keys, and no TODO/pass stubs in UI."""
    registry = SettingsRegistry()
    valid_keys = {d.key for d in registry.all_definitions()}

    for py_file in (PROJECT_ROOT / "app").rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))

        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("authenticated_ctx", "role_code"):
                raise AssertionError(f"Forbidden stale attribute '.{node.attr}' in {py_file}:{node.lineno}")

            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "settings_service"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                key = node.args[0].value
                assert key in valid_keys, f"Unknown SettingsRegistry key '{key}' in {py_file}:{node.lineno}"

        if (PROJECT_ROOT / "app" / "ui") in py_file.parents:
            assert "TODO" not in src, f"Unfinished TODO found in {py_file}"


def test_logger_captures_app_module_tracebacks_with_secret_redaction(tmp_path: Path) -> None:
    """Verify logger.py attaches file handler to both 'bedsheet_pos' and 'app' loggers and redacts secrets."""
    logs_dir = tmp_path / "logs"
    configure_logging(logs_dir, level="INFO")
    log = get_logger("app.main")
    try:
        raise RuntimeError(
            "Startup failure test password=MyTopSecret! pin=4321 hash=$argon2id$v=19$m=65536$salt$digest"
        )
    except RuntimeError:
        log.exception("Unhandled startup failure", extra={"correlation_id": "BOOT-DEAD1234"})

    for h in logging.getLogger("app").handlers + logging.getLogger("bedsheet_pos").handlers:
        h.flush()

    log_file = logs_dir / "bedsheet_pos.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "BOOT-DEAD1234" in content
    assert "Traceback (most recent call last):" in content
    assert "RuntimeError: Startup failure test" in content
    assert "MyTopSecret!" not in content
    assert "4321" not in content
    assert "$argon2id$v=19$m=65536$salt$digest" not in content
    assert "[REDACTED]" in content


def test_product_service_price_list_delete_and_promo_toggle(tmp_path: Path) -> None:
    """Verify newly added ProductService price list item inspection/deletion and promo activation toggle."""
    c = bootstrap_application(override_root=tmp_path / "app_data")
    try:
        owner_ctx = c.settings_service.complete_first_run_setup(
            shop_name="Al-Noor Fabrics",
            owner_username="owner",
            owner_full_name="Owner Admin",
            owner_password="OwnerSecret#2026",
            owner_pin="4321",
        )
        c.auth_service.create_user(
            owner_ctx,
            username="cashier1",
            full_name="Cashier",
            password="CashierPass#1",
            role_codes=["CASHIER"],
        )
        cashier_ctx = c.auth_service.authenticate("cashier1", "CashierPass#1")

        cats = [ct for ct in c.product_service.list_categories(active_only=True) if ct["parent_id"] is not None]
        cat_id = int(cats[0]["id"])
        _, vid, _ = c.product_service.create_product_with_variant(
            owner_ctx,
            category_id=cat_id,
            name_en="Royal Cotton Sheet",
            base_unit_code="SET",
            retail_price_paisa=450000,
        )

        pl_id = c.product_service.create_price_list(owner_ctx, name="VIP Tier")
        c.product_service.set_price_list_item(
            owner_ctx, price_list_id=pl_id, variant_id=vid, mode="FIXED", value=399000
        )
        items = c.product_service.list_price_list_items(owner_ctx, price_list_id=pl_id)
        assert any(int(it["variant_id"]) == vid and int(it["value"]) == 399000 for it in items)

        with pytest.raises(PermissionDeniedError):
            c.product_service.remove_price_list_item(cashier_ctx, price_list_id=pl_id, variant_id=vid)

        assert c.product_service.remove_price_list_item(owner_ctx, price_list_id=pl_id, variant_id=vid) is True
        assert c.product_service.list_price_list_items(owner_ctx, price_list_id=pl_id) == []

        promo_id = c.product_service.create_promotion(
            owner_ctx,
            name="Eid Discount",
            scope="VARIANT",
            target_id=vid,
            discount_type="PCT",
            discount_value=1000,
            start_at="2026-01-01T00:00:00Z",
            end_at="2026-12-31T23:59:59Z",
        )
        c.product_service.set_promotion_active(owner_ctx, promotion_id=promo_id, is_active=False)
        promos = c.product_service.list_promotions(owner_ctx)
        assert next(p for p in promos if int(p["id"]) == promo_id)["is_active"] == 0

        c.product_service.set_promotion_active(owner_ctx, promotion_id=promo_id, is_active=True)
        promos2 = c.product_service.list_promotions(owner_ctx)
        assert next(p for p in promos2 if int(p["id"]) == promo_id)["is_active"] == 1
    finally:
        c.shutdown()
