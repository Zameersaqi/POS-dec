"""Authentication, Argon2id hashing, brute-force lockout, RBAC enforcement, and Manager PIN escalation (Section 11)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config.errors import PermissionDeniedError, ValidationError
from app.config.logger import get_logger
from app.database.connection import DatabaseManager
from app.repositories.audit_repo import AuditRepository

try:
    from argon2 import PasswordHasher as _Argon2Hasher
    from argon2.exceptions import VerifyMismatchError as _Argon2Mismatch

    _ARGON2 = _Argon2Hasher(time_cost=2, memory_cost=65536, parallelism=2)
    HAS_ARGON2 = True
except ImportError:
    _ARGON2 = None
    _Argon2Mismatch = Exception
    HAS_ARGON2 = False


@dataclass(frozen=True)
class SecurityContext:
    user_id: int
    username: str
    full_name: str
    role_ids: frozenset[int]
    role_codes: frozenset[str]
    permissions: frozenset[str]

    def has_permission(self, code: str) -> bool:
        return code in self.permissions


def hash_secret(secret: str) -> str:
    """Hash password or PIN using Argon2id (with PBKDF2-HMAC-SHA256 600k fallback)."""
    if not secret:
        raise ValidationError("Secret cannot be empty.")
    if HAS_ARGON2 and _ARGON2 is not None:
        return _ARGON2.hash(secret)
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, 600_000)
    return (
        f"$pbkdf2-sha256$600000$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(dk).decode('ascii')}"
    )


def verify_secret(secret: str, stored_hash: str) -> bool:
    """Verify plaintext secret against Argon2id or PBKDF2 hash."""
    if not secret or not stored_hash:
        return False
    if stored_hash.startswith("$argon2"):
        if not HAS_ARGON2 or _ARGON2 is None:
            return False
        try:
            return bool(_ARGON2.verify(stored_hash, secret))
        except Exception:
            return False
    if stored_hash.startswith("$pbkdf2-sha256$"):
        try:
            _, _, iters_s, salt_b64, dk_b64 = stored_hash.split("$", 4)
            iters = int(iters_s)
            salt = base64.b64decode(salt_b64.encode("ascii"))
            expected_dk = base64.b64decode(dk_b64.encode("ascii"))
            actual_dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iters)
            return hmac.compare_digest(actual_dk, expected_dk)
        except Exception:
            return False
    return False


class AuthService:
    """Service-layer authentication, RBAC enforcement, and user/role management."""

    def __init__(self, db: DatabaseManager, audit_repo: AuditRepository | None = None) -> None:
        self.db = db
        self.audit_repo = audit_repo or AuditRepository()
        self.logger = get_logger(__name__)

    def require_permission(self, ctx: SecurityContext | None, permission_code: str) -> None:
        """Enforce granular permission check in service layer (Section 11.1 / SEC-03)."""
        if ctx is None:
            raise PermissionDeniedError(
                f"You are not authorized for '{permission_code}': authentication required."
            )
        if not ctx.has_permission(permission_code):
            raise PermissionDeniedError(
                f"You are not authorized for '{permission_code}'.",
                details={"user_id": ctx.user_id, "permission": permission_code},
            )

    def build_context_for_user(self, conn: sqlite3.Connection, user_id: int) -> SecurityContext:
        user_row = conn.execute(
            "SELECT id, username, full_name, is_active FROM users WHERE id = ?;",
            (user_id,),
        ).fetchone()
        if user_row is None or int(user_row["is_active"]) != 1:
            raise PermissionDeniedError("User account is inactive or does not exist.")

        role_rows = conn.execute(
            """
            SELECT r.id, r.code
            FROM roles r
            JOIN user_roles ur ON ur.role_id = r.id
            WHERE ur.user_id = ?;
            """,
            (user_id,),
        ).fetchall()
        role_ids = frozenset(int(r["id"]) for r in role_rows)
        role_codes = frozenset(str(r["code"]) for r in role_rows)

        perm_rows = conn.execute(
            """
            SELECT DISTINCT p.code
            FROM permissions p
            JOIN role_permissions rp ON rp.permission_id = p.id
            JOIN user_roles ur ON ur.role_id = rp.role_id
            WHERE ur.user_id = ?;
            """,
            (user_id,),
        ).fetchall()
        permissions = frozenset(str(p["code"]) for p in perm_rows)

        return SecurityContext(
            user_id=int(user_row["id"]),
            username=str(user_row["username"]),
            full_name=str(user_row["full_name"]),
            role_ids=role_ids,
            role_codes=role_codes,
            permissions=permissions,
        )

    def has_any_users(self) -> bool:
        with self.db.read_only() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users;").fetchone()
            return int(row["cnt"]) > 0

    def login_with_password(
        self,
        username: str,
        password: str,
        *,
        max_failed_logins: int = 5,
        lockout_seconds: int = 300,
    ) -> SecurityContext:
        return self.authenticate(
            username,
            password,
            max_failed_logins=max_failed_logins,
            lockout_seconds=lockout_seconds,
        )

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        max_failed_logins: int = 5,
        lockout_seconds: int = 300,
    ) -> SecurityContext:
        """Authenticate staff credentials with brute-force lockout protection (SEC-02)."""
        clean_user = username.strip()
        if not clean_user or not password:
            raise ValidationError("Username and password are required.")

        now = datetime.now(timezone.utc)
        auth_error: PermissionDeniedError | None = None
        ctx: SecurityContext | None = None
        with self.db.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE lower(username) = lower(?);",
                (clean_user,),
            ).fetchone()
            if row is None:
                self.logger.warning("Failed login for unknown username '%s'", clean_user)
                raise PermissionDeniedError("Invalid username or password.")

            user_id = int(row["id"])
            if int(row["is_active"]) != 1:
                raise PermissionDeniedError("This user account has been deactivated.")

            lockout_until = row["lockout_until"]
            if lockout_until:
                try:
                    lock_dt = datetime.fromisoformat(str(lockout_until).replace("Z", "+00:00"))
                    if lock_dt > now:
                        remaining = int((lock_dt - now).total_seconds())
                        raise PermissionDeniedError(
                            f"Account temporarily locked due to failed attempts. Try again in {max(1, remaining)}s.",
                            details={"lockout_until": str(lockout_until)},
                        )
                except ValueError:
                    pass

            if not verify_secret(password, str(row["password_hash"])):
                failed_count = int(row["failed_login_count"]) + 1
                new_lockout = None
                if failed_count >= max(1, max_failed_logins):
                    # Progressive cooldown: base lockout_seconds * multiplier
                    multiplier = max(1, failed_count - max_failed_logins + 1)
                    new_lockout = (now + timedelta(seconds=lockout_seconds * multiplier)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                conn.execute(
                    "UPDATE users SET failed_login_count = ?, lockout_until = ? WHERE id = ?;",
                    (failed_count, new_lockout, user_id),
                )
                self.audit_repo.record_audit(
                    conn,
                    actor_id=user_id,
                    entity="users",
                    entity_id=user_id,
                    action="LOGIN_FAILED",
                    after={"failed_login_count": failed_count, "locked": new_lockout is not None},
                )
                if new_lockout is not None:
                    auth_error = PermissionDeniedError(
                        "Account locked due to too many failed login attempts."
                    )
                else:
                    auth_error = PermissionDeniedError("Invalid username or password.")
            else:
                conn.execute(
                    "UPDATE users SET failed_login_count = 0, lockout_until = NULL WHERE id = ?;",
                    (user_id,),
                )
                ctx = self.build_context_for_user(conn, user_id)
                self.audit_repo.record_audit(
                    conn,
                    actor_id=user_id,
                    entity="users",
                    entity_id=user_id,
                    action="LOGIN_SUCCESS",
                    after={"username": ctx.username},
                )

        if auth_error is not None:
            raise auth_error
        assert ctx is not None
        return ctx

    def verify_manager_pin(
        self,
        username: str,
        pin: str,
        *,
        required_permission: str | None = None,
    ) -> SecurityContext:
        """Verify supervisor username + override PIN and optional required permission (AT-09)."""
        clean_user = username.strip()
        if not clean_user or not pin:
            raise ValidationError("Supervisor username and PIN are required.")

        with self.db.read_only() as conn:
            row = conn.execute(
                "SELECT id, is_active, pin_hash FROM users WHERE lower(username) = lower(?);",
                (clean_user,),
            ).fetchone()
            if row is None or int(row["is_active"]) != 1:
                raise PermissionDeniedError("Invalid supervisor credentials.")
            pin_hash = row["pin_hash"]
            if not pin_hash or not verify_secret(pin, str(pin_hash)):
                raise PermissionDeniedError("Invalid Manager PIN.")
            approver_ctx = self.build_context_for_user(conn, int(row["id"]))

        if required_permission and not approver_ctx.has_permission(required_permission):
            raise PermissionDeniedError(
                f"Supervisor '{approver_ctx.username}' does not hold permission '{required_permission}'."
            )
        return approver_ctx

    def create_user(
        self,
        actor_ctx: SecurityContext | None,
        *,
        username: str,
        full_name: str,
        password: str,
        pin: str | None = None,
        role_codes: list[str],
        pin_min_length: int = 4,
        bootstrap_mode: bool = False,
    ) -> int:
        if not bootstrap_mode:
            self.require_permission(actor_ctx, "admin.manage_users")

        clean_username = username.strip()
        clean_name = full_name.strip()
        if len(clean_username) < 3:
            raise ValidationError("Username must be at least 3 characters.")
        if not clean_name:
            raise ValidationError("Full name is required.")
        if len(password) < 6:
            raise ValidationError("Password must be at least 6 characters.")
        if pin is not None and pin != "":
            if not pin.isdigit() or len(pin) < pin_min_length:
                raise ValidationError(f"Manager PIN must be at least {pin_min_length} numeric digits.")
        if not role_codes:
            raise ValidationError("At least one role must be assigned to the user.")

        pw_hash = hash_secret(password)
        pin_hash = hash_secret(pin) if pin else None

        with self.db.transaction(immediate=True) as conn:
            dup = conn.execute(
                "SELECT 1 FROM users WHERE lower(username) = lower(?);",
                (clean_username,),
            ).fetchone()
            if dup is not None:
                raise ValidationError(f"Username '{clean_username}' already exists.")

            cur = conn.execute(
                """
                INSERT INTO users (username, full_name, password_hash, pin_hash, is_active)
                VALUES (?, ?, ?, ?, 1);
                """,
                (clean_username, clean_name, pw_hash, pin_hash),
            )
            user_id = int(cur.lastrowid)

            for rcode in role_codes:
                rrow = conn.execute("SELECT id FROM roles WHERE code = ?;", (rcode,)).fetchone()
                if rrow is None:
                    raise ValidationError(f"Unknown role code '{rcode}'.")
                conn.execute(
                    "INSERT INTO user_roles (user_id, role_id) VALUES (?, ?);",
                    (user_id, int(rrow["id"])),
                )

            self.audit_repo.record_audit(
                conn,
                actor_id=actor_ctx.user_id if actor_ctx else user_id,
                entity="users",
                entity_id=user_id,
                action="USER_CREATED",
                after={
                    "username": clean_username,
                    "full_name": clean_name,
                    "roles": list(role_codes),
                    "has_pin": pin_hash is not None,
                },
            )
            return user_id

    def ensure_default_admin(
        self,
        username: str = "admin",
        password: str = "admin123",
        pin: str = "1234",
        full_name: str = "Administrator",
    ) -> int:
        """Ensure an active default OWNER_ADMIN exists (e.g. admin/admin123/pin 1234)."""
        clean_user = username.strip()
        pw_hash = hash_secret(password)
        pin_hash = hash_secret(pin) if pin else None
        with self.db.transaction(immediate=True) as conn:
            admin_role = conn.execute("SELECT id FROM roles WHERE code = 'OWNER_ADMIN';").fetchone()
            if admin_role is None:
                raise ValidationError("System role 'OWNER_ADMIN' is missing from database.")
            admin_role_id = int(admin_role["id"])

            row = conn.execute(
                "SELECT id, is_active FROM users WHERE lower(username) = lower(?);",
                (clean_user,),
            ).fetchone()

            if row is None:
                cur = conn.execute(
                    """
                    INSERT INTO users (username, full_name, password_hash, pin_hash, is_active)
                    VALUES (?, ?, ?, ?, 1);
                    """,
                    (clean_user, full_name.strip(), pw_hash, pin_hash),
                )
                user_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO user_roles (user_id, role_id) VALUES (?, ?);",
                    (user_id, admin_role_id),
                )
                self.audit_repo.record_audit(
                    conn,
                    actor_id=user_id,
                    entity="users",
                    entity_id=user_id,
                    action="USER_CREATED",
                    after={"username": clean_user, "roles": ["OWNER_ADMIN"], "bootstrap": True},
                )
                return user_id
            else:
                user_id = int(row["id"])
                conn.execute(
                    "UPDATE users SET is_active = 1 WHERE id = ?;",
                    (user_id,),
                )
                has_role = conn.execute(
                    "SELECT 1 FROM user_roles WHERE user_id = ? AND role_id = ?;",
                    (user_id, admin_role_id),
                ).fetchone()
                if not has_role:
                    conn.execute(
                        "INSERT INTO user_roles (user_id, role_id) VALUES (?, ?);",
                        (user_id, admin_role_id),
                    )
                return user_id

    def _count_other_active_admins(self, conn: sqlite3.Connection, exclude_user_id: int) -> int:
        row = conn.execute(
            """
            SELECT COUNT(DISTINCT u.id) AS cnt
            FROM users u
            JOIN user_roles ur ON ur.user_id = u.id
            JOIN roles r ON r.id = ur.role_id
            WHERE u.is_active = 1
              AND r.code = 'OWNER_ADMIN'
              AND u.id != ?;
            """,
            (exclude_user_id,),
        ).fetchone()
        return int(row["cnt"])

    def update_user(
        self,
        actor_ctx: SecurityContext,
        *,
        user_id: int,
        full_name: str | None = None,
        is_active: bool | None = None,
        role_codes: list[str] | None = None,
    ) -> None:
        self.require_permission(actor_ctx, "admin.manage_users")

        with self.db.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (user_id,)).fetchone()
            if row is None:
                raise ValidationError("User not found.")

            current_roles = [
                r["code"]
                for r in conn.execute(
                    """
                    SELECT r.code FROM roles r
                    JOIN user_roles ur ON ur.role_id = r.id
                    WHERE ur.user_id = ?;
                    """,
                    (user_id,),
                ).fetchall()
            ]
            was_admin = "OWNER_ADMIN" in current_roles and int(row["is_active"]) == 1
            will_be_active = int(row["is_active"]) == 1 if is_active is None else bool(is_active)
            target_roles = current_roles if role_codes is None else list(role_codes)
            if not target_roles:
                raise ValidationError("User must have at least one assigned role.")

            # SEC-04: Last Administrator Protection
            will_be_admin = will_be_active and ("OWNER_ADMIN" in target_roles)
            if was_admin and not will_be_admin:
                other_admins = self._count_other_active_admins(conn, user_id)
                if other_admins == 0:
                    raise ValidationError(
                        "Cannot deactivate or remove OWNER_ADMIN from the sole active Administrator."
                    )

            new_name = str(row["full_name"]) if full_name is None else full_name.strip()
            if not new_name:
                raise ValidationError("Full name cannot be empty.")

            conn.execute(
                "UPDATE users SET full_name = ?, is_active = ? WHERE id = ?;",
                (new_name, 1 if will_be_active else 0, user_id),
            )
            if role_codes is not None:
                conn.execute("DELETE FROM user_roles WHERE user_id = ?;", (user_id,))
                for rcode in target_roles:
                    rrow = conn.execute("SELECT id FROM roles WHERE code = ?;", (rcode,)).fetchone()
                    if rrow is None:
                        raise ValidationError(f"Unknown role code '{rcode}'.")
                    conn.execute(
                        "INSERT INTO user_roles (user_id, role_id) VALUES (?, ?);",
                        (user_id, int(rrow["id"])),
                    )

            self.audit_repo.record_audit(
                conn,
                actor_id=actor_ctx.user_id,
                entity="users",
                entity_id=user_id,
                action="USER_UPDATED",
                before={
                    "full_name": row["full_name"],
                    "is_active": bool(row["is_active"]),
                    "roles": current_roles,
                },
                after={
                    "full_name": new_name,
                    "is_active": will_be_active,
                    "roles": target_roles,
                },
            )

    def reset_password(self, actor_ctx: SecurityContext, *, user_id: int, new_password: str) -> None:
        self.require_permission(actor_ctx, "admin.manage_users")
        if len(new_password) < 6:
            raise ValidationError("Password must be at least 6 characters.")
        pw_hash = hash_secret(new_password)
        with self.db.transaction(immediate=True) as conn:
            cur = conn.execute(
                "UPDATE users SET password_hash = ?, failed_login_count = 0, lockout_until = NULL WHERE id = ?;",
                (pw_hash, user_id),
            )
            if cur.rowcount == 0:
                raise ValidationError("User not found.")
            self.audit_repo.record_audit(
                conn,
                actor_id=actor_ctx.user_id,
                entity="users",
                entity_id=user_id,
                action="PASSWORD_RESET",
                after={"password_reset": True},
            )

    def reset_pin(
        self,
        actor_ctx: SecurityContext,
        *,
        user_id: int,
        new_pin: str | None,
        pin_min_length: int = 4,
    ) -> None:
        self.require_permission(actor_ctx, "admin.manage_users")
        if new_pin:
            if not new_pin.isdigit() or len(new_pin) < pin_min_length:
                raise ValidationError(f"Manager PIN must be at least {pin_min_length} numeric digits.")
            pin_hash = hash_secret(new_pin)
        else:
            pin_hash = None
        with self.db.transaction(immediate=True) as conn:
            cur = conn.execute("UPDATE users SET pin_hash = ? WHERE id = ?;", (pin_hash, user_id))
            if cur.rowcount == 0:
                raise ValidationError("User not found.")
            self.audit_repo.record_audit(
                conn,
                actor_id=actor_ctx.user_id,
                entity="users",
                entity_id=user_id,
                action="PIN_RESET",
                after={"pin_configured": pin_hash is not None},
            )

    def create_custom_role(
        self,
        actor_ctx: SecurityContext,
        *,
        code: str,
        name: str,
        description: str = "",
        permission_codes: list[str] | None = None,
    ) -> int:
        self.require_permission(actor_ctx, "admin.manage_users")
        clean_code = code.strip().upper().replace(" ", "_")
        clean_name = name.strip()
        if not clean_code or not clean_name:
            raise ValidationError("Role code and name are required.")

        with self.db.transaction(immediate=True) as conn:
            dup = conn.execute("SELECT 1 FROM roles WHERE code = ?;", (clean_code,)).fetchone()
            if dup is not None:
                raise ValidationError(f"Role '{clean_code}' already exists.")
            cur = conn.execute(
                "INSERT INTO roles (code, name, is_builtin, description) VALUES (?, ?, 0, ?);",
                (clean_code, clean_name, description.strip()),
            )
            role_id = int(cur.lastrowid)
            if permission_codes:
                self._set_role_permissions_in_tx(conn, role_id, clean_code, permission_codes)
            self.audit_repo.record_audit(
                conn,
                actor_id=actor_ctx.user_id,
                entity="roles",
                entity_id=role_id,
                action="ROLE_CREATED",
                after={"code": clean_code, "name": clean_name, "permissions": permission_codes or []},
            )
            return role_id

    def _set_role_permissions_in_tx(
        self,
        conn: sqlite3.Connection,
        role_id: int,
        role_code: str,
        permission_codes: list[str],
    ) -> None:
        if role_code == "OWNER_ADMIN" and "admin.manage_users" not in permission_codes:
            raise ValidationError("OWNER_ADMIN role must retain 'admin.manage_users' permission.")
        conn.execute("DELETE FROM role_permissions WHERE role_id = ?;", (role_id,))
        for pcode in permission_codes:
            prow = conn.execute("SELECT id FROM permissions WHERE code = ?;", (pcode,)).fetchone()
            if prow is None:
                raise ValidationError(f"Unknown permission code '{pcode}'.")
            conn.execute(
                "INSERT INTO role_permissions (role_id, permission_id) VALUES (?, ?);",
                (role_id, int(prow["id"])),
            )

    def update_role_permissions(
        self,
        actor_ctx: SecurityContext,
        *,
        role_id: int,
        permission_codes: list[str],
    ) -> None:
        self.require_permission(actor_ctx, "admin.manage_users")
        with self.db.transaction(immediate=True) as conn:
            rrow = conn.execute("SELECT code FROM roles WHERE id = ?;", (role_id,)).fetchone()
            if rrow is None:
                raise ValidationError("Role not found.")
            role_code = str(rrow["code"])
            old_perms = [
                r["code"]
                for r in conn.execute(
                    """
                    SELECT p.code FROM permissions p
                    JOIN role_permissions rp ON rp.permission_id = p.id
                    WHERE rp.role_id = ? ORDER BY p.code;
                    """,
                    (role_id,),
                ).fetchall()
            ]
            self._set_role_permissions_in_tx(conn, role_id, role_code, permission_codes)
            self.audit_repo.record_audit(
                conn,
                actor_id=actor_ctx.user_id,
                entity="roles",
                entity_id=role_id,
                action="ROLE_PERMISSIONS_UPDATED",
                before={"permissions": old_perms},
                after={"permissions": sorted(set(permission_codes))},
            )

    def list_users(self) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            users = conn.execute(
                "SELECT id, username, full_name, is_active, (pin_hash IS NOT NULL) AS has_pin, created_at FROM users ORDER BY id;"
            ).fetchall()
            result: list[dict[str, Any]] = []
            for u in users:
                d = dict(u)
                roles = conn.execute(
                    "SELECT r.code, r.name FROM roles r JOIN user_roles ur ON ur.role_id = r.id WHERE ur.user_id = ?;",
                    (u["id"],),
                ).fetchall()
                d["roles"] = [dict(r) for r in roles]
                result.append(d)
            return result

    def list_roles(self) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            roles = conn.execute("SELECT * FROM roles ORDER BY is_builtin DESC, id ASC;").fetchall()
            result: list[dict[str, Any]] = []
            for r in roles:
                d = dict(r)
                perms = conn.execute(
                    "SELECT p.code FROM permissions p JOIN role_permissions rp ON rp.permission_id = p.id WHERE rp.role_id = ? ORDER BY p.code;",
                    (r["id"],),
                ).fetchall()
                d["permissions"] = [str(p["code"]) for p in perms]
                result.append(d)
            return result

    def list_permissions(self) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            rows = conn.execute("SELECT * FROM permissions ORDER BY area, code;").fetchall()
            return [dict(r) for r in rows]
