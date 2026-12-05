"""Two-phase dry-run + atomic XLSX/CSV catalogue importer and UTF-8-SIG/XLSX exporter."""
from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from app.config.errors import ImportRowError, ValidationError
from app.database.connection import DatabaseManager
from app.domain.money import paisa_to_decimal_pkr, pkr_to_paisa
from app.repositories.audit_repo import AuditRepository
from app.repositories.product_repo import ProductRepository, normalize_attribute_signature
from app.services.auth_service import AuthService, SecurityContext
from app.services.product_service import ProductService
from app.services.settings_service import SettingsService

try:
    import openpyxl

    HAS_OPENPYXL = True
except ImportError:
    openpyxl = None
    HAS_OPENPYXL = False

TEMPLATE_HEADERS: list[str] = [
    "Product Name",
    "Urdu Name",
    "Short Name",
    "Category",
    "Subcategory",
    "Brand",
    "Item Type",
    "Unit",
    "Tax Profile",
    "SKU",
    "Manufacturer Barcode",
    "Size",
    "Color",
    "Design",
    "Fabric",
    "Thread Count",
    "Piece Count",
    "Finish",
    "Grade",
    "Packaging",
    "Retail Price",
    "Wholesale Price",
    "Min Price",
    "Reorder Level",
    "Opening Qty",
    "Opening Cost",
]

ATTRIBUTE_HEADER_MAP: dict[str, str] = {
    "size": "SIZE",
    "color": "COLOR",
    "colour": "COLOR",
    "design": "DESIGN",
    "fabric": "FABRIC",
    "thread_count": "THREAD_COUNT",
    "thread count": "THREAD_COUNT",
    "piece_count": "PIECE_COUNT",
    "piece count": "PIECE_COUNT",
    "finish": "FINISH",
    "grade": "GRADE",
    "packaging": "PACKAGING",
}


@dataclass(frozen=True)
class ImportRowPreview:
    row_number: int
    status: str  # CREATE | UPDATE | SKIP | ERROR
    sku: str
    product_name: str
    category: str
    message: str


@dataclass
class ImportDryRunReport:
    file_path: str
    total_rows: int
    valid_create_count: int = 0
    valid_update_count: int = 0
    skip_count: int = 0
    error_count: int = 0
    rows: list[ImportRowPreview] = field(default_factory=list)
    parsed_rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return self.error_count > 0


@dataclass(frozen=True)
class ImportCommitResult:
    created_products: int
    created_variants: int
    updated_variants: int
    skipped_rows: int
    allocated_skus: list[str]


def _normalize_header(h: Any) -> str:
    return str(h or "").strip().lower().replace("-", "_").replace("  ", " ")


def _canonical_row(raw: dict[Any, Any]) -> dict[str, str]:
    aliases = {
        "product name": "product_name",
        "name": "product_name",
        "name_en": "product_name",
        "urdu name": "urdu_name",
        "name_urdu": "urdu_name",
        "short name": "short_name",
        "category": "category",
        "family": "category",
        "subcategory": "subcategory",
        "sub_category": "subcategory",
        "brand": "brand",
        "item type": "item_type",
        "item_type": "item_type",
        "unit": "unit",
        "uom": "unit",
        "tax profile": "tax_profile",
        "tax_profile": "tax_profile",
        "sku": "sku",
        "product code": "sku",
        "code": "sku",
        "manufacturer barcode": "barcode",
        "barcode": "barcode",
        "retail price": "retail_price",
        "retail_price": "retail_price",
        "wholesale price": "wholesale_price",
        "wholesale_price": "wholesale_price",
        "min price": "min_price",
        "min_price": "min_price",
        "reorder level": "reorder_level",
        "reorder_level": "reorder_level",
        "opening qty": "opening_qty",
        "opening_qty": "opening_qty",
        "opening cost": "opening_cost",
        "opening_cost": "opening_cost",
    }
    out: dict[str, str] = {}
    for k, v in raw.items():
        nk = _normalize_header(k)
        if not nk:
            continue
        val_s = "" if v is None else str(v).strip()
        if nk in aliases:
            out[aliases[nk]] = val_s
        elif nk.replace(" ", "_") in aliases:
            out[aliases[nk.replace(" ", "_")]] = val_s
        elif nk in ATTRIBUTE_HEADER_MAP:
            out[f"attr:{ATTRIBUTE_HEADER_MAP[nk]}"] = val_s
        else:
            out[nk] = val_s
    return out


class ImportExportService:
    """Handles two-phase catalogue dry-run/commit imports and UTF-8-SIG CSV / XLSX exports."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        product_service: ProductService,
        *,
        product_repo: ProductRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.product_service = product_service
        self.repo = product_repo or product_service.repo
        self.audit_repo = audit_repo or AuditRepository()

    def generate_blank_template(self, output_path: Path) -> Path:
        """Write an empty shop template header file (XLSX or CSV; zero fake products)."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        suffix = output_path.suffix.lower()
        if suffix == ".xlsx":
            if not HAS_OPENPYXL or openpyxl is None:
                raise ValidationError("openpyxl is required to generate XLSX templates.")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Catalogue Template"
            ws.append(TEMPLATE_HEADERS)
            wb.save(str(output_path))
        else:
            enc = "utf-8-sig" if str(self.settings_service.get("exp.csv_encoding")) == "UTF-8-SIG" else "utf-8"
            with output_path.open("w", newline="", encoding=enc) as fh:
                writer = csv.writer(fh)
                writer.writerow(TEMPLATE_HEADERS)
        return output_path

    def _read_file_rows(self, file_path: Path) -> list[tuple[int, dict[str, str]]]:
        if not file_path.is_file():
            raise ValidationError(f"Import file not found: {file_path}")
        suffix = file_path.suffix.lower()
        rows: list[tuple[int, dict[str, str]]] = []
        if suffix == ".xlsx":
            if not HAS_OPENPYXL or openpyxl is None:
                raise ValidationError("openpyxl is required to read .xlsx import files.")
            wb = openpyxl.load_workbook(str(file_path), read_only=True, data_only=True)
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            header_row = next(it, None)
            if not header_row:
                return []
            headers = [str(h or "").strip() for h in header_row]
            for excel_idx, values in enumerate(it, start=2):
                if not values or all(v is None or str(v).strip() == "" for v in values):
                    continue
                raw = {headers[i]: values[i] if i < len(values) else "" for i in range(len(headers))}
                rows.append((excel_idx, _canonical_row(raw)))
            wb.close()
        elif suffix == ".csv":
            with file_path.open("r", newline="", encoding="utf-8-sig") as fh:
                reader = csv.DictReader(fh)
                for csv_idx, raw in enumerate(reader, start=2):
                    if not raw or all(not str(v or "").strip() for v in raw.values()):
                        continue
                    rows.append((csv_idx, _canonical_row(raw)))
        else:
            raise ValidationError(f"Unsupported import format '{suffix}'. Use .xlsx or .csv.")
        return rows

    def dry_run_import(self, ctx: SecurityContext, file_path: Path | str) -> ImportDryRunReport:
        """Phase 1: Validate every row completely with zero database mutations."""
        self.auth_service.require_permission(ctx, "products.import")
        path = Path(file_path)
        raw_rows = self._read_file_rows(path)

        dup_policy = str(self.settings_service.get("imp.duplicate_sku_policy") or "SKIP_AND_REPORT")
        create_missing = bool(self.settings_service.get("imp.create_missing_parents"))
        enforce_min_setting = bool(self.settings_service.get("prod.enforce_min_price"))

        report = ImportDryRunReport(file_path=str(path), total_rows=len(raw_rows))
        seen_file_skus: set[str] = set()
        seen_file_barcodes: set[str] = set()
        seen_file_signatures: set[tuple[str, str, str]] = set()

        with self.db.read_only() as conn:
            for row_num, data in raw_rows:
                pname = data.get("product_name", "").strip()
                cat_name = data.get("category", "").strip()
                sub_name = data.get("subcategory", "").strip()
                sku = data.get("sku", "").strip()
                barcode = data.get("barcode", "").strip()
                item_type = (data.get("item_type") or "STANDARD").strip().upper()
                unit_code = (data.get("unit") or "PCS").strip().upper()

                if not pname:
                    report.error_count += 1
                    report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, "Missing required Product Name."))
                    continue
                if not cat_name:
                    report.error_count += 1
                    report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, "Missing required Category."))
                    continue
                if item_type not in ("STANDARD", "ROLL_FABRIC", "VIRTUAL_BUNDLE", "PREASSEMBLED_BUNDLE", "SERVICE"):
                    report.error_count += 1
                    report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"Invalid Item Type '{item_type}'."))
                    continue
                if self.repo.get_unit_by_code(conn, unit_code) is None:
                    report.error_count += 1
                    report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"Unknown Unit code '{unit_code}'."))
                    continue

                # Check category policy
                parent_cat = self.repo.get_category_by_name(conn, cat_name, parent_id=None)
                if parent_cat is None and not create_missing:
                    report.error_count += 1
                    report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"Category '{cat_name}' does not exist and auto-create is disabled."))
                    continue
                if sub_name and parent_cat is not None:
                    sub_cat = self.repo.get_category_by_name(conn, sub_name, parent_id=int(parent_cat["id"]))
                    if sub_cat is None and not create_missing:
                        report.error_count += 1
                        report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, sub_name, f"Subcategory '{sub_name}' does not exist and auto-create is disabled."))
                        continue

                # Parse money fields
                try:
                    ret_p = pkr_to_paisa(data.get("retail_price") or "0")
                    wh_p = pkr_to_paisa(data.get("wholesale_price") or "0")
                    min_p = pkr_to_paisa(data.get("min_price") or "0")
                    open_cost_p = pkr_to_paisa(data.get("opening_cost") or "0")
                    if ret_p < 0 or wh_p < 0 or min_p < 0 or open_cost_p < 0:
                        raise ValidationError("Prices/cost cannot be negative.")
                    if enforce_min_setting and ret_p > 0 and min_p > ret_p:
                        raise ValidationError("Min Price exceeds Retail Price.")
                except ValidationError as exc:
                    report.error_count += 1
                    report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, exc.user_message))
                    continue

                # Parse reorder/opening qty in milli units
                try:
                    reo_dec = Decimal((data.get("reorder_level") or "0").replace(",", "").strip())
                    open_dec = Decimal((data.get("opening_qty") or "0").replace(",", "").strip())
                    if reo_dec < 0 or open_dec < 0:
                        raise ValidationError("Quantities cannot be negative.")
                    reo_milli = int((reo_dec * Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                    open_milli = int((open_dec * Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                except (InvalidOperation, ValidationError):
                    report.error_count += 1
                    report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, "Invalid numeric quantity format."))
                    continue

                attrs = {k.split(":", 1)[1]: v for k, v in data.items() if k.startswith("attr:") and v.strip()}
                sig = normalize_attribute_signature(attrs)

                # In-file duplicates check
                if sku:
                    if sku in seen_file_skus:
                        report.error_count += 1
                        report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"Duplicate SKU '{sku}' inside import file."))
                        continue
                    seen_file_skus.add(sku)
                if barcode:
                    if barcode in seen_file_barcodes:
                        report.error_count += 1
                        report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"Duplicate Barcode '{barcode}' inside import file."))
                        continue
                    existing_bc = conn.execute("SELECT variant_id FROM variant_barcodes WHERE barcode = ?;", (barcode,)).fetchone()
                    if existing_bc is not None and not sku:
                        report.error_count += 1
                        report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"Barcode '{barcode}' already belongs to another item."))
                        continue
                    seen_file_barcodes.add(barcode)

                # Duplicate SKU in DB check
                existing_sku_row = conn.execute("SELECT id FROM variants WHERE sku = ?;", (sku,)).fetchone() if sku else None
                if existing_sku_row is not None:
                    if dup_policy == "UPDATE_FAIL":
                        report.error_count += 1
                        report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"SKU '{sku}' already exists (policy: UPDATE_FAIL)."))
                        continue
                    if dup_policy == "SKIP_AND_REPORT":
                        report.skip_count += 1
                        report.rows.append(ImportRowPreview(row_num, "SKIP", sku, pname, cat_name, f"Existing SKU '{sku}' skipped."))
                        continue
                    action = "UPDATE"
                    report.valid_update_count += 1
                    msg = f"Will update existing SKU '{sku}'."
                else:
                    sig_key = (cat_name.lower(), pname.lower(), sig)
                    if sig_key in seen_file_signatures:
                        report.error_count += 1
                        report.rows.append(ImportRowPreview(row_num, "ERROR", sku, pname, cat_name, f"Duplicate attribute combination ({sig}) for '{pname}' in import file."))
                        continue
                    seen_file_signatures.add(sig_key)
                    action = "CREATE"
                    report.valid_create_count += 1
                    msg = "Auto-assign next global code" if not sku else f"Create with SKU '{sku}'"

                report.rows.append(ImportRowPreview(row_num, action, sku or "(AUTO)", pname, sub_name or cat_name, msg))
                parsed_entry = dict(data)
                parsed_entry["_row_number"] = row_num
                parsed_entry["_action"] = action
                parsed_entry["_attrs"] = attrs
                parsed_entry["_sig"] = sig
                parsed_entry["_retail_paisa"] = ret_p
                parsed_entry["_wholesale_paisa"] = wh_p
                parsed_entry["_min_paisa"] = min_p
                parsed_entry["_reorder_milli"] = reo_milli
                parsed_entry["_opening_milli"] = open_milli
                parsed_entry["_opening_cost_paisa"] = open_cost_p
                report.parsed_rows.append(parsed_entry)

        return report

    def commit_import(
        self,
        ctx: SecurityContext,
        file_path: Path | str,
        *,
        _inject_error_at_row: int | None = None,
    ) -> ImportCommitResult:
        """Phase 2: Atomically commit validated rows; rolls back ALL rows on any failure (IT-09)."""
        self.auth_service.require_permission(ctx, "products.import")
        dry = self.dry_run_import(ctx, file_path)
        if dry.has_errors:
            first_err = next((r for r in dry.rows if r.status == "ERROR"), None)
            msg = first_err.message if first_err else "Import contains validation errors."
            raise ImportRowError(f"Import aborted before commit: Row {first_err.row_number if first_err else '?'}: {msg}")

        seq_start = int(self.settings_service.get("prod.code_sequence_start") or 1001)
        sync_bc = bool(self.settings_service.get("prod.sync_barcode_to_code"))
        default_tax_id = int(self.settings_service.get("tax.default_profile_id") or 1)
        enforce_min = bool(self.settings_service.get("prod.enforce_min_price"))

        created_products = 0
        created_variants = 0
        updated_variants = 0
        allocated_skus: list[str] = []

        try:
            with self.db.transaction(immediate=True) as conn:
                sellable_loc = conn.execute(
                    "SELECT id FROM stock_locations WHERE code = 'SELLABLE';"
                ).fetchone()
                sellable_loc_id = int(sellable_loc[0]) if sellable_loc else 1

                for idx, entry in enumerate(dry.parsed_rows, start=1):
                    if _inject_error_at_row is not None and idx == _inject_error_at_row:
                        raise ImportRowError(f"Injected failure at imported item #{idx} to verify atomic rollback.")

                    action = entry["_action"]
                    sku = entry.get("sku", "").strip()

                    if action == "UPDATE":
                        vrow = conn.execute("SELECT id, retail_price_paisa, wholesale_price_paisa, min_price_paisa FROM variants WHERE sku = ?;", (sku,)).fetchone()
                        assert vrow is not None
                        vid = int(vrow["id"])
                        new_ret = entry["_retail_paisa"]
                        new_wh = entry["_wholesale_paisa"]
                        new_min = entry["_min_paisa"]
                        conn.execute(
                            """
                            UPDATE variants
                            SET retail_price_paisa = ?, wholesale_price_paisa = ?,
                                min_price_paisa = ?, reorder_level_milli = ?
                            WHERE id = ?;
                            """,
                            (new_ret, new_wh, new_min, entry["_reorder_milli"], vid),
                        )
                        self.repo.record_price_change(conn, variant_id=vid, field="retail", old_paisa=int(vrow["retail_price_paisa"]), new_paisa=new_ret, changed_by=ctx.user_id)
                        self.repo.record_price_change(conn, variant_id=vid, field="wholesale", old_paisa=int(vrow["wholesale_price_paisa"]), new_paisa=new_wh, changed_by=ctx.user_id)
                        self.repo.record_price_change(conn, variant_id=vid, field="min", old_paisa=int(vrow["min_price_paisa"]), new_paisa=new_min, changed_by=ctx.user_id)
                        updated_variants += 1
                        continue

                    # Resolve or create category -> optional subcategory
                    cat_name = entry["category"].strip()
                    sub_name = entry.get("subcategory", "").strip()
                    parent_cat = self.repo.get_category_by_name(conn, cat_name, parent_id=None)
                    if parent_cat is None:
                        parent_id = self.repo.create_category(conn, name=cat_name, parent_id=None)
                    else:
                        parent_id = int(parent_cat["id"])

                    target_cat_id = parent_id
                    if sub_name:
                        sub_cat = self.repo.get_category_by_name(conn, sub_name, parent_id=parent_id)
                        if sub_cat is None:
                            target_cat_id = self.repo.create_category(conn, name=sub_name, parent_id=parent_id)
                        else:
                            target_cat_id = int(sub_cat["id"])

                    unit = self.repo.get_unit_by_code(conn, entry.get("unit") or "PCS")
                    assert unit is not None
                    brand_name = entry.get("brand", "").strip()
                    brand_id = self.repo.get_or_create_brand(conn, brand_name) if brand_name else None
                    tp_name = entry.get("tax_profile", "").strip()
                    tp_row = self.repo.get_tax_profile_by_name(conn, tp_name) if tp_name else None
                    tax_profile_id = int(tp_row["id"]) if tp_row else default_tax_id

                    prod = self.repo.find_product_by_name_and_category(
                        conn, name_en=entry["product_name"], category_id=target_cat_id
                    )
                    if prod is None:
                        item_type = (entry.get("item_type") or "STANDARD").strip().upper()
                        track_stock = 0 if item_type == "SERVICE" else 1
                        prod_id = self.repo.create_product(
                            conn,
                            category_id=target_cat_id,
                            brand_id=brand_id,
                            name_en=entry["product_name"],
                            name_urdu=entry.get("urdu_name", ""),
                            short_name=entry.get("short_name", ""),
                            item_type=item_type,
                            base_unit_id=int(unit["id"]),
                            tax_profile_id=tax_profile_id,
                            track_stock=track_stock,
                            enforce_min_price=1 if enforce_min else 0,
                        )
                        created_products += 1
                    else:
                        prod_id = int(prod["id"])

                    vid, issued_sku = self.product_service._create_variant_in_tx(
                        conn,
                        actor_id=ctx.user_id,
                        product_id=prod_id,
                        attributes=entry["_attrs"],
                        retail_price_paisa=entry["_retail_paisa"],
                        wholesale_price_paisa=entry["_wholesale_paisa"],
                        min_price_paisa=entry["_min_paisa"],
                        reorder_level_milli=entry["_reorder_milli"],
                        manufacturer_barcode=entry.get("barcode", ""),
                        seq_start=seq_start,
                        sync_barcode=sync_bc,
                        enforce_min_price=enforce_min,
                        explicit_sku=sku or None,
                    )
                    allocated_skus.append(issued_sku)
                    created_variants += 1

                    # Optional opening stock balance
                    if entry["_opening_milli"] > 0 and prod is None or entry["_opening_milli"] > 0:
                        self._seed_opening_stock_in_tx(
                            conn,
                            variant_id=vid,
                            location_id=sellable_loc_id,
                            qty_milli=entry["_opening_milli"],
                            unit_cost_paisa=entry["_opening_cost_paisa"],
                            actor_id=ctx.user_id,
                        )

                self.audit_repo.record_audit(
                    conn,
                    actor_id=ctx.user_id,
                    entity="products",
                    entity_id="IMPORT",
                    action="CATALOGUE_IMPORTED",
                    after={
                        "file": Path(file_path).name,
                        "created_products": created_products,
                        "created_variants": created_variants,
                        "updated_variants": updated_variants,
                        "skipped_rows": dry.skip_count,
                    },
                )
        except ImportRowError:
            raise
        except Exception as exc:
            raise ImportRowError(f"Import failed and rolled back cleanly: {exc}") from exc

        return ImportCommitResult(
            created_products=created_products,
            created_variants=created_variants,
            updated_variants=updated_variants,
            skipped_rows=dry.skip_count,
            allocated_skus=allocated_skus,
        )

    @staticmethod
    def _seed_opening_stock_in_tx(
        conn: sqlite3.Connection,
        *,
        variant_id: int,
        location_id: int,
        qty_milli: int,
        unit_cost_paisa: int,
        actor_id: int,
    ) -> None:
        conn.execute(
            """
            INSERT INTO stock_movements (
                variant_id, location_id, base_qty_in_milli, base_qty_out_milli,
                source_type, source_id, unit_cost_snapshot_paisa, created_by
            ) VALUES (?, ?, ?, 0, 'OPENING_IMPORT', NULL, ?, ?);
            """,
            (variant_id, location_id, qty_milli, unit_cost_paisa, actor_id),
        )
        conn.execute(
            """
            INSERT INTO stock_balances (variant_id, location_id, on_hand_milli, reserved_milli)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(variant_id, location_id) DO UPDATE SET
                on_hand_milli = stock_balances.on_hand_milli + excluded.on_hand_milli;
            """,
            (variant_id, location_id, qty_milli),
        )
        if unit_cost_paisa > 0:
            conn.execute("UPDATE variants SET wac_cost_paisa = ? WHERE id = ?;", (unit_cost_paisa, variant_id))

    def export_catalogue(self, ctx: SecurityContext, output_path: Path | str) -> Path:
        """Export current active catalogue to XLSX or UTF-8-SIG CSV."""
        self.auth_service.require_permission(ctx, "products.view")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        variants = self.product_service.search_variants(ctx, include_inactive=False, limit=5000)

        headers = [
            "SKU",
            "Product Name",
            "Urdu Name",
            "Category",
            "Brand",
            "Item Type",
            "Unit",
            "Attributes",
            "Tax Profile",
            "Retail Price",
            "Wholesale Price",
            "Min Price",
            "Available Qty",
        ]
        rows_data: list[list[Any]] = []
        for v in variants:
            rows_data.append(
                [
                    v["sku"],
                    v["name_en"],
                    v["name_urdu"],
                    v["category_name"],
                    v.get("brand_name") or "",
                    v["item_type"],
                    v["unit_code"],
                    v["attribute_signature"],
                    v.get("tax_profile_name") or "",
                    str(paisa_to_decimal_pkr(int(v["retail_price_paisa"]))),
                    str(paisa_to_decimal_pkr(int(v["wholesale_price_paisa"]))),
                    str(paisa_to_decimal_pkr(int(v["min_price_paisa"]))),
                    str(Decimal(int(v["available_milli"])) / Decimal("1000")),
                ]
            )

        if out.suffix.lower() == ".xlsx":
            if not HAS_OPENPYXL or openpyxl is None:
                raise ValidationError("openpyxl is required to export .xlsx files.")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Catalogue"
            ws.append(headers)
            for row in rows_data:
                ws.append(row)
            wb.save(str(out))
        else:
            enc = "utf-8-sig" if str(self.settings_service.get("exp.csv_encoding")) == "UTF-8-SIG" else "utf-8"
            with out.open("w", newline="", encoding=enc) as fh:
                writer = csv.writer(fh)
                writer.writerow(headers)
                writer.writerows(rows_data)
        return out
