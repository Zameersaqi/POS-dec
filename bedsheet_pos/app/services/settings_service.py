"""Transactional SettingsService with 4-scope resolution, caching, optimistic concurrency, and change signals (Section 18)."""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.config.errors import ValidationError
from app.config.paths import AppPaths
from app.config.settings_migrator import ensure_scope_defaults, migrate_deprecated_settings
from app.config.settings_registry import SettingsRegistry, SettingsValidator
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.repositories.audit_repo import AuditRepository
from app.repositories.settings_repo import SettingsRepository, StoredSettingRow
from app.services.auth_service import AuthService, SecurityContext

SettingsChangeCallback = Callable[[list[str]], None]


@dataclass(frozen=True)
class ResolvedSetting:
    key: str
    value: Any
    scope: str
    scope_owner_id: str
    version_int: int
    is_default: bool


class SettingsService:
    """Centralized configuration service enforcing validation, RBAC, scope isolation, and history."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        workstation: WorkstationIdentity,
        *,
        paths: AppPaths | None = None,
        registry: SettingsRegistry | None = None,
        settings_repo: SettingsRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.workstation = workstation
        self.paths = paths
        self.registry = registry or SettingsRegistry()
        self.validator = SettingsValidator(self.registry)
        self.repo = settings_repo or SettingsRepository()
        self.audit_repo = audit_repo or AuditRepository()
        self._listeners: list[SettingsChangeCallback] = []
        self._active_user_id: int | None = None
        self._cache: dict[tuple[str, str, str], StoredSettingRow] = {}
        self.initialize_workstation()

    def initialize_workstation(self) -> None:
        """Register workstation profile and ensure baseline scoped settings rows exist."""
        with self.db.transaction(immediate=True) as conn:
            self.repo.register_workstation(
                conn,
                workstation_id=self.workstation.workstation_id,
                machine_uuid=self.workstation.machine_uuid,
                hostname=self.workstation.hostname,
                counter_name=self.workstation.counter_name,
            )
            migrate_deprecated_settings(conn, self.registry)
            ensure_scope_defaults(
                conn,
                self.registry,
                workstation_id=self.workstation.workstation_id,
                user_id=self._active_user_id,
            )
        self.refresh_cache()

    def set_active_user(self, user_id: int | None) -> None:
        self._active_user_id = user_id
        if user_id is not None:
            with self.db.transaction(immediate=True) as conn:
                ensure_scope_defaults(
                    conn,
                    self.registry,
                    workstation_id=self.workstation.workstation_id,
                    user_id=user_id,
                )
        self.refresh_cache()

    def subscribe(self, callback: SettingsChangeCallback) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback: SettingsChangeCallback) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _notify(self, changed_keys: list[str]) -> None:
        for cb in list(self._listeners):
            cb(changed_keys)

    def refresh_cache(self) -> None:
        with self.db.read_only() as conn:
            rows = self.repo.list_all_rows(conn)
        self._cache = {(r.setting_key, r.scope, r.scope_owner_id): r for r in rows}

    def _owner_for_scope(self, scope: str, user_id: int | None = None, workstation_id: str | None = None) -> str:
        if scope in ("GLOBAL", "MODULE"):
            return ""
        if scope == "WORKSTATION":
            return workstation_id or self.workstation.workstation_id
        if scope == "USER":
            uid = user_id if user_id is not None else self._active_user_id
            if uid is None:
                raise ValidationError("No active user for USER-scoped setting.")
            return str(uid)
        raise ValidationError(f"Unsupported scope '{scope}'.")

    def resolve(
        self,
        key: str,
        *,
        user_id: int | None = None,
        workstation_id: str | None = None,
    ) -> ResolvedSetting:
        """Resolve setting value using precedence USER -> WORKSTATION -> MODULE -> GLOBAL -> Default."""
        defn = self.registry.get(key)
        uid = user_id if user_id is not None else self._active_user_id
        ws_id = workstation_id or self.workstation.workstation_id

        lookup_chain: list[tuple[str, str]] = []
        if defn.scope == "USER":
            if uid is not None:
                lookup_chain.append(("USER", str(uid)))
            lookup_chain.extend([("WORKSTATION", ws_id), ("MODULE", ""), ("GLOBAL", "")])
        elif defn.scope == "WORKSTATION":
            lookup_chain.extend([("WORKSTATION", ws_id), ("MODULE", ""), ("GLOBAL", "")])
        elif defn.scope == "MODULE":
            lookup_chain.extend([("MODULE", ""), ("GLOBAL", "")])
        else:
            lookup_chain.append(("GLOBAL", ""))

        for sc, owner in lookup_chain:
            row = self._cache.get((key, sc, owner))
            if row is not None:
                return ResolvedSetting(
                    key=key,
                    value=json.loads(row.value_json),
                    scope=sc,
                    scope_owner_id=owner,
                    version_int=row.version_int,
                    is_default=False,
                )

        default_owner = ""
        if defn.scope == "WORKSTATION":
            default_owner = ws_id
        elif defn.scope == "USER" and uid is not None:
            default_owner = str(uid)
        return ResolvedSetting(
            key=key,
            value=defn.default_value,
            scope=defn.scope,
            scope_owner_id=default_owner,
            version_int=0,
            is_default=True,
        )

    def get(self, key: str, *, user_id: int | None = None, workstation_id: str | None = None) -> Any:
        return self.resolve(key, user_id=user_id, workstation_id=workstation_id).value

    def get_all_effective(self, *, user_id: int | None = None, workstation_id: str | None = None) -> dict[str, Any]:
        return {
            defn.key: self.get(defn.key, user_id=user_id, workstation_id=workstation_id)
            for defn in self.registry.all_definitions()
        }

    def get_snapshot(self, *, user_id: int | None = None, workstation_id: str | None = None) -> dict[str, Any]:
        return self.get_all_effective(user_id=user_id, workstation_id=workstation_id)

    def set(
        self,
        ctx: SecurityContext,
        key: str,
        value: Any,
        *,
        reason: str = "",
        workstation_id: str | None = None,
    ) -> dict[str, int]:
        return self.save_settings(ctx, {key: value}, reason=reason, workstation_id=workstation_id)

    def save_settings(
        self,
        ctx: SecurityContext,
        updates: dict[str, Any],
        *,
        expected_versions: dict[str, int] | None = None,
        reason: str = "",
        workstation_id: str | None = None,
    ) -> dict[str, int]:
        """Validate, enforce RBAC & optimistic concurrency, persist, sync side tables, and audit."""
        if not updates:
            return {}

        # Enforce per-setting RBAC before opening write transaction
        for key in updates:
            defn = self.registry.get(key)
            if defn.required_permission is not None:
                self.auth_service.require_permission(ctx, defn.required_permission)

        effective_now = self.get_all_effective(user_id=ctx.user_id, workstation_id=workstation_id)

        with self.db.transaction(immediate=True) as conn:
            max_inv_num = self.repo.get_max_existing_invoice_number(conn)
            validated = self.validator.validate_batch(
                updates,
                effective_now,
                max_existing_invoice_num=max_inv_num,
            )

            new_versions: dict[str, int] = {}
            shop_updates: dict[str, Any] = {}
            inv_prefix: str | None = None
            inv_next: int | None = None

            for key, clean_val in validated.items():
                defn = self.registry.get(key)
                owner = self._owner_for_scope(defn.scope, user_id=ctx.user_id, workstation_id=workstation_id)
                exp_ver = expected_versions.get(key) if expected_versions else None
                new_ver = self.repo.upsert_with_concurrency(
                    conn,
                    setting_key=key,
                    scope=defn.scope,
                    scope_owner_id=owner,
                    value=clean_val,
                    value_type=defn.value_type,
                    expected_version=exp_ver,
                    changed_by=ctx.user_id,
                    change_reason=reason,
                )
                new_versions[key] = new_ver

                if defn.audit_level in ("Yes", "Mandatory"):
                    self.audit_repo.record_audit(
                        conn,
                        actor_id=ctx.user_id,
                        entity="settings_values",
                        entity_id=f"{key}:{defn.scope}:{owner}",
                        action="SETTING_UPDATED",
                        before=effective_now.get(key),
                        after=clean_val,
                        reason=reason,
                    )

                if key == "shop.name":
                    shop_updates["shop_name"] = clean_val
                elif key == "shop.urdu_name":
                    shop_updates["urdu_name"] = clean_val
                elif key == "shop.logo_path":
                    shop_updates["logo_path"] = clean_val
                elif key == "shop.tagline":
                    shop_updates["tagline"] = clean_val
                elif key == "reg.currency_symbol":
                    shop_updates["currency_symbol"] = clean_val
                elif key == "reg.timezone":
                    shop_updates["timezone"] = clean_val
                elif key == "inv.prefix":
                    inv_prefix = str(clean_val)
                elif key == "inv.next_number":
                    inv_next = int(clean_val)
                elif key == "hw.workstation_name":
                    self.repo.register_workstation(
                        conn,
                        workstation_id=self.workstation.workstation_id,
                        machine_uuid=self.workstation.machine_uuid,
                        hostname=self.workstation.hostname,
                        counter_name=str(clean_val),
                    )

            if shop_updates:
                self.repo.update_shop_profile(conn, fields=shop_updates, updated_by=ctx.user_id)
            if inv_prefix is not None or inv_next is not None:
                self.repo.sync_invoice_sequence(conn, prefix=inv_prefix, next_val=inv_next)

        self.refresh_cache()
        self._notify(list(validated.keys()))
        return new_versions

    def reset_category(self, ctx: SecurityContext, category_id: int, *, reason: str = "Category reset") -> dict[str, int]:
        defs = [d for d in self.registry.by_category(category_id) if not d.locked and not d.read_only]
        updates = {d.key: d.default_value for d in defs}
        return self.save_settings(ctx, updates, reason=reason)

    def restore_all_defaults(self, ctx: SecurityContext, *, reason: str = "Restore all defaults") -> dict[str, int]:
        defs = [d for d in self.registry.all_definitions() if not d.locked and not d.read_only]
        updates = {d.key: d.default_value for d in defs}
        return self.save_settings(ctx, updates, reason=reason)

    def export_settings_json(self, ctx: SecurityContext) -> str:
        """Export GLOBAL, MODULE, and current USER settings JSON (ST-14)."""
        self.refresh_cache()
        export_items: list[dict[str, Any]] = []
        for defn in self.registry.all_definitions():
            if defn.backup_policy == "No" or defn.read_only:
                continue
            resolved = self.resolve(defn.key, user_id=ctx.user_id)
            export_items.append(
                {
                    "setting_key": defn.key,
                    "scope": defn.scope,
                    "value": resolved.value,
                }
            )
        return json.dumps({"schema_version": 4, "settings": export_items}, indent=2, ensure_ascii=False)

    def import_settings_json(self, ctx: SecurityContext, raw_json: str, *, reason: str = "JSON settings import") -> dict[str, int]:
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValidationError("Invalid settings JSON file.") from exc
        items = payload.get("settings")
        if not isinstance(items, list):
            raise ValidationError("Invalid settings JSON structure: missing 'settings' list.")

        updates: dict[str, Any] = {}
        for item in items:
            key = str(item.get("setting_key", ""))
            if not key:
                continue
            defn = self.registry.get(key)
            if defn.locked or defn.read_only:
                continue
            updates[key] = item.get("value")
        return self.save_settings(ctx, updates, reason=reason)

    def complete_first_run_setup(
        self,
        *,
        shop_name: str,
        urdu_name: str = "",
        tagline: str = "",
        address: str = "",
        city: str = "",
        phone: str = "",
        secondary_phone: str = "",
        ntn_number: str = "",
        strn_number: str = "",
        logo_source_path: str = "",
        counter_name: str = "Counter-1",
        owner_username: str,
        owner_full_name: str,
        owner_password: str,
        owner_pin: str,
    ) -> SecurityContext:
        """First-run wizard transaction: creates initial Owner/Admin, saves shop identity & local logo."""
        clean_shop = shop_name.strip()
        if not clean_shop:
            raise ValidationError("Shop Name (English) is required.")

        stored_logo_path = ""
        if logo_source_path and Path(logo_source_path).is_file():
            src = Path(logo_source_path)
            if self.paths is not None:
                self.paths.ensure_directories()
                dest = self.paths.data_dir / f"shop_logo{src.suffix.lower()}"
                shutil.copy2(src, dest)
                stored_logo_path = str(dest)
            else:
                stored_logo_path = str(src)

        try:
            owner_id = self.auth_service.create_user(
                None,
                username=owner_username,
                full_name=owner_full_name,
                password=owner_password,
                pin=owner_pin,
                role_codes=["OWNER_ADMIN"],
                bootstrap_mode=True,
            )
        except ValidationError as exc:
            if "already exists" in str(exc).lower():
                from app.services.auth_service import hash_secret
                with self.db.transaction(immediate=True) as conn:
                    row = conn.execute(
                        "SELECT id FROM users WHERE lower(username) = lower(?);",
                        (owner_username.strip(),),
                    ).fetchone()
                    if row is not None:
                        owner_id = int(row["id"])
                        pw_hash = hash_secret(owner_password)
                        pin_hash = hash_secret(owner_pin) if owner_pin else None
                        conn.execute(
                            "UPDATE users SET full_name = ?, password_hash = ?, pin_hash = ?, is_active = 1 WHERE id = ?;",
                            (owner_full_name.strip(), pw_hash, pin_hash, owner_id),
                        )
                    else:
                        raise
            else:
                raise

        with self.db.transaction(immediate=True) as conn:
            owner_ctx = self.auth_service.build_context_for_user(conn, owner_id)
            self.repo.update_shop_profile(
                conn,
                fields={
                    "shop_name": clean_shop,
                    "urdu_name": urdu_name.strip(),
                    "tagline": tagline.strip(),
                    "logo_path": stored_logo_path,
                    "address": address.strip(),
                    "city": city.strip(),
                    "phone": phone.strip(),
                    "secondary_phone": secondary_phone.strip(),
                    "ntn_number": ntn_number.strip(),
                    "strn_number": strn_number.strip(),
                },
                updated_by=owner_id,
            )
            self.repo.upsert_with_concurrency(
                conn,
                setting_key="shop.setup_completed",
                scope="GLOBAL",
                scope_owner_id="",
                value=True,
                value_type="BOOL",
                expected_version=None,
                changed_by=owner_id,
                change_reason="First-run setup completed",
            )

        self.save_settings(
            owner_ctx,
            {
                "shop.name": clean_shop,
                "shop.urdu_name": urdu_name.strip(),
                "shop.tagline": tagline.strip(),
                "shop.logo_path": stored_logo_path,
                "hw.workstation_name": counter_name.strip() or "Counter-1",
            },
            reason="First-run setup wizard",
        )
        self.set_active_user(owner_id)
        return owner_ctx
