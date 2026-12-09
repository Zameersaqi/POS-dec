"""Catalogue, Global Product Code Sequence, Variant Matrix, Pricing & Promotions Service."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.config.errors import DuplicateCodeError, ProductNotFoundError, ValidationError
from app.database.connection import DatabaseManager
from app.database.seed_loader import FAMILY_TEMPLATE_MAP, ensure_catalogue_taxonomy_seeded
from app.domain.pricing import PriceResolutionResult, compute_effective_price
from app.repositories.audit_repo import AuditRepository
from app.repositories.product_repo import ProductRepository, normalize_attribute_signature
from app.services.auth_service import AuthService, SecurityContext
from app.services.settings_service import SettingsService
from app.domain.quantity import to_milli
from app.repositories.inventory_repo import InventoryRepository


class ProductService:
    """Service layer managing 12 textile families, global numeric SKU codes (1001+), pricing, and RBAC cost masking."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        *,
        product_repo: ProductRepository | None = None,
        audit_repo: AuditRepository | None = None,
        auto_seed_taxonomy: bool = True,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.repo = product_repo or ProductRepository()
        self.audit_repo = audit_repo or AuditRepository()
        if auto_seed_taxonomy:
            with self.db.transaction(immediate=True) as conn:
                ensure_catalogue_taxonomy_seeded(conn)

    @staticmethod
    def _mask_cost_if_unauthorized(ctx: SecurityContext | None, row: dict[str, Any]) -> dict[str, Any]:
        can_view_cost = ctx is not None and ctx.has_permission("products.view_cost")
        if not can_view_cost:
            copy = dict(row)
            copy["wac_cost_paisa"] = None
            return copy
        return row

    # --- Taxonomy Lookups & Category CRUD ---
    def list_categories(self, ctx: Any = None, *, active_only: bool = True) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            return self.repo.list_categories(conn, active_only=active_only)

    def get_or_create_quick_item(
        self,
        ctx: SecurityContext,
        *,
        name: str = "Quick Custom Item",
        price_paisa: int = 0,
        unit_code: str = "PCS",
    ) -> dict[str, Any]:
        """Fast creation or retrieval of uncataloged/custom retail item for 2-second counter checkout."""
        self.auth_service.require_permission(ctx, "pos.create_sale")
        clean_name = name.strip() or "Quick Custom Item"
        seq_start = int(self.settings_service.get("prod.code_sequence_start") or 1001)
        default_tax_id = int(self.settings_service.get("tax.default_profile_id") or 1)

        with self.db.transaction(immediate=True) as conn:
            unit = self.repo.get_unit_by_code(conn, unit_code) or self.repo.get_unit_by_code(conn, "PCS")
            if unit is None:
                unit_row = conn.execute("SELECT * FROM units ORDER BY id ASC LIMIT 1;").fetchone()
                unit = dict(unit_row) if unit_row else {"id": 1, "code": "PCS"}
            unit_id = int(unit["id"])

            found = conn.execute(
                """
                SELECT v.id
                FROM variants v
                JOIN products p ON p.id = v.product_id
                WHERE v.is_active = 1
                  AND p.is_active = 1
                  AND lower(p.name_en) = lower(?)
                  AND p.base_unit_id = ?
                LIMIT 1;
                """,
                (clean_name, unit_id),
            ).fetchone()
            if found is not None:
                row = self.repo.get_variant(conn, int(found["id"]))
                if row is not None:
                    row["retail_price_paisa"] = int(price_paisa)
                    row["wholesale_price_paisa"] = int(price_paisa)
                    return row

            cat = conn.execute("SELECT id FROM categories WHERE is_active = 1 ORDER BY id ASC LIMIT 1;").fetchone()
            cat_id = int(cat["id"]) if cat is not None else 1

            prod_id = self.repo.create_product(
                conn,
                category_id=cat_id,
                brand_id=None,
                name_en=clean_name,
                name_urdu="کسٹم آئٹم",
                short_name=clean_name[:24],
                item_type="STANDARD",
                base_unit_id=unit_id,
                tax_profile_id=default_tax_id,
                track_stock=0,
                enforce_min_price=0,
            )
            sku = self.repo.allocate_next_product_code(conn, fallback_start=seq_start)
            var_id = self.repo.create_variant(
                conn,
                product_id=prod_id,
                sku=sku,
                attribute_signature="",
                retail_price_paisa=int(price_paisa),
                wholesale_price_paisa=int(price_paisa),
                min_price_paisa=0,
                wac_cost_paisa=0,
                reorder_level_milli=0,
            )
            row = self.repo.get_variant(conn, var_id)
            assert row is not None
            return row

    def create_category(
        self,
        ctx: SecurityContext,
        *,
        name: str,
        urdu_name: str = "",
        parent_id: int | None = None,
    ) -> int:
        self.auth_service.require_permission(ctx, "products.create")
        with self.db.transaction(immediate=True) as conn:
            cat_id = self.repo.create_category(conn, name=name, urdu_name=urdu_name, parent_id=parent_id)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="categories",
                entity_id=cat_id,
                action="CATEGORY_CREATED",
                after={"name": name.strip(), "parent_id": parent_id},
            )
            return cat_id

    def update_category(
        self,
        ctx: SecurityContext,
        *,
        category_id: int,
        name: str | None = None,
        urdu_name: str | None = None,
        is_active: bool | None = None,
    ) -> None:
        self.auth_service.require_permission(ctx, "products.edit")
        with self.db.transaction(immediate=True) as conn:
            self.repo.update_category(conn, category_id=category_id, name=name, urdu_name=urdu_name, is_active=is_active)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="categories",
                entity_id=category_id,
                action="CATEGORY_UPDATED",
                after={"name": name, "urdu_name": urdu_name, "is_active": is_active},
            )

    def list_brands(self, *, active_only: bool = True) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            return self.repo.list_brands(conn, active_only=active_only)

    def create_brand(self, ctx: SecurityContext, *, name: str) -> int:
        self.auth_service.require_permission(ctx, "products.create")
        with self.db.transaction(immediate=True) as conn:
            brand_id = self.repo.get_or_create_brand(conn, name)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="brands",
                entity_id=brand_id,
                action="BRAND_CREATED",
                after={"name": name.strip()},
            )
            return brand_id

    def list_units(self) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            return self.repo.list_units(conn)

    def list_tax_profiles(self) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            return self.repo.list_tax_profiles(conn)

    def list_attributes(self) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            return self.repo.list_attributes_with_values(conn)

    def get_next_product_code_preview(self) -> int:
        start_cfg = int(self.settings_service.get("prod.code_sequence_start") or 1001)
        with self.db.read_only() as conn:
            return self.repo.get_next_product_code_preview(conn, fallback_start=start_cfg)

    def default_template_for_category(self, category_id: int) -> dict[str, Any]:
        """Determine default item_type, unit_code, and track_stock from root family."""
        with self.db.read_only() as conn:
            cur_id: int | None = category_id
            root_name = ""
            while cur_id is not None:
                cat = self.repo.get_category(conn, cur_id)
                if cat is None:
                    break
                root_name = str(cat["name"])
                cur_id = int(cat["parent_id"]) if cat["parent_id"] is not None else None
        fam = FAMILY_TEMPLATE_MAP.get(root_name)
        if fam:
            return {
                "item_type": fam.default_item_type,
                "unit_code": fam.default_unit_code,
                "track_stock": fam.track_stock,
            }
        return {"item_type": "STANDARD", "unit_code": "PCS", "track_stock": 1}

    # --- Product & Variant Creation ---
    def create_product_with_variant(
        self,
        ctx: SecurityContext,
        *,
        category_id: int,
        name_en: str,
        name_urdu: str = "",
        short_name: str = "",
        brand_name: str | None = None,
        item_type: str = "STANDARD",
        base_unit_code: str = "PCS",
        tax_profile_id: int | None = None,
        enforce_min_price: bool = True,
        attributes: dict[str, str] | None = None,
        retail_price_paisa: int = 0,
        wholesale_price_paisa: int = 0,
        min_price_paisa: int = 0,
        reorder_level_milli: int = 0,
        manufacturer_barcode: str = "",
        initial_stock_qty: str | int | Decimal = 0,
    ) -> tuple[int, int, str]:
        """Atomically create parent product + first variant using global 1001+ sequence."""
        self.auth_service.require_permission(ctx, "products.create")
        if not name_en.strip():
            raise ValidationError("Product Name (English) is required.")
        self._validate_prices(retail_price_paisa, wholesale_price_paisa, min_price_paisa, enforce_min_price)

        seq_start = int(self.settings_service.get("prod.code_sequence_start") or 1001)
        sync_bc = bool(self.settings_service.get("prod.sync_barcode_to_code"))
        default_tax_id = int(self.settings_service.get("tax.default_profile_id") or 1)

        with self.db.transaction(immediate=True) as conn:
            cat = self.repo.get_category(conn, category_id)
            if cat is None or int(cat["is_active"]) != 1:
                raise ValidationError("Selected category is inactive or does not exist.")
            unit = self.repo.get_unit_by_code(conn, base_unit_code)
            if unit is None:
                raise ValidationError(f"Unknown unit '{base_unit_code}'.")
            brand_id = self.repo.get_or_create_brand(conn, brand_name) if (brand_name and brand_name.strip()) else None
            track_stock = 0 if item_type == "SERVICE" else 1
            eff_tax_id = tax_profile_id if tax_profile_id is not None else default_tax_id

            product_id = self.repo.create_product(
                conn,
                category_id=category_id,
                brand_id=brand_id,
                name_en=name_en,
                name_urdu=name_urdu,
                short_name=short_name,
                item_type=item_type,
                base_unit_id=int(unit["id"]),
                tax_profile_id=eff_tax_id,
                track_stock=track_stock,
                enforce_min_price=1 if enforce_min_price else 0,
            )

            variant_id, sku = self._create_variant_in_tx(
                conn,
                actor_id=ctx.user_id,
                product_id=product_id,
                attributes=attributes or {},
                retail_price_paisa=retail_price_paisa,
                wholesale_price_paisa=wholesale_price_paisa,
                min_price_paisa=min_price_paisa,
                reorder_level_milli=reorder_level_milli,
                manufacturer_barcode=manufacturer_barcode,
                seq_start=seq_start,
                sync_barcode=sync_bc,
                enforce_min_price=enforce_min_price,
                initial_stock_qty=initial_stock_qty,
            )

            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="products",
                entity_id=product_id,
                action="PRODUCT_CREATED",
                after={"name_en": name_en.strip(), "first_sku": sku, "item_type": item_type},
            )
            return product_id, variant_id, sku

    def create_variant(
        self,
        ctx: SecurityContext,
        *,
        product_id: int,
        attributes: dict[str, str] | None = None,
        retail_price_paisa: int = 0,
        wholesale_price_paisa: int = 0,
        min_price_paisa: int = 0,
        reorder_level_milli: int = 0,
        manufacturer_barcode: str = "",
        initial_stock_qty: str | int | Decimal = 0,
    ) -> tuple[int, str]:
        self.auth_service.require_permission(ctx, "products.create")
        seq_start = int(self.settings_service.get("prod.code_sequence_start") or 1001)
        sync_bc = bool(self.settings_service.get("prod.sync_barcode_to_code"))

        with self.db.transaction(immediate=True) as conn:
            prod = self.repo.get_product(conn, product_id)
            if prod is None:
                raise ProductNotFoundError(f"Parent product #{product_id} not found.")
            enforce_min = bool(prod["enforce_min_price"])
            self._validate_prices(retail_price_paisa, wholesale_price_paisa, min_price_paisa, enforce_min)

            return self._create_variant_in_tx(
                conn,
                actor_id=ctx.user_id,
                product_id=product_id,
                attributes=attributes or {},
                retail_price_paisa=retail_price_paisa,
                wholesale_price_paisa=wholesale_price_paisa,
                min_price_paisa=min_price_paisa,
                reorder_level_milli=reorder_level_milli,
                manufacturer_barcode=manufacturer_barcode,
                seq_start=seq_start,
                sync_barcode=sync_bc,
                enforce_min_price=enforce_min,
                initial_stock_qty=initial_stock_qty,
            )

    def _create_variant_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        actor_id: int | None,
        product_id: int,
        attributes: dict[str, str],
        retail_price_paisa: int,
        wholesale_price_paisa: int,
        min_price_paisa: int,
        reorder_level_milli: int,
        manufacturer_barcode: str,
        seq_start: int,
        sync_barcode: bool,
        enforce_min_price: bool,
        explicit_sku: str | None = None,
        initial_stock_qty: str | int | Decimal = 0,
    ) -> tuple[int, str]:
        self._validate_prices(retail_price_paisa, wholesale_price_paisa, min_price_paisa, enforce_min_price)
        sig = normalize_attribute_signature(attributes)

        if explicit_sku and explicit_sku.strip():
            sku = explicit_sku.strip()
            if sku.isdigit():
                self.repo.bump_product_code_sequence_at_least(conn, int(sku) + 1)
        else:
            sku = self.repo.allocate_next_product_code(conn, fallback_start=seq_start)

        variant_id = self.repo.create_variant(
            conn,
            product_id=product_id,
            sku=sku,
            attribute_signature=sig,
            retail_price_paisa=retail_price_paisa,
            wholesale_price_paisa=wholesale_price_paisa,
            min_price_paisa=min_price_paisa,
            reorder_level_milli=reorder_level_milli,
        )
        if attributes:
            self.repo.set_variant_attributes(conn, variant_id, attributes)
        if sync_barcode:
            self.repo.add_barcode(conn, variant_id=variant_id, barcode=sku, is_primary=True, source="INTERNAL")
        if manufacturer_barcode and manufacturer_barcode.strip():
            clean_mfg = manufacturer_barcode.strip()
            if clean_mfg != sku:
                self.repo.add_barcode(
                    conn,
                    variant_id=variant_id,
                    barcode=clean_mfg,
                    is_primary=not sync_barcode,
                    source="MANUFACTURER",
                )

        if retail_price_paisa > 0:
            self.repo.record_price_change(
                conn, variant_id=variant_id, field="retail", old_paisa=0, new_paisa=retail_price_paisa, changed_by=actor_id
            )
        if wholesale_price_paisa > 0:
            self.repo.record_price_change(
                conn, variant_id=variant_id, field="wholesale", old_paisa=0, new_paisa=wholesale_price_paisa, changed_by=actor_id
            )
        if min_price_paisa > 0:
            self.repo.record_price_change(
                conn, variant_id=variant_id, field="min", old_paisa=0, new_paisa=min_price_paisa, changed_by=actor_id
            )

        qty_milli = to_milli(initial_stock_qty)
        if qty_milli > 0:
            prod = self.repo.get_product(conn, product_id)
            if prod and int(prod["track_stock"]):
                inv_repo = InventoryRepository()
                loc = inv_repo.get_location_by_code(conn, "SELLABLE")
                if loc:
                    inv_repo.append_movement_and_update_balance(
                        conn,
                        variant_id=variant_id,
                        location_id=int(loc["id"]),
                        qty_in_milli=qty_milli,
                        qty_out_milli=0,
                        source_type="OPENING_STOCK",
                        unit_cost_snapshot_paisa=0,
                        created_by=actor_id,
                        allow_negative=True,
                    )

        return variant_id, sku

    @staticmethod
    def _validate_prices(
        retail_price_paisa: int, wholesale_price_paisa: int, min_price_paisa: int, enforce_min_price: bool
    ) -> None:
        if retail_price_paisa < 0 or wholesale_price_paisa < 0 or min_price_paisa < 0:
            raise ValidationError("Prices cannot be negative.")
        if enforce_min_price and retail_price_paisa > 0 and min_price_paisa > retail_price_paisa:
            raise ValidationError("Minimum selling price cannot exceed Retail price.")

    # --- Update, Prices, Code Override, Barcodes, Archive ---
    def update_product(
        self,
        ctx: SecurityContext,
        *,
        product_id: int,
        name_en: str | None = None,
        name_urdu: str | None = None,
        short_name: str | None = None,
        category_id: int | None = None,
        brand_name: str | None = None,
        tax_profile_id: int | None = None,
        enforce_min_price: bool | None = None,
    ) -> None:
        self.auth_service.require_permission(ctx, "products.edit")
        with self.db.transaction(immediate=True) as conn:
            existing = self.repo.get_product(conn, product_id)
            if existing is None:
                raise ProductNotFoundError("Product not found.")
            fields: dict[str, Any] = {}
            if name_en is not None:
                if not name_en.strip():
                    raise ValidationError("Product Name (English) cannot be empty.")
                fields["name_en"] = name_en.strip()
            if name_urdu is not None:
                fields["name_urdu"] = name_urdu.strip()
            if short_name is not None:
                fields["short_name"] = short_name.strip()
            if category_id is not None:
                fields["category_id"] = category_id
            if brand_name is not None:
                fields["brand_id"] = (
                    self.repo.get_or_create_brand(conn, brand_name) if brand_name.strip() else None
                )
            if tax_profile_id is not None:
                fields["tax_profile_id"] = tax_profile_id
            if enforce_min_price is not None:
                fields["enforce_min_price"] = 1 if enforce_min_price else 0
            self.repo.update_product(conn, product_id=product_id, fields=fields)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="products",
                entity_id=product_id,
                action="PRODUCT_UPDATED",
                after=fields,
            )

    def update_variant_prices(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        retail_price_paisa: int | None = None,
        wholesale_price_paisa: int | None = None,
        min_price_paisa: int | None = None,
        reorder_level_milli: int | None = None,
    ) -> None:
        self.auth_service.require_permission(ctx, "products.edit_price")
        with self.db.transaction(immediate=True) as conn:
            v = self.repo.ensure_require_variant(conn, variant_id)
            new_ret = int(v["retail_price_paisa"]) if retail_price_paisa is None else int(retail_price_paisa)
            new_wh = int(v["wholesale_price_paisa"]) if wholesale_price_paisa is None else int(wholesale_price_paisa)
            new_min = int(v["min_price_paisa"]) if min_price_paisa is None else int(min_price_paisa)
            new_reo = int(v["reorder_level_milli"]) if reorder_level_milli is None else max(0, int(reorder_level_milli))

            self._validate_prices(new_ret, new_wh, new_min, bool(v["enforce_min_price"]))

            conn.execute(
                """
                UPDATE variants
                SET retail_price_paisa = ?,
                    wholesale_price_paisa = ?,
                    min_price_paisa = ?,
                    reorder_level_milli = ?
                WHERE id = ?;
                """,
                (new_ret, new_wh, new_min, new_reo, variant_id),
            )
            self.repo.record_price_change(
                conn, variant_id=variant_id, field="retail", old_paisa=int(v["retail_price_paisa"]), new_paisa=new_ret, changed_by=ctx.user_id
            )
            self.repo.record_price_change(
                conn, variant_id=variant_id, field="wholesale", old_paisa=int(v["wholesale_price_paisa"]), new_paisa=new_wh, changed_by=ctx.user_id
            )
            self.repo.record_price_change(
                conn, variant_id=variant_id, field="min", old_paisa=int(v["min_price_paisa"]), new_paisa=new_min, changed_by=ctx.user_id
            )

    def override_variant_code(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        new_code: str,
        approver_username: str,
        approver_pin: str,
        reason: str,
    ) -> None:
        """Owner-only override of system-assigned numeric Product Code (SEQ-05)."""
        self.auth_service.require_permission(ctx, "products.edit_code")
        approver_ctx = self.auth_service.verify_manager_pin(
            approver_username, approver_pin, required_permission="products.edit_code"
        )
        clean_code = new_code.strip()
        if not clean_code.isdigit() or int(clean_code) < 1:
            raise ValidationError("Manual product code override must be a positive integer.")
        clean_code = str(int(clean_code))
        if not reason.strip():
            raise ValidationError("Audit reason is required to override a Product Code.")

        with self.db.transaction(immediate=True) as conn:
            v = self.repo.ensure_require_variant(conn, variant_id)
            old_sku = str(v["sku"])
            if old_sku == clean_code:
                return
            dup_sku = conn.execute(
                "SELECT id FROM variants WHERE sku = ? AND id != ?;", (clean_code, variant_id)
            ).fetchone()
            dup_bc = conn.execute(
                "SELECT variant_id FROM variant_barcodes WHERE barcode = ? AND variant_id != ?;",
                (clean_code, variant_id),
            ).fetchone()
            if dup_sku is not None or dup_bc is not None:
                raise DuplicateCodeError(f"Code '{clean_code}' is already in use by another variant.")

            conn.execute("UPDATE variants SET sku = ? WHERE id = ?;", (clean_code, variant_id))
            # Keep primary INTERNAL barcode synced to new numeric code
            conn.execute("DELETE FROM variant_barcodes WHERE variant_id = ? AND is_primary = 1 AND source = 'INTERNAL';", (variant_id,))
            conn.execute("UPDATE variant_barcodes SET is_primary = 0 WHERE variant_id = ?;", (variant_id,))
            if bool(self.settings_service.get("prod.sync_barcode_to_code")):
                conn.execute(
                    "INSERT INTO variant_barcodes (variant_id, barcode, is_primary, source) VALUES (?, ?, 1, 'INTERNAL');",
                    (variant_id, clean_code),
                )
            self.repo.bump_product_code_sequence_at_least(conn, int(clean_code) + 1)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                approver_id=approver_ctx.user_id,
                entity="variants",
                entity_id=variant_id,
                action="PRODUCT_CODE_OVERRIDDEN",
                before={"sku": old_sku},
                after={"sku": clean_code},
                reason=reason.strip(),
            )

    def add_barcode_alias(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        barcode: str,
        source: str = "MANUFACTURER",
    ) -> int:
        self.auth_service.require_permission(ctx, "products.edit")
        with self.db.transaction(immediate=True) as conn:
            self.repo.ensure_require_variant(conn, variant_id)
            bc_id = self.repo.add_barcode(conn, variant_id=variant_id, barcode=barcode, is_primary=False, source=source)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="variant_barcodes",
                entity_id=bc_id,
                action="BARCODE_ALIAS_ADDED",
                after={"variant_id": variant_id, "barcode": barcode.strip(), "source": source},
            )
            return bc_id

    def get_variant_attributes(self, ctx: SecurityContext, variant_id: int) -> dict[str, str]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            self.repo.ensure_require_variant(conn, variant_id)
            return self.repo.get_variant_attributes_map(conn, variant_id)

    def update_variant_attributes(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        attributes: dict[str, str],
    ) -> str:
        self.auth_service.require_permission(ctx, "products.edit")
        sig = normalize_attribute_signature(attributes)
        with self.db.transaction(immediate=True) as conn:
            v = self.repo.ensure_require_variant(conn, variant_id)
            old_sig = str(v["attribute_signature"])
            if old_sig == sig:
                self.repo.set_variant_attributes(conn, variant_id, attributes)
                return sig
            self.repo.update_variant_signature_and_attributes(
                conn,
                variant_id=variant_id,
                product_id=int(v["product_id"]),
                attribute_signature=sig,
                attributes=attributes,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="variants",
                entity_id=variant_id,
                action="VARIANT_ATTRIBUTES_UPDATED",
                before={"attribute_signature": old_sig},
                after={"attribute_signature": sig},
            )
            return sig

    def list_variant_barcodes(self, ctx: SecurityContext, variant_id: int) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            self.repo.ensure_require_variant(conn, variant_id)
            return self.repo.list_barcodes_for_variant(conn, variant_id)

    def set_primary_barcode(self, ctx: SecurityContext, *, variant_id: int, barcode_id: int) -> None:
        self.auth_service.require_permission(ctx, "products.edit")
        with self.db.transaction(immediate=True) as conn:
            self.repo.ensure_require_variant(conn, variant_id)
            self.repo.set_primary_barcode(conn, variant_id=variant_id, barcode_id=barcode_id)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="variant_barcodes",
                entity_id=barcode_id,
                action="BARCODE_PRIMARY_CHANGED",
                after={"variant_id": variant_id, "barcode_id": barcode_id},
            )

    def remove_barcode_alias(self, ctx: SecurityContext, *, variant_id: int, barcode_id: int) -> None:
        self.auth_service.require_permission(ctx, "products.edit")
        with self.db.transaction(immediate=True) as conn:
            self.repo.ensure_require_variant(conn, variant_id)
            removed = self.repo.delete_barcode(conn, variant_id=variant_id, barcode_id=barcode_id)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="variant_barcodes",
                entity_id=barcode_id,
                action="BARCODE_ALIAS_REMOVED",
                before={"variant_id": variant_id, "barcode": removed},
            )

    def reorder_products(self, ctx: SecurityContext, *, ordered_product_ids: list[int]) -> None:
        self.auth_service.require_permission(ctx, "products.edit")
        with self.db.transaction(immediate=True) as conn:
            self.repo.reorder_products(conn, ordered_product_ids)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="products",
                entity_id=ordered_product_ids[0] if ordered_product_ids else 0,
                action="PRODUCTS_REORDERED",
                after={"count": len(ordered_product_ids)},
            )

    def duplicate_product(
        self,
        ctx: SecurityContext,
        *,
        source_product_id: int,
        new_name_en: str | None = None,
        copy_all_variants: bool = True,
    ) -> tuple[int, list[tuple[int, str]]]:
        """Clone an existing product and its active variants with fresh 1001+ SKUs and zero stock."""
        self.auth_service.require_permission(ctx, "products.create")
        seq_start = int(self.settings_service.get("prod.code_sequence_start") or 1001)
        sync_bc = bool(self.settings_service.get("prod.sync_barcode_to_code"))

        with self.db.transaction(immediate=True) as conn:
            src = self.repo.get_product(conn, source_product_id)
            if src is None:
                raise ProductNotFoundError(f"Source product #{source_product_id} not found.")
            target_name = (new_name_en or f"{src['name_en']} (Copy)").strip()
            if not target_name:
                raise ValidationError("New Product Name (English) is required for duplication.")

            variants = self.repo.list_variants_for_product(conn, source_product_id, active_only=True)
            if not variants:
                variants = self.repo.list_variants_for_product(conn, source_product_id, active_only=False)
            if not variants:
                raise ValidationError("Source product has no variants to duplicate.")
            if not copy_all_variants:
                variants = variants[:1]

            new_prod_id = self.repo.create_product(
                conn,
                category_id=int(src["category_id"]),
                brand_id=int(src["brand_id"]) if src["brand_id"] is not None else None,
                name_en=target_name,
                name_urdu=str(src["name_urdu"] or ""),
                short_name=str(src["short_name"] or ""),
                item_type=str(src["item_type"]),
                base_unit_id=int(src["base_unit_id"]),
                tax_profile_id=int(src["tax_profile_id"]) if src["tax_profile_id"] is not None else None,
                track_stock=int(src["track_stock"]),
                enforce_min_price=int(src["enforce_min_price"]),
            )
            created: list[tuple[int, str]] = []
            for v in variants:
                attrs = self.repo.get_variant_attributes_map(conn, int(v["id"]))
                vid, sku = self._create_variant_in_tx(
                    conn,
                    actor_id=ctx.user_id,
                    product_id=new_prod_id,
                    attributes=attrs,
                    retail_price_paisa=int(v["retail_price_paisa"]),
                    wholesale_price_paisa=int(v["wholesale_price_paisa"]),
                    min_price_paisa=int(v["min_price_paisa"]),
                    reorder_level_milli=int(v["reorder_level_milli"]),
                    manufacturer_barcode="",
                    seq_start=seq_start,
                    sync_barcode=sync_bc,
                    enforce_min_price=bool(src["enforce_min_price"]),
                )
                created.append((vid, sku))

            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="products",
                entity_id=new_prod_id,
                action="PRODUCT_DUPLICATED",
                before={"source_product_id": source_product_id},
                after={"name_en": target_name, "created_skus": [s for _, s in created]},
            )
            return new_prod_id, created

    def inspect_variant_deletion(self, ctx: SecurityContext, *, variant_id: int) -> dict[str, int]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            self.repo.ensure_require_variant(conn, variant_id)
            return self.repo.count_variant_history_blockers(conn, variant_id)

    def safe_delete_or_archive_variant(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        allow_archive_fallback: bool = True,
    ) -> dict[str, Any]:
        """Permanently delete zero-history variants; archive variants that have ledger/price history."""
        self.auth_service.require_permission(ctx, "products.archive")
        with self.db.transaction(immediate=True) as conn:
            v = self.repo.ensure_require_variant(conn, variant_id)
            blockers = self.repo.count_variant_history_blockers(conn, variant_id)
            if blockers:
                if not allow_archive_fallback:
                    summary = ", ".join(f"{k} ({cnt})" for k, cnt in sorted(blockers.items()))
                    raise ValidationError(
                        f"SKU {v['sku']} cannot be permanently deleted because history exists in: {summary}."
                    )
                conn.execute("UPDATE variants SET is_active = 0 WHERE id = ?;", (variant_id,))
                self.audit_repo.record_audit(
                    conn,
                    actor_id=ctx.user_id,
                    entity="variants",
                    entity_id=variant_id,
                    action="VARIANT_ARCHIVED",
                    before={"is_active": bool(v["is_active"])},
                    after={"is_active": False, "blockers": blockers},
                )
                return {"outcome": "ARCHIVED", "blockers": blockers, "product_deleted": False}

            prod_deleted = self.repo.hard_delete_zero_history_variant(
                conn, variant_id=variant_id, product_id=int(v["product_id"])
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="variants",
                entity_id=variant_id,
                action="VARIANT_DELETED_PERMANENTLY",
                before={"sku": str(v["sku"]), "product_id": int(v["product_id"]), "name_en": str(v["name_en"])},
                after={"product_deleted": prod_deleted},
            )
            return {"outcome": "DELETED", "blockers": {}, "product_deleted": prod_deleted}

    def archive_variant(self, ctx: SecurityContext, *, variant_id: int, active: bool = False) -> None:
        self.auth_service.require_permission(ctx, "products.archive")
        with self.db.transaction(immediate=True) as conn:
            v = self.repo.ensure_require_variant(conn, variant_id)
            conn.execute("UPDATE variants SET is_active = ? WHERE id = ?;", (1 if active else 0, variant_id))
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="variants",
                entity_id=variant_id,
                action="VARIANT_RESTORED" if active else "VARIANT_ARCHIVED",
                before={"is_active": bool(v["is_active"])},
                after={"is_active": active},
            )

    def archive_product(self, ctx: SecurityContext, *, product_id: int, active: bool = False) -> None:
        self.auth_service.require_permission(ctx, "products.archive")
        with self.db.transaction(immediate=True) as conn:
            p = self.repo.get_product(conn, product_id)
            if p is None:
                raise ProductNotFoundError("Product not found.")
            conn.execute("UPDATE products SET is_active = ? WHERE id = ?;", (1 if active else 0, product_id))
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="products",
                entity_id=product_id,
                action="PRODUCT_RESTORED" if active else "PRODUCT_ARCHIVED",
                before={"is_active": bool(p["is_active"])},
                after={"is_active": active},
            )

    # --- Queries & Effective Price Resolution ---
    def get_variant(self, ctx: SecurityContext | None, variant_id: int) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            row = self.repo.ensure_require_variant(conn, variant_id)
            return self._mask_cost_if_unauthorized(ctx, row)

    def find_by_scan(self, ctx: SecurityContext, scan: str) -> dict[str, Any]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            row = self.repo.find_variant_by_code_or_barcode(conn, scan)
            if row is None:
                raise ProductNotFoundError(f"No product found matching code or barcode '{scan.strip()}'.")
            return self._mask_cost_if_unauthorized(ctx, row)

    def resolve_barcode_or_sku(self, ctx: SecurityContext, scan: str) -> dict[str, Any] | None:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            row = self.repo.find_variant_by_code_or_barcode(conn, scan)
            if row is None:
                return None
            return self._mask_cost_if_unauthorized(ctx, row)

    def search_variants(
        self,
        ctx: SecurityContext,
        *,
        query: str = "",
        category_id: int | None = None,
        brand_id: int | None = None,
        item_type: str | None = None,
        include_inactive: bool = False,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            rows = self.repo.search_variants(
                conn,
                query=query,
                category_id=category_id,
                brand_id=brand_id,
                item_type=item_type,
                include_inactive=include_inactive,
                limit=limit,
            )
            return [self._mask_cost_if_unauthorized(ctx, r) for r in rows]

    def resolve_variant_price(
        self,
        ctx: SecurityContext,
        *,
        variant_id: int,
        tier: str | None = None,
        price_list_id: int | None = None,
        now_utc: datetime | None = None,
    ) -> PriceResolutionResult:
        self.auth_service.require_permission(ctx, "products.view")
        eff_tier = tier or str(self.settings_service.get("pos.default_price_tier") or "RETAIL")
        enable_promos = bool(self.settings_service.get("promo.enable_auto_rules"))

        with self.db.read_only() as conn:
            v = self.repo.ensure_require_variant(conn, variant_id)
            lineage = self.repo.get_category_lineage(conn, int(v["category_id"]))
            pl_rules = (
                self.repo.get_price_list_rules_for_variant(conn, variant_id=variant_id, price_list_id=price_list_id)
                if price_list_id is not None
                else []
            )
            promos = self.repo.list_promotions(conn, active_only=True) if enable_promos else []
            return compute_effective_price(
                variant_id=variant_id,
                product_id=int(v["product_id"]),
                category_ids_lineage=lineage,
                brand_id=v["brand_id"],
                tier=eff_tier,
                retail_price_paisa=int(v["retail_price_paisa"]),
                wholesale_price_paisa=int(v["wholesale_price_paisa"]),
                min_price_paisa=int(v["min_price_paisa"]),
                price_list_rules=pl_rules,
                promotions=promos,
                now_utc=now_utc or datetime.now(timezone.utc),
                enable_auto_promos=enable_promos,
            )

    # --- Price Lists, Promotions, Bulk Price Update ---
    def list_price_lists(self, ctx: SecurityContext) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.list_price_lists(conn)

    def create_price_list(self, ctx: SecurityContext, *, name: str, priority: int = 100) -> int:
        self.auth_service.require_permission(ctx, "products.edit_price")
        with self.db.transaction(immediate=True) as conn:
            return self.repo.create_price_list(conn, name=name, priority=priority)

    def set_price_list_item(
        self, ctx: SecurityContext, *, price_list_id: int, variant_id: int, mode: str, value: int
    ) -> None:
        self.auth_service.require_permission(ctx, "products.edit_price")
        with self.db.transaction(immediate=True) as conn:
            self.repo.upsert_price_list_item(
                conn, price_list_id=price_list_id, variant_id=variant_id, mode=mode, value=value
            )

    def list_price_list_items(self, ctx: SecurityContext, *, price_list_id: int) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.list_price_list_items(conn, price_list_id)

    def remove_price_list_item(self, ctx: SecurityContext, *, price_list_id: int, variant_id: int) -> bool:
        self.auth_service.require_permission(ctx, "products.edit_price")
        with self.db.transaction(immediate=True) as conn:
            removed = self.repo.delete_price_list_item(
                conn, price_list_id=price_list_id, variant_id=variant_id
            )
            if removed:
                self.audit_repo.record_audit(
                    conn,
                    actor_id=ctx.user_id,
                    entity="price_list_items",
                    entity_id=price_list_id,
                    action="PRICE_LIST_ITEM_REMOVED",
                    after={"price_list_id": price_list_id, "variant_id": variant_id},
                )
            return removed

    def list_promotions(self, ctx: SecurityContext, *, active_only: bool = False) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.list_promotions(conn, active_only=active_only)

    def create_promotion(
        self,
        ctx: SecurityContext,
        *,
        name: str,
        scope: str,
        target_id: int | None,
        discount_type: str,
        discount_value: int,
        start_at: str,
        end_at: str,
        priority: int = 100,
    ) -> int:
        self.auth_service.require_permission(ctx, "products.edit_price")
        with self.db.transaction(immediate=True) as conn:
            return self.repo.create_promotion(
                conn,
                name=name,
                scope=scope,
                target_id=target_id,
                discount_type=discount_type,
                discount_value=discount_value,
                start_at=start_at,
                end_at=end_at,
                priority=priority,
            )

    def set_promotion_active(self, ctx: SecurityContext, *, promotion_id: int, is_active: bool) -> None:
        self.auth_service.require_permission(ctx, "products.edit_price")
        with self.db.transaction(immediate=True) as conn:
            self.repo.set_promotion_active(conn, promotion_id=promotion_id, is_active=is_active)
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="promotions",
                entity_id=promotion_id,
                action="PROMOTION_ACTIVATED" if is_active else "PROMOTION_DEACTIVATED",
                after={"is_active": bool(is_active)},
            )

    def bulk_adjust_prices(
        self,
        ctx: SecurityContext,
        *,
        pct_change: Decimal | str,
        category_id: int | None = None,
        brand_id: int | None = None,
        field: str = "retail",
    ) -> int:
        """Apply uniform % adjustment across filtered variants and record append-only price_history."""
        self.auth_service.require_permission(ctx, "products.edit_price")
        if field not in ("retail", "wholesale"):
            raise ValidationError("Bulk adjustment applies to 'retail' or 'wholesale' price.")
        pct = Decimal(str(pct_change))
        multiplier = (Decimal("100") + pct) / Decimal("100")
        if multiplier <= Decimal("0"):
            raise ValidationError("Adjustment results in zero or negative prices.")

        with self.db.transaction(immediate=True) as conn:
            variants = self.repo.search_variants(conn, category_id=category_id, brand_id=brand_id, limit=5000)
            col = "retail_price_paisa" if field == "retail" else "wholesale_price_paisa"
            updated_count = 0
            for v in variants:
                old_p = int(v[col])
                if old_p <= 0:
                    continue
                # Round to nearest whole PKR (100 paisa) so shop counter prices stay crisp
                pkr_val = (Decimal(old_p) / Decimal("100")) * multiplier
                new_p = max(0, int(pkr_val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) * 100)
                if new_p != old_p:
                    if field == "retail" and bool(v["enforce_min_price"]) and new_p < int(v["min_price_paisa"]):
                        new_p = int(v["min_price_paisa"])
                    conn.execute(f"UPDATE variants SET {col} = ? WHERE id = ?;", (new_p, v["id"]))
                    self.repo.record_price_change(
                        conn, variant_id=int(v["id"]), field=field, old_paisa=old_p, new_paisa=new_p, changed_by=ctx.user_id
                    )
                    updated_count += 1
            return updated_count

    def get_price_history(self, ctx: SecurityContext, *, variant_id: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
        self.auth_service.require_permission(ctx, "products.view")
        with self.db.read_only() as conn:
            return self.repo.get_price_history(conn, variant_id=variant_id, limit=limit)
