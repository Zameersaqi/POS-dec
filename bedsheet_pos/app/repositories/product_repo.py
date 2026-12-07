"""Parameterized repository for T14-T28 catalogue, categories, attributes, global sequences, barcodes, and pricing."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.config.errors import (
    DuplicateCodeError,
    ProductNotFoundError,
    SequenceExhaustedError,
    SequenceRaceError,
    ValidationError,
)


def normalize_attribute_signature(attributes: dict[str, str] | None) -> str:
    """Produce canonical order-independent variant signature (e.g., 'COLOR=White|SIZE=King')."""
    if not attributes:
        return ""
    pairs: list[tuple[str, str]] = []
    for k, v in attributes.items():
        clean_k = str(k or "").strip().upper().replace(" ", "_")
        clean_v = str(v or "").strip()
        if clean_k and clean_v:
            pairs.append((clean_k, clean_v))
    pairs.sort(key=lambda item: item[0])
    return "|".join(f"{k}={v}" for k, v in pairs)


class ProductRepository:
    """Data access layer for textile taxonomy, products, variants, sequences, barcodes, and pricing rules."""

    # --- Units & Tax Profiles ---
    def list_units(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM units ORDER BY id ASC;").fetchall()
        return [dict(r) for r in rows]

    def get_unit_by_code(self, conn: sqlite3.Connection, code: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM units WHERE upper(code) = upper(?);", (code.strip(),)).fetchone()
        return dict(row) if row else None

    def get_unit_by_id(self, conn: sqlite3.Connection, unit_id: int) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM units WHERE id = ?;", (unit_id,)).fetchone()
        return dict(row) if row else None

    def list_tax_profiles(self, conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM tax_profiles" + (" WHERE is_active = 1" if active_only else "") + " ORDER BY id ASC;"
        return [dict(r) for r in conn.execute(sql).fetchall()]

    def get_tax_profile_by_name(self, conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM tax_profiles WHERE lower(name) = lower(?);",
            (name.strip(),),
        ).fetchone()
        return dict(row) if row else None

    # --- Categories (T14, up to 5 levels) ---
    def list_categories(self, conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict[str, Any]]:
        where = "WHERE is_active = 1" if active_only else ""
        rows = conn.execute(
            f"SELECT * FROM categories {where} ORDER BY level ASC, parent_id ASC, name ASC;"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_category(self, conn: sqlite3.Connection, category_id: int) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM categories WHERE id = ?;", (category_id,)).fetchone()
        return dict(row) if row else None

    def get_category_by_name(
        self, conn: sqlite3.Connection, name: str, *, parent_id: int | None = None
    ) -> dict[str, Any] | None:
        if parent_id is None:
            row = conn.execute(
                "SELECT * FROM categories WHERE parent_id IS NULL AND lower(name) = lower(?);",
                (name.strip(),),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM categories WHERE parent_id = ? AND lower(name) = lower(?);",
                (parent_id, name.strip()),
            ).fetchone()
        return dict(row) if row else None

    def get_category_lineage(self, conn: sqlite3.Connection, category_id: int) -> set[int]:
        """Return category_id plus all ancestor category IDs up to root."""
        lineage: set[int] = set()
        cur_id: int | None = category_id
        for _ in range(10):
            if cur_id is None:
                break
            lineage.add(cur_id)
            row = conn.execute("SELECT parent_id FROM categories WHERE id = ?;", (cur_id,)).fetchone()
            if row is None:
                break
            cur_id = int(row["parent_id"]) if row["parent_id"] is not None else None
        return lineage

    def get_descendant_category_ids(self, conn: sqlite3.Connection, root_category_id: int) -> set[int]:
        rows = conn.execute(
            """
            WITH RECURSIVE tree(id) AS (
                SELECT id FROM categories WHERE id = ?
                UNION ALL
                SELECT c.id FROM categories c JOIN tree t ON c.parent_id = t.id
            )
            SELECT id FROM tree;
            """,
            (root_category_id,),
        ).fetchall()
        return {int(r["id"]) for r in rows}

    def create_category(
        self,
        conn: sqlite3.Connection,
        *,
        name: str,
        urdu_name: str = "",
        parent_id: int | None = None,
    ) -> int:
        clean_name = name.strip()
        if not clean_name:
            raise ValidationError("Category name cannot be empty.")
        level = 1
        if parent_id is not None:
            parent = self.get_category(conn, parent_id)
            if parent is None:
                raise ValidationError("Selected parent category does not exist.")
            level = int(parent["level"]) + 1
            if level > 5:
                raise ValidationError("Maximum category hierarchy depth is 5 levels.")
        dup = self.get_category_by_name(conn, clean_name, parent_id=parent_id)
        if dup is not None:
            raise ValidationError(f"Category '{clean_name}' already exists under this parent.")
        cur = conn.execute(
            "INSERT INTO categories (parent_id, name, urdu_name, level, is_active) VALUES (?, ?, ?, ?, 1);",
            (parent_id, clean_name, urdu_name.strip(), level),
        )
        return int(cur.lastrowid)

    def update_category(
        self,
        conn: sqlite3.Connection,
        *,
        category_id: int,
        name: str | None = None,
        urdu_name: str | None = None,
        is_active: bool | None = None,
    ) -> None:
        cat = self.get_category(conn, category_id)
        if cat is None:
            raise ValidationError("Category not found.")
        new_name = cat["name"] if name is None else name.strip()
        if not new_name:
            raise ValidationError("Category name cannot be empty.")
        new_urdu = cat["urdu_name"] if urdu_name is None else urdu_name.strip()
        new_active = int(cat["is_active"]) if is_active is None else (1 if is_active else 0)
        conn.execute(
            "UPDATE categories SET name = ?, urdu_name = ?, is_active = ? WHERE id = ?;",
            (new_name, new_urdu, new_active, category_id),
        )

    # --- Brands (T15, empty on clean install) ---
    def list_brands(self, conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict[str, Any]]:
        where = "WHERE is_active = 1" if active_only else ""
        return [dict(r) for r in conn.execute(f"SELECT * FROM brands {where} ORDER BY name ASC;").fetchall()]

    def get_or_create_brand(self, conn: sqlite3.Connection, name: str) -> int:
        clean = name.strip()
        if not clean:
            raise ValidationError("Brand name cannot be empty.")
        row = conn.execute("SELECT id FROM brands WHERE lower(name) = lower(?);", (clean,)).fetchone()
        if row is not None:
            return int(row["id"])
        cur = conn.execute("INSERT INTO brands (name, is_active) VALUES (?, 1);", (clean,))
        return int(cur.lastrowid)

    # --- Attributes & Values (T16, T17) ---
    def list_attributes_with_values(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        attrs = [dict(r) for r in conn.execute("SELECT * FROM attributes ORDER BY id ASC;").fetchall()]
        for attr in attrs:
            vals = conn.execute(
                "SELECT * FROM attribute_values WHERE attribute_id = ? ORDER BY value ASC;",
                (attr["id"],),
            ).fetchall()
            attr["values"] = [dict(v) for v in vals]
        return attrs

    def get_or_create_attribute_value(
        self,
        conn: sqlite3.Connection,
        *,
        axis_code: str,
        value: str,
        urdu_value: str = "",
    ) -> int:
        clean_code = axis_code.strip().upper().replace(" ", "_")
        clean_val = value.strip()
        if not clean_code or not clean_val:
            raise ValidationError("Attribute axis and value are required.")
        attr_row = conn.execute("SELECT id FROM attributes WHERE code = ?;", (clean_code,)).fetchone()
        if attr_row is None:
            cur = conn.execute(
                "INSERT INTO attributes (code, name, data_type) VALUES (?, ?, 'TEXT');",
                (clean_code, clean_code.replace("_", " ").title()),
            )
            attr_id = int(cur.lastrowid)
        else:
            attr_id = int(attr_row["id"])

        val_row = conn.execute(
            "SELECT id FROM attribute_values WHERE attribute_id = ? AND lower(value) = lower(?);",
            (attr_id, clean_val),
        ).fetchone()
        if val_row is not None:
            return int(val_row["id"])
        cur = conn.execute(
            "INSERT INTO attribute_values (attribute_id, value, urdu_value) VALUES (?, ?, ?);",
            (attr_id, clean_val, urdu_value.strip()),
        )
        return int(cur.lastrowid)

    # --- Global Single Product Code Sequence (T05) ---
    def get_next_product_code_preview(self, conn: sqlite3.Connection, *, fallback_start: int = 1001) -> int:
        row = conn.execute("SELECT next_val FROM document_sequences WHERE doc_type = 'PRODUCT_CODE';").fetchone()
        return int(row["next_val"]) if row is not None else max(1, int(fallback_start))

    def allocate_next_product_code(self, conn: sqlite3.Connection, *, fallback_start: int = 1001) -> str:
        """Atomically allocate next global integer SKU from document_sequences inside write tx."""
        seq_row = conn.execute("SELECT next_val FROM document_sequences WHERE doc_type = 'PRODUCT_CODE';").fetchone()
        if seq_row is None:
            conn.execute(
                "INSERT INTO document_sequences (doc_type, prefix, next_val) VALUES ('PRODUCT_CODE', '', ?);",
                (max(1, int(fallback_start)),),
            )

        for _ in range(1000):
            row = conn.execute(
                """
                UPDATE document_sequences
                SET next_val = next_val + 1,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE doc_type = 'PRODUCT_CODE'
                RETURNING next_val - 1;
                """
            ).fetchone()
            if row is None:
                raise SequenceRaceError("Failed to allocate from global PRODUCT_CODE sequence.")
            allocated = int(row[0])
            if allocated >= 10**12:
                raise SequenceExhaustedError("Product code sequence exceeded upper bound.")
            candidate = str(allocated)
            dup_sku = conn.execute("SELECT 1 FROM variants WHERE sku = ?;", (candidate,)).fetchone()
            dup_bc = conn.execute("SELECT 1 FROM variant_barcodes WHERE barcode = ?;", (candidate,)).fetchone()
            if dup_sku is None and dup_bc is None:
                return candidate
        raise SequenceRaceError("Could not allocate a unique numeric product code after retries.")

    def bump_product_code_sequence_at_least(self, conn: sqlite3.Connection, min_next_val: int) -> None:
        conn.execute(
            """
            UPDATE document_sequences
            SET next_val = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE doc_type = 'PRODUCT_CODE' AND next_val < ?;
            """,
            (min_next_val, min_next_val),
        )

    # --- Products (T21) ---
    def create_product(
        self,
        conn: sqlite3.Connection,
        *,
        category_id: int,
        brand_id: int | None,
        name_en: str,
        name_urdu: str = "",
        short_name: str = "",
        item_type: str = "STANDARD",
        base_unit_id: int,
        tax_profile_id: int | None,
        track_stock: int = 1,
        enforce_min_price: int = 1,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO products (
                category_id, brand_id, name_en, name_urdu, short_name,
                item_type, base_unit_id, tax_profile_id, track_stock, enforce_min_price, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1);
            """,
            (
                category_id,
                brand_id,
                name_en.strip(),
                name_urdu.strip(),
                short_name.strip(),
                item_type,
                base_unit_id,
                tax_profile_id,
                int(track_stock),
                int(enforce_min_price),
            ),
        )
        return int(cur.lastrowid)

    def get_product(self, conn: sqlite3.Connection, product_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT p.*, c.name AS category_name, c.urdu_name AS category_urdu,
                   b.name AS brand_name, u.code AS unit_code, u.name AS unit_name,
                   u.is_continuous, u.decimal_places, u.step_milli,
                   tp.name AS tax_profile_name, tp.tax_rate_bps, tp.mode AS tax_mode
            FROM products p
            JOIN categories c ON c.id = p.category_id
            LEFT JOIN brands b ON b.id = p.brand_id
            JOIN units u ON u.id = p.base_unit_id
            LEFT JOIN tax_profiles tp ON tp.id = p.tax_profile_id
            WHERE p.id = ?;
            """,
            (product_id,),
        ).fetchone()
        return dict(row) if row else None

    def find_product_by_name_and_category(
        self, conn: sqlite3.Connection, *, name_en: str, category_id: int
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM products WHERE lower(name_en) = lower(?) AND category_id = ?;",
            (name_en.strip(), category_id),
        ).fetchone()
        return dict(row) if row else None

    def update_product(
        self,
        conn: sqlite3.Connection,
        *,
        product_id: int,
        fields: dict[str, Any],
    ) -> None:
        allowed = {
            "category_id",
            "brand_id",
            "name_en",
            "name_urdu",
            "short_name",
            "item_type",
            "base_unit_id",
            "tax_profile_id",
            "track_stock",
            "enforce_min_price",
            "is_active",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        set_sql = ", ".join(f"{k} = ?" for k in clean)
        params = list(clean.values()) + [product_id]
        conn.execute(
            f"""
            UPDATE products
            SET {set_sql}, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE id = ?;
            """,
            params,
        )

    # --- Variants (T22, T23, T24, T25) ---
    def create_variant(
        self,
        conn: sqlite3.Connection,
        *,
        product_id: int,
        sku: str,
        attribute_signature: str,
        retail_price_paisa: int,
        wholesale_price_paisa: int,
        min_price_paisa: int,
        wac_cost_paisa: int = 0,
        reorder_level_milli: int = 0,
    ) -> int:
        try:
            cur = conn.execute(
                """
                INSERT INTO variants (
                    product_id, sku, attribute_signature,
                    retail_price_paisa, wholesale_price_paisa, min_price_paisa,
                    wac_cost_paisa, reorder_level_milli, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1);
                """,
                (
                    product_id,
                    sku.strip(),
                    attribute_signature,
                    int(retail_price_paisa),
                    int(wholesale_price_paisa),
                    int(min_price_paisa),
                    int(wac_cost_paisa),
                    int(reorder_level_milli),
                ),
            )
            return int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            if "idx_variants_parent_signature_active" in msg or "variants.attribute_signature" in msg:
                raise DuplicateCodeError(
                    f"An active variant with identical attributes ({attribute_signature or 'Standard'}) already exists on this product."
                ) from exc
            if "variants.sku" in msg or "UNIQUE constraint failed: variants.sku" in msg:
                raise DuplicateCodeError(f"Product code '{sku}' is already assigned to another variant.") from exc
            raise

    def set_variant_attributes(
        self, conn: sqlite3.Connection, variant_id: int, attributes: dict[str, str]
    ) -> None:
        conn.execute("DELETE FROM variant_attributes WHERE variant_id = ?;", (variant_id,))
        for axis, val in attributes.items():
            clean_val = str(val or "").strip()
            if not clean_val:
                continue
            val_id = self.get_or_create_attribute_value(conn, axis_code=axis, value=clean_val)
            conn.execute(
                "INSERT OR IGNORE INTO variant_attributes (variant_id, attribute_value_id) VALUES (?, ?);",
                (variant_id, val_id),
            )

    def get_variant_attributes_map(self, conn: sqlite3.Connection, variant_id: int) -> dict[str, str]:
        rows = conn.execute(
            """
            SELECT a.code AS attr_code, av.value AS attr_value
            FROM variant_attributes va
            JOIN attribute_values av ON av.id = va.attribute_value_id
            JOIN attributes a ON a.id = av.attribute_id
            WHERE va.variant_id = ?
            ORDER BY a.id ASC;
            """,
            (variant_id,),
        ).fetchall()
        return {str(r["attr_code"]): str(r["attr_value"]) for r in rows}

    def list_variants_for_product(
        self, conn: sqlite3.Connection, product_id: int, *, active_only: bool = True
    ) -> list[dict[str, Any]]:
        where = "AND is_active = 1" if active_only else ""
        rows = conn.execute(
            f"SELECT * FROM variants WHERE product_id = ? {where} ORDER BY CAST(sku AS INTEGER) ASC, id ASC;",
            (product_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_variant_signature_and_attributes(
        self,
        conn: sqlite3.Connection,
        *,
        variant_id: int,
        product_id: int,
        attribute_signature: str,
        attributes: dict[str, str],
    ) -> None:
        dup = conn.execute(
            """
            SELECT id, sku FROM variants
            WHERE product_id = ? AND attribute_signature = ? AND is_active = 1 AND id != ?;
            """,
            (product_id, attribute_signature, variant_id),
        ).fetchone()
        if dup is not None:
            raise DuplicateCodeError(
                f"Another active variant (Code {dup['sku']}) already has identical attributes "
                f"({attribute_signature or 'Standard'})."
            )
        conn.execute(
            "UPDATE variants SET attribute_signature = ? WHERE id = ?;",
            (attribute_signature, variant_id),
        )
        self.set_variant_attributes(conn, variant_id, attributes)

    def add_barcode(
        self,
        conn: sqlite3.Connection,
        *,
        variant_id: int,
        barcode: str,
        is_primary: bool = False,
        source: str = "INTERNAL",
    ) -> int:
        clean_bc = barcode.strip()
        if not clean_bc:
            raise ValidationError("Barcode cannot be empty.")
        dup_bc = conn.execute(
            "SELECT variant_id FROM variant_barcodes WHERE barcode = ?;",
            (clean_bc,),
        ).fetchone()
        if dup_bc is not None:
            raise DuplicateCodeError(f"Barcode '{clean_bc}' is already assigned to another SKU.")
        dup_sku = conn.execute(
            "SELECT id FROM variants WHERE sku = ? AND id != ?;",
            (clean_bc, variant_id),
        ).fetchone()
        if dup_sku is not None:
            raise DuplicateCodeError(f"Barcode '{clean_bc}' conflicts with an existing Product Code.")
        if is_primary:
            conn.execute("UPDATE variant_barcodes SET is_primary = 0 WHERE variant_id = ?;", (variant_id,))
        cur = conn.execute(
            "INSERT INTO variant_barcodes (variant_id, barcode, is_primary, source) VALUES (?, ?, ?, ?);",
            (variant_id, clean_bc, 1 if is_primary else 0, source),
        )
        return int(cur.lastrowid)

    def list_barcodes_for_variant(self, conn: sqlite3.Connection, variant_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM variant_barcodes WHERE variant_id = ? ORDER BY is_primary DESC, id ASC;",
            (variant_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def set_primary_barcode(self, conn: sqlite3.Connection, *, variant_id: int, barcode_id: int) -> None:
        row = conn.execute(
            "SELECT id FROM variant_barcodes WHERE id = ? AND variant_id = ?;",
            (barcode_id, variant_id),
        ).fetchone()
        if row is None:
            raise ValidationError("Selected barcode does not belong to this variant.")
        conn.execute("UPDATE variant_barcodes SET is_primary = 0 WHERE variant_id = ?;", (variant_id,))
        conn.execute("UPDATE variant_barcodes SET is_primary = 1 WHERE id = ?;", (barcode_id,))

    def delete_barcode(self, conn: sqlite3.Connection, *, variant_id: int, barcode_id: int) -> str:
        row = conn.execute(
            "SELECT id, barcode, is_primary, source FROM variant_barcodes WHERE id = ? AND variant_id = ?;",
            (barcode_id, variant_id),
        ).fetchone()
        if row is None:
            raise ValidationError("Selected barcode does not belong to this variant.")
        total_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM variant_barcodes WHERE variant_id = ?;",
                (variant_id,),
            ).fetchone()[0]
        )
        if total_cnt <= 1:
            raise ValidationError("At least one registered barcode must remain on a variant.")
        removed_code = str(row["barcode"])
        was_primary = bool(row["is_primary"])
        conn.execute("DELETE FROM variant_barcodes WHERE id = ?;", (barcode_id,))
        if was_primary:
            nxt = conn.execute(
                "SELECT id FROM variant_barcodes WHERE variant_id = ? ORDER BY id ASC LIMIT 1;",
                (variant_id,),
            ).fetchone()
            if nxt is not None:
                conn.execute("UPDATE variant_barcodes SET is_primary = 1 WHERE id = ?;", (nxt["id"],))
        return removed_code

    def reorder_products(self, conn: sqlite3.Connection, ordered_product_ids: list[int]) -> None:
        """Persist relative display sort_order without disturbing unshown products' relative slots."""
        if not ordered_product_ids:
            return
        seen: set[int] = set()
        unique_subset: list[int] = []
        for pid in ordered_product_ids:
            ipid = int(pid)
            if ipid not in seen:
                seen.add(ipid)
                unique_subset.append(ipid)

        all_ids = [
            int(r["id"])
            for r in conn.execute("SELECT id FROM products ORDER BY sort_order ASC, name_en ASC, id ASC;").fetchall()
        ]
        subset_set = set(unique_subset)
        reordered: list[int] = []
        sub_iter = iter(unique_subset)
        for pid in all_ids:
            if pid in subset_set:
                reordered.append(next(sub_iter))
            else:
                reordered.append(pid)
        for pid in sub_iter:
            reordered.append(pid)

        for idx, pid in enumerate(reordered):
            conn.execute(
                "UPDATE products SET sort_order = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?;",
                ((idx + 1) * 10, pid),
            )

    def count_variant_history_blockers(self, conn: sqlite3.Connection, variant_id: int) -> dict[str, int]:
        """Count transactional/append-only references that prevent permanent deletion of a variant."""
        checks: list[tuple[str, str, tuple[Any, ...]]] = [
            ("sale_lines", "SELECT COUNT(*) FROM sale_lines WHERE variant_id = ?;", (variant_id,)),
            ("purchase_lines", "SELECT COUNT(*) FROM purchase_lines WHERE variant_id = ?;", (variant_id,)),
            ("goods_receipt_lines", "SELECT COUNT(*) FROM goods_receipt_lines WHERE variant_id = ?;", (variant_id,)),
            ("stock_movements", "SELECT COUNT(*) FROM stock_movements WHERE variant_id = ?;", (variant_id,)),
            ("stock_count_lines", "SELECT COUNT(*) FROM stock_count_lines WHERE variant_id = ?;", (variant_id,)),
            ("fabric_rolls", "SELECT COUNT(*) FROM fabric_rolls WHERE variant_id = ?;", (variant_id,)),
            ("quotation_lines", "SELECT COUNT(*) FROM quotation_lines WHERE variant_id = ?;", (variant_id,)),
            ("sales_order_lines", "SELECT COUNT(*) FROM sales_order_lines WHERE variant_id = ?;", (variant_id,)),
            ("stitching_order_lines", "SELECT COUNT(*) FROM stitching_order_lines WHERE variant_id = ?;", (variant_id,)),
            ("purchase_return_lines", "SELECT COUNT(*) FROM purchase_return_lines WHERE variant_id = ?;", (variant_id,)),
            (
                "bundle_components",
                "SELECT COUNT(*) FROM bundle_components WHERE bundle_variant_id = ? OR component_variant_id = ?;",
                (variant_id, variant_id),
            ),
            ("price_list_items", "SELECT COUNT(*) FROM price_list_items WHERE variant_id = ?;", (variant_id,)),
            ("price_history", "SELECT COUNT(*) FROM price_history WHERE variant_id = ?;", (variant_id,)),
            (
                "stock_balances",
                "SELECT COUNT(*) FROM stock_balances WHERE variant_id = ? AND (on_hand_milli != 0 OR reserved_milli != 0);",
                (variant_id,),
            ),
        ]
        blockers: dict[str, int] = {}
        for label, sql, params in checks:
            cnt = int(conn.execute(sql, params).fetchone()[0])
            if cnt > 0:
                blockers[label] = cnt
        return blockers

    def hard_delete_zero_history_variant(self, conn: sqlite3.Connection, *, variant_id: int, product_id: int) -> bool:
        """Delete a zero-history variant and clean up its orphaned parent product if empty."""
        conn.execute("DELETE FROM variant_barcodes WHERE variant_id = ?;", (variant_id,))
        conn.execute("DELETE FROM variant_attributes WHERE variant_id = ?;", (variant_id,))
        conn.execute("DELETE FROM stock_balances WHERE variant_id = ?;", (variant_id,))
        conn.execute("DELETE FROM variants WHERE id = ?;", (variant_id,))
        remaining_vars = int(
            conn.execute("SELECT COUNT(*) FROM variants WHERE product_id = ?;", (product_id,)).fetchone()[0]
        )
        if remaining_vars == 0:
            conv_cnt = int(
                conn.execute("SELECT COUNT(*) FROM unit_conversions WHERE product_id = ?;", (product_id,)).fetchone()[0]
            )
            if conv_cnt == 0:
                conn.execute("DELETE FROM products WHERE id = ?;", (product_id,))
                return True
        return False

    def get_variant(self, conn: sqlite3.Connection, variant_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT v.*,
                   p.category_id, p.brand_id, p.name_en, p.name_urdu, p.short_name,
                   p.item_type, p.base_unit_id, p.tax_profile_id, p.track_stock,
                   p.enforce_min_price, p.sort_order, p.is_active AS product_is_active,
                   c.name AS category_name, b.name AS brand_name,
                   u.code AS unit_code, u.name AS unit_name,
                   u.is_continuous, u.decimal_places, u.step_milli,
                   tp.name AS tax_profile_name, tp.tax_rate_bps, tp.mode AS tax_mode,
                   COALESCE((SELECT SUM(sb.on_hand_milli - sb.reserved_milli)
                             FROM stock_balances sb
                             JOIN stock_locations sl ON sl.id = sb.location_id
                             WHERE sb.variant_id = v.id AND sl.kind = 'SELLABLE'), 0) AS available_milli
            FROM variants v
            JOIN products p ON p.id = v.product_id
            JOIN categories c ON c.id = p.category_id
            LEFT JOIN brands b ON b.id = p.brand_id
            JOIN units u ON u.id = p.base_unit_id
            LEFT JOIN tax_profiles tp ON tp.id = p.tax_profile_id
            WHERE v.id = ?;
            """,
            (variant_id,),
        ).fetchone()
        return dict(row) if row else None

    def find_variant_by_code_or_barcode(self, conn: sqlite3.Connection, scan: str) -> dict[str, Any] | None:
        clean = scan.strip()
        if not clean:
            return None
        row = conn.execute(
            "SELECT variant_id FROM variant_barcodes WHERE barcode = ?;",
            (clean,),
        ).fetchone()
        if row is not None:
            return self.get_variant(conn, int(row["variant_id"]))

        row = conn.execute("SELECT id FROM variants WHERE sku = ?;", (clean,)).fetchone()
        if row is not None:
            return self.get_variant(conn, int(row["id"]))

        # Support zero-padded printed Code-128 scans (e.g., "00001001" -> "1001")
        if clean.isdigit() and clean.startswith("0"):
            unpadded = str(int(clean))
            row = conn.execute("SELECT id FROM variants WHERE sku = ?;", (unpadded,)).fetchone()
            if row is not None:
                return self.get_variant(conn, int(row["id"]))
        return None

    def search_variants(
        self,
        conn: sqlite3.Connection,
        *,
        query: str = "",
        category_id: int | None = None,
        brand_id: int | None = None,
        item_type: str | None = None,
        include_inactive: bool = False,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if not include_inactive:
            clauses.append("v.is_active = 1 AND p.is_active = 1")
        if category_id is not None:
            desc_ids = sorted(self.get_descendant_category_ids(conn, category_id))
            placeholders = ",".join("?" for _ in desc_ids)
            clauses.append(f"p.category_id IN ({placeholders})")
            params.extend(desc_ids)
        if brand_id is not None:
            clauses.append("p.brand_id = ?")
            params.append(brand_id)
        if item_type:
            clauses.append("p.item_type = ?")
            params.append(item_type)

        q = query.strip()
        if q:
            like = f"%{q}%"
            clauses.append(
                """
                (v.sku = ?
                 OR v.sku LIKE ?
                 OR v.attribute_signature LIKE ?
                 OR p.name_en LIKE ?
                 OR p.name_urdu LIKE ?
                 OR p.short_name LIKE ?
                 OR EXISTS (SELECT 1 FROM variant_barcodes vb WHERE vb.variant_id = v.id AND vb.barcode LIKE ?))
                """
            )
            params.extend([q, like, like, like, like, like, like])

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(limit, 5000)))
        rows = conn.execute(
            f"""
            SELECT v.*,
                   p.category_id, p.brand_id, p.name_en, p.name_urdu, p.short_name,
                   p.item_type, p.base_unit_id, p.tax_profile_id, p.track_stock,
                   p.enforce_min_price, p.sort_order, p.is_active AS product_is_active,
                   c.name AS category_name, b.name AS brand_name,
                   u.code AS unit_code, u.name AS unit_name,
                   u.is_continuous, u.decimal_places, u.step_milli,
                   tp.name AS tax_profile_name, tp.tax_rate_bps, tp.mode AS tax_mode,
                   COALESCE((SELECT SUM(sb.on_hand_milli - sb.reserved_milli)
                             FROM stock_balances sb
                             JOIN stock_locations sl ON sl.id = sb.location_id
                             WHERE sb.variant_id = v.id AND sl.kind = 'SELLABLE'), 0) AS available_milli
            FROM variants v
            JOIN products p ON p.id = v.product_id
            JOIN categories c ON c.id = p.category_id
            LEFT JOIN brands b ON b.id = p.brand_id
            JOIN units u ON u.id = p.base_unit_id
            LEFT JOIN tax_profiles tp ON tp.id = p.tax_profile_id
            {where_sql}
            ORDER BY CASE WHEN v.sku = ? THEN 0 ELSE 1 END, p.sort_order ASC, p.name_en ASC, CAST(v.sku AS INTEGER) ASC, v.id ASC
            LIMIT ?;
            """,
            params[:-1] + [q, params[-1]],
        ).fetchall()
        return [dict(r) for r in rows]

    def record_price_change(
        self,
        conn: sqlite3.Connection,
        *,
        variant_id: int,
        field: str,
        old_paisa: int,
        new_paisa: int,
        changed_by: int | None,
    ) -> None:
        if old_paisa == new_paisa:
            return
        conn.execute(
            """
            INSERT INTO price_history (variant_id, field, old_paisa, new_paisa, changed_by)
            VALUES (?, ?, ?, ?, ?);
            """,
            (variant_id, field, old_paisa, new_paisa, changed_by),
        )

    def get_price_history(
        self, conn: sqlite3.Connection, *, variant_id: int | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        if variant_id is not None:
            rows = conn.execute(
                """
                SELECT ph.*, v.sku, p.name_en, u.username AS changed_by_username
                FROM price_history ph
                JOIN variants v ON v.id = ph.variant_id
                JOIN products p ON p.id = v.product_id
                LEFT JOIN users u ON u.id = ph.changed_by
                WHERE ph.variant_id = ?
                ORDER BY ph.id DESC
                LIMIT ?;
                """,
                (variant_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT ph.*, v.sku, p.name_en, u.username AS changed_by_username
                FROM price_history ph
                JOIN variants v ON v.id = ph.variant_id
                JOIN products p ON p.id = v.product_id
                LEFT JOIN users u ON u.id = ph.changed_by
                ORDER BY ph.id DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Price Lists & Promotions (T26, T27, T28) ---
    def list_price_lists(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return [dict(r) for r in conn.execute("SELECT * FROM price_lists ORDER BY priority ASC, id ASC;").fetchall()]

    def create_price_list(self, conn: sqlite3.Connection, *, name: str, priority: int = 100) -> int:
        clean = name.strip()
        if not clean:
            raise ValidationError("Price list name is required.")
        cur = conn.execute(
            "INSERT INTO price_lists (name, priority, is_active) VALUES (?, ?, 1);",
            (clean, max(1, int(priority))),
        )
        return int(cur.lastrowid)

    def upsert_price_list_item(
        self, conn: sqlite3.Connection, *, price_list_id: int, variant_id: int, mode: str, value: int
    ) -> None:
        conn.execute(
            """
            INSERT INTO price_list_items (price_list_id, variant_id, mode, value)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(price_list_id, variant_id) DO UPDATE SET
                mode = excluded.mode,
                value = excluded.value;
            """,
            (price_list_id, variant_id, mode.upper(), int(value)),
        )

    def delete_price_list_item(self, conn: sqlite3.Connection, *, price_list_id: int, variant_id: int) -> bool:
        cur = conn.execute(
            "DELETE FROM price_list_items WHERE price_list_id = ? AND variant_id = ?;",
            (price_list_id, variant_id),
        )
        return cur.rowcount > 0

    def list_price_list_items(self, conn: sqlite3.Connection, price_list_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT pli.price_list_id, pli.variant_id, pli.mode, pli.value,
                   v.sku, v.attribute_signature, v.retail_price_paisa, v.wholesale_price_paisa,
                   p.name_en
            FROM price_list_items pli
            JOIN variants v ON v.id = pli.variant_id
            JOIN products p ON p.id = v.product_id
            WHERE pli.price_list_id = ?
            ORDER BY p.name_en ASC, CAST(v.sku AS INTEGER) ASC;
            """,
            (price_list_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_price_list_rules_for_variant(
        self, conn: sqlite3.Connection, *, variant_id: int, price_list_id: int | None = None
    ) -> list[dict[str, Any]]:
        if price_list_id is not None:
            rows = conn.execute(
                """
                SELECT pli.price_list_id, pl.name AS price_list_name, pl.priority, pli.mode, pli.value
                FROM price_list_items pli
                JOIN price_lists pl ON pl.id = pli.price_list_id
                WHERE pli.variant_id = ? AND pl.id = ? AND pl.is_active = 1
                ORDER BY pl.priority ASC, pl.id ASC;
                """,
                (variant_id, price_list_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT pli.price_list_id, pl.name AS price_list_name, pl.priority, pli.mode, pli.value
                FROM price_list_items pli
                JOIN price_lists pl ON pl.id = pli.price_list_id
                WHERE pli.variant_id = ? AND pl.is_active = 1
                ORDER BY pl.priority ASC, pl.id ASC;
                """,
                (variant_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_promotions(self, conn: sqlite3.Connection, *, active_only: bool = False) -> list[dict[str, Any]]:
        where = "WHERE is_active = 1" if active_only else ""
        return [
            dict(r)
            for r in conn.execute(f"SELECT * FROM promotions {where} ORDER BY priority ASC, id ASC;").fetchall()
        ]

    def create_promotion(
        self,
        conn: sqlite3.Connection,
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
        if end_at <= start_at:
            raise ValidationError("Promotion end timestamp must be strictly after start timestamp.")
        cur = conn.execute(
            """
            INSERT INTO promotions (name, scope, target_id, discount_type, discount_value, start_at, end_at, priority, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1);
            """,
            (name.strip(), scope.upper(), target_id, discount_type.upper(), int(discount_value), start_at, end_at, max(1, int(priority))),
        )
        return int(cur.lastrowid)

    def set_promotion_active(self, conn: sqlite3.Connection, *, promotion_id: int, is_active: bool) -> None:
        cur = conn.execute(
            "UPDATE promotions SET is_active = ? WHERE id = ?;",
            (1 if is_active else 0, promotion_id),
        )
        if cur.rowcount == 0:
            raise ValidationError(f"Promotion #{promotion_id} not found.")

    def ensure_require_variant(self, conn: sqlite3.Connection, variant_id: int) -> dict[str, Any]:
        row = self.get_variant(conn, variant_id)
        if row is None:
            raise ProductNotFoundError(f"Variant #{variant_id} was not found.")
        return row
