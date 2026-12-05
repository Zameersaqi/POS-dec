"""Security, Argon2id/PBKDF2 hashing, lockout, RBAC bypass, and Last Admin tests (SEC-01..SEC-04)."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.config.errors import PermissionDeniedError, ValidationError
from app.config.logger import configure_logging
from app.config.paths import resolve_app_paths
from app.config.workstation import load_or_create_workstation_identity
from app.database.connection import DatabaseManager
from app.database.migrator import run_migrations
from app.services.auth_service import AuthService
from app.services.settings_service import SettingsService


def _bootstrap_auth(tmp_path: Path):
    paths = resolve_app_paths(tmp_path / "app_data")
    configure_logging(paths.logs_dir, level="DEBUG")
    db = DatabaseManager(paths.db_path)
    run_migrations(db, backups_dir=paths.backups_dir)
    ws = load_or_create_workstation_identity(paths.workstation_file)
    auth = AuthService(db)
    settings = SettingsService(db, auth, ws, paths=paths)
    owner_ctx = settings.complete_first_run_setup(
        shop_name="Al-Noor Bedding",
        owner_username="owner",
        owner_full_name="Shop Owner",
        owner_password="OwnerSecret#2026",
        owner_pin="4321",
    )
    return paths, db, auth, settings, owner_ctx


def test_sec_01_password_hashing_and_zero_plaintext_secrets(tmp_path: Path) -> None:
    """SEC-01: Passwords and PINs are hashed with Argon2id/PBKDF2 prefix and never logged or stored in plaintext."""
    paths, db, auth, settings, owner_ctx = _bootstrap_auth(tmp_path)

    cashier_pw = "CashierPlaintext!99"
    cashier_pin = "9876"
    cashier_id = auth.create_user(
        owner_ctx,
        username="cashier1",
        full_name="Counter Cashier",
        password=cashier_pw,
        pin=cashier_pin,
        role_codes=["CASHIER"],
    )
    auth.authenticate("cashier1", cashier_pw)
    auth.verify_manager_pin("owner", "4321")

    with db.read_only() as conn:
        row = conn.execute("SELECT password_hash, pin_hash FROM users WHERE id = ?;", (cashier_id,)).fetchone()
        assert row is not None
        pw_hash = str(row["password_hash"])
        p_hash = str(row["pin_hash"])
        assert pw_hash.startswith("$argon2id$") or pw_hash.startswith("$pbkdf2-sha256$")
        assert p_hash.startswith("$argon2id$") or p_hash.startswith("$pbkdf2-sha256$")
        assert cashier_pw not in pw_hash
        assert cashier_pin not in p_hash

        audits = conn.execute("SELECT before_json, after_json, reason FROM audit_log;").fetchall()
        for a in audits:
            blob = f"{a['before_json'] or ''} {a['after_json'] or ''} {a['reason'] or ''}"
            assert cashier_pw not in blob
            assert cashier_pin not in blob
            assert "OwnerSecret#2026" not in blob
            assert "4321" not in blob

    for handler in logging.getLogger().handlers:
        handler.flush()
    for log_file in paths.logs_dir.glob("*.log*"):
        text = log_file.read_text(encoding="utf-8", errors="ignore")
        assert cashier_pw not in text
        assert cashier_pin not in text
        assert "OwnerSecret#2026" not in text

    db.close_thread_connection()


def test_sec_02_bruteforce_lockout_after_5_failed_attempts(tmp_path: Path) -> None:
    """SEC-02: Exceeding sec.max_failed_logins (5) locks the account temporarily."""
    _, db, auth, settings, owner_ctx = _bootstrap_auth(tmp_path)
    auth.create_user(
        owner_ctx,
        username="cashier_lock",
        full_name="Lock Test Cashier",
        password="CorrectPassword1!",
        role_codes=["CASHIER"],
    )

    max_failed = int(settings.get("sec.max_failed_logins"))
    assert max_failed == 5

    for _ in range(4):
        with pytest.raises(PermissionDeniedError, match="Invalid username or password"):
            auth.authenticate("cashier_lock", "WrongPass", max_failed_logins=max_failed)

    with pytest.raises(PermissionDeniedError, match="Account locked"):
        auth.authenticate("cashier_lock", "WrongPass", max_failed_logins=max_failed)

    # Even valid password must be blocked while lockout window is active
    with pytest.raises(PermissionDeniedError, match="temporarily locked"):
        auth.authenticate("cashier_lock", "CorrectPassword1!", max_failed_logins=max_failed)

    db.close_thread_connection()


def test_sec_03_rbac_service_bypass_blocked_for_cashier(tmp_path: Path) -> None:
    """SEC-03: Direct service call with CASHIER context raises PermissionDeniedError on admin/settings mutations."""
    _, db, auth, settings, owner_ctx = _bootstrap_auth(tmp_path)
    auth.create_user(
        owner_ctx,
        username="cashier_rbac",
        full_name="RBAC Cashier",
        password="CashierPass#1",
        role_codes=["CASHIER"],
    )
    cashier_ctx = auth.authenticate("cashier_rbac", "CashierPass#1")

    with pytest.raises(PermissionDeniedError):
        auth.create_user(
            cashier_ctx,
            username="rogue_admin",
            full_name="Rogue",
            password="RoguePass#1",
            role_codes=["OWNER_ADMIN"],
        )

    with pytest.raises(PermissionDeniedError):
        settings.save_settings(cashier_ctx, {"inv.next_number": 9999})

    with pytest.raises(PermissionDeniedError):
        auth.require_permission(cashier_ctx, "pos.void_sale")

    db.close_thread_connection()


def test_sec_04_last_administrator_protection(tmp_path: Path) -> None:
    """SEC-04: Deactivating or removing OWNER_ADMIN role from sole active administrator is blocked."""
    _, db, auth, _, owner_ctx = _bootstrap_auth(tmp_path)
    owner_id = owner_ctx.user_id

    with pytest.raises(ValidationError, match="sole active Administrator"):
        auth.update_user(owner_ctx, user_id=owner_id, is_active=False)

    with pytest.raises(ValidationError, match="sole active Administrator"):
        auth.update_user(owner_ctx, user_id=owner_id, role_codes=["STORE_MANAGER"])

    # Once a second active OWNER_ADMIN exists, the first can be updated safely
    second_id = auth.create_user(
        owner_ctx,
        username="co_owner",
        full_name="Co Owner",
        password="CoOwnerPass#1",
        role_codes=["OWNER_ADMIN"],
    )
    assert second_id > 0
    auth.update_user(owner_ctx, user_id=owner_id, role_codes=["STORE_MANAGER"])

    db.close_thread_connection()
