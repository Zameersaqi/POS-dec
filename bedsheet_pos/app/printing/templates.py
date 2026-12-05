"""Unified Document Layout IR & Template Renderer for all 13 Document Types."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.domain.money import format_money_pkr
from app.domain.quantity import format_qty_milli
from app.printing.dot_geometry import DotGeometry, compute_dot_geometry


@dataclass(frozen=True)
class PrintBlock:
    """Engine-agnostic printable block rendered identically across Preview, ESC/POS, ZPL, PDF, and Driver."""

    kind: str  # LOGO | TEXT | URDU_TEXT | RULE | KV | TABLE_HEADER | TABLE_ROW | TOTAL | BARCODE | FEED | CUT | DRAWER_KICK
    text: str = ""
    right_text: str = ""
    align: str = "LEFT"  # LEFT | CENTER | RIGHT
    bold: bool = False
    double_size: bool = False
    columns: tuple[str, ...] = ()
    widths: tuple[int, ...] = ()
    barcode_value: str = ""
    barcode_human: str = ""
    logo_path: str = ""
    max_width_dots: int = 384


@dataclass
class PrintDocument:
    document_type: str
    title: str
    workstation_id: str
    profile: dict[str, Any]
    geometry: DotGeometry
    blocks: list[PrintBlock] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def is_thermal_roll(self) -> bool:
        return str(self.profile.get("paper_preset", "")).startswith("ROLL_")


def format_barcode_display(raw_sku: str, pad_digits: int) -> str:
    """Apply print.barcode_pad_digits ONLY for barcode symbology/rendering; stored SKU stays raw."""
    cleaned = raw_sku.strip()
    if pad_digits > 0 and cleaned.isdigit() and len(cleaned) < pad_digits:
        return cleaned.zfill(pad_digits)
    return cleaned


class DocumentTemplateBuilder:
    """Builds exact, engine-parity PrintDocument IR from SQLite state and SettingsService values."""

    def __init__(self, settings: dict[str, Any]) -> None:
        self.settings = settings
        self.currency_symbol = str(settings.get("reg.currency_symbol") or "Rs.")
        self.currency_decimals = int(settings.get("reg.currency_decimals") or 0)
        self.show_tax_breakdown = bool(settings.get("inv.show_tax_breakdown", True))
        self.label_show_price = bool(settings.get("print.label_show_price", False))
        self.barcode_pad_digits = int(settings.get("print.barcode_pad_digits") or 0)
        self.logo_max_dots_setting = int(settings.get("tpl.logo_max_dots") or 384)
        self.receipt_footer = str(settings.get("tpl.receipt_footer") or "Thank you for shopping with us!")

    def fmt_money(self, paisa: int) -> str:
        return format_money_pkr(paisa, symbol=self.currency_symbol, decimals=self.currency_decimals)

    def _shop_header_blocks(
        self, conn: sqlite3.Connection, geometry: DotGeometry, profile: dict[str, Any]
    ) -> list[PrintBlock]:
        shop = conn.execute("SELECT * FROM shop_profile WHERE id = 1;").fetchone()
        shop_dict = dict(shop) if shop else {}
        shop_name = str(shop_dict.get("shop_name") or self.settings.get("shop.name") or "Bedsheet POS Store")
        urdu_name = str(shop_dict.get("urdu_name") or self.settings.get("shop.urdu_name") or "")
        tagline = str(shop_dict.get("tagline") or self.settings.get("shop.tagline") or "")
        phone = str(shop_dict.get("phone") or "")
        address = str(shop_dict.get("address") or "")
        logo_path = str(shop_dict.get("logo_path") or self.settings.get("shop.logo_path") or "")

        blocks: list[PrintBlock] = []
        if logo_path and Path(logo_path).exists():
            blocks.append(
                PrintBlock(
                    kind="LOGO",
                    logo_path=logo_path,
                    align=str(profile.get("logo_alignment") or "CENTER"),
                    max_width_dots=geometry.effective_logo_max_dots,
                )
            )
        blocks.append(PrintBlock(kind="TEXT", text=shop_name, align="CENTER", bold=True, double_size=True))
        if urdu_name.strip():
            blocks.append(
                PrintBlock(
                    kind="URDU_TEXT",
                    text=urdu_name.strip(),
                    align="CENTER",
                    max_width_dots=geometry.printable_width_dots,
                )
            )
        if tagline.strip():
            blocks.append(PrintBlock(kind="TEXT", text=tagline.strip(), align="CENTER"))
        if address.strip():
            blocks.append(PrintBlock(kind="TEXT", text=address.strip(), align="CENTER"))
        if phone.strip():
            blocks.append(PrintBlock(kind="TEXT", text=f"Tel: {phone.strip()}", align="CENTER"))
        blocks.append(PrintBlock(kind="RULE", text="-" * geometry.chars_per_line))
        return blocks

    def build_sale_document(
        self,
        conn: sqlite3.Connection,
        *,
        sale_id: int,
        document_type: str,
        profile: dict[str, Any],
        is_cash_sale: bool | None = None,
        reprint: bool = False,
    ) -> PrintDocument:
        geom = compute_dot_geometry(profile, global_logo_max_dots=self.logo_max_dots_setting)
        sale = conn.execute(
            """
            SELECT s.*, c.name AS customer_name, c.phone AS customer_phone,
                   u.full_name AS cashier_name, u.username AS cashier_username
            FROM sales s
            LEFT JOIN customers c ON c.id = s.customer_id
            LEFT JOIN users u ON u.id = s.cashier_id
            WHERE s.id = ?;
            """,
            (sale_id,),
        ).fetchone()
        if sale is None:
            raise ValueError(f"Sale #{sale_id} not found for printing.")
        sale_d = dict(sale)

        lines = conn.execute(
            """
            SELECT sl.*, v.sku, p.name_en, p.name_urdu, u.code AS unit_code, fr.roll_code
            FROM sale_lines sl
            JOIN variants v ON v.id = sl.variant_id
            JOIN products p ON p.id = v.product_id
            JOIN units u ON u.id = sl.unit_id
            LEFT JOIN fabric_rolls fr ON fr.id = sl.roll_id
            WHERE sl.sale_id = ?
            ORDER BY sl.line_no ASC;
            """,
            (sale_id,),
        ).fetchall()

        payments = conn.execute(
            """
            SELECT sp.*, pm.code AS method_code, pm.name AS method_name, pm.affects_cash_drawer
            FROM sale_payments sp
            JOIN payment_methods pm ON pm.id = sp.payment_method_id
            WHERE sp.sale_id = ?
            ORDER BY sp.id ASC;
            """,
            (sale_id,),
        ).fetchall()

        if is_cash_sale is None:
            is_cash_sale = any(int(p["affects_cash_drawer"]) == 1 for p in payments)

        blocks = self._shop_header_blocks(conn, geom, profile)
        doc_label = "TAX INVOICE" if document_type == "FULL_INVOICE_A4A5" else "SALES RECEIPT"
        if sale_d["status"] == "VOIDED":
            doc_label += " [VOIDED]"
        elif reprint:
            doc_label += " [REPRINT]"
        blocks.append(PrintBlock(kind="TEXT", text=doc_label, align="CENTER", bold=True))
        blocks.append(PrintBlock(kind="KV", text=f"Invoice: {sale_d['invoice_no']}", right_text=f"Tier: {sale_d['price_tier']}"))
        blocks.append(
            PrintBlock(
                kind="KV",
                text=f"Date: {str(sale_d['posted_at'])[:16]}",
                right_text=f"Cashier: {sale_d.get('cashier_username') or '-'}",
            )
        )
        blocks.append(PrintBlock(kind="KV", text=f"Customer: {sale_d.get('customer_name') or 'Walk-In'}", right_text=str(sale_d.get("customer_phone") or "")))
        blocks.append(PrintBlock(kind="RULE", text="-" * geom.chars_per_line))

        # Columns adapted cleanly to printable width
        blocks.append(
            PrintBlock(
                kind="TABLE_HEADER",
                columns=("Item", "Qty", "Rate", "Total"),
                widths=(max(12, geom.chars_per_line - 24), 6, 8, 10),
                bold=True,
            )
        )
        blocks.append(PrintBlock(kind="RULE", text="-" * geom.chars_per_line))

        for raw_ln in lines:
            ln = dict(raw_ln)
            qty_txt = f"{format_qty_milli(int(ln['qty_milli']))} {ln['unit_code']}"
            name_txt = f"{ln['sku']} {ln['name_en']}"
            if ln["roll_code"]:
                name_txt += f" [{ln['roll_code']}]"
            blocks.append(
                PrintBlock(
                    kind="TABLE_ROW",
                    columns=(
                        name_txt,
                        qty_txt,
                        self.fmt_money(int(ln["unit_rate_paisa"])),
                        self.fmt_money(int(ln["line_total_paisa"])),
                    ),
                    widths=(max(12, geom.chars_per_line - 24), 6, 8, 10),
                )
            )
            if str(ln.get("name_urdu") or "").strip() and bool(profile.get("urdu_raster", 1)):
                blocks.append(
                    PrintBlock(
                        kind="URDU_TEXT",
                        text=str(ln["name_urdu"]).strip(),
                        align="RIGHT",
                        max_width_dots=geom.printable_width_dots,
                    )
                )

        blocks.append(PrintBlock(kind="RULE", text="-" * geom.chars_per_line))
        blocks.append(PrintBlock(kind="KV", text="Subtotal", right_text=self.fmt_money(int(sale_d["subtotal_paisa"]))))
        total_disc = int(sale_d["line_disc_paisa"]) + int(sale_d["order_disc_paisa"])
        if total_disc > 0:
            blocks.append(PrintBlock(kind="KV", text="Discount", right_text=f"-{self.fmt_money(total_disc)}"))
        if self.show_tax_breakdown and int(sale_d["tax_paisa"]) > 0:
            blocks.append(PrintBlock(kind="KV", text="Tax", right_text=self.fmt_money(int(sale_d["tax_paisa"]))))
        blocks.append(
            PrintBlock(
                kind="TOTAL",
                text="GRAND TOTAL",
                right_text=self.fmt_money(int(sale_d["grand_total_paisa"])),
                bold=True,
                double_size=True,
            )
        )
        blocks.append(PrintBlock(kind="RULE", text="-" * geom.chars_per_line))
        for p in payments:
            ref = f" ({p['reference_no']})" if p["reference_no"] else ""
            blocks.append(PrintBlock(kind="KV", text=f"Paid {p['method_name']}{ref}", right_text=self.fmt_money(int(p["amount_paisa"]))))
        if int(sale_d["balance_paisa"]) > 0:
            blocks.append(PrintBlock(kind="KV", text="Credit Balance Due", right_text=self.fmt_money(int(sale_d["balance_paisa"])), bold=True))

        blocks.append(PrintBlock(kind="RULE", text="-" * geom.chars_per_line))
        blocks.append(PrintBlock(kind="BARCODE", barcode_value=str(sale_d["invoice_no"]), barcode_human=str(sale_d["invoice_no"]), align="CENTER"))
        return_policy = str(self.settings.get("shop.return_policy") or "")
        if return_policy:
            blocks.append(PrintBlock(kind="TEXT", text=return_policy, align="CENTER"))
        if self.receipt_footer:
            blocks.append(PrintBlock(kind="TEXT", text=self.receipt_footer, align="CENTER", bold=True))

        blocks.append(PrintBlock(kind="FEED", text="3"))
        if bool(profile.get("auto_cut")):
            blocks.append(PrintBlock(kind="CUT"))
        if bool(profile.get("drawer_kick")) and is_cash_sale and bool(self.settings.get("print.open_drawer_on_cash_sale")):
            blocks.append(PrintBlock(kind="DRAWER_KICK"))

        return PrintDocument(
            document_type=document_type,
            title=f"{doc_label} {sale_d['invoice_no']}",
            workstation_id=str(profile.get("workstation_id") or ""),
            profile=profile,
            geometry=geom,
            blocks=blocks,
            meta={"sale_id": sale_id, "invoice_no": sale_d["invoice_no"], "is_cash_sale": bool(is_cash_sale)},
        )

    def build_barcode_label_document(
        self,
        conn: sqlite3.Connection,
        *,
        variant_id: int,
        profile: dict[str, Any],
        roll_id: int | None = None,
        copies: int = 1,
    ) -> PrintDocument:
        geom = compute_dot_geometry(profile, global_logo_max_dots=self.logo_max_dots_setting)
        row = conn.execute(
            """
            SELECT v.id, v.sku, v.attribute_signature, v.retail_price_paisa,
                   p.name_en, p.short_name, p.name_urdu
            FROM variants v
            JOIN products p ON p.id = v.product_id
            WHERE v.id = ?;
            """,
            (variant_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Variant #{variant_id} not found for barcode label.")
        v = dict(row)

        raw_code = str(v["sku"])
        display_code = format_barcode_display(raw_code, self.barcode_pad_digits)
        roll_code = ""
        if roll_id is not None:
            r = conn.execute("SELECT roll_code, remaining_length_milli FROM fabric_rolls WHERE id = ?;", (roll_id,)).fetchone()
            if r:
                roll_code = str(r["roll_code"])
                display_code = roll_code

        title_line = str(v["short_name"] or v["name_en"])
        if v["attribute_signature"]:
            title_line = f"{title_line} ({v['attribute_signature']})"

        shop = conn.execute("SELECT shop_name FROM shop_profile WHERE id = 1;").fetchone()
        shop_name = str(shop["shop_name"]) if shop else "Bedsheet POS"

        blocks: list[PrintBlock] = [
            PrintBlock(kind="TEXT", text=shop_name, align="CENTER", bold=True),
            PrintBlock(kind="TEXT", text=title_line, align="CENTER"),
            PrintBlock(kind="BARCODE", barcode_value=display_code, barcode_human=display_code, align="CENTER"),
        ]
        if self.label_show_price:
            blocks.append(
                PrintBlock(
                    kind="TEXT",
                    text=self.fmt_money(int(v["retail_price_paisa"])),
                    align="CENTER",
                    bold=True,
                )
            )
        if roll_code:
            blocks.append(PrintBlock(kind="TEXT", text=f"Roll: {roll_code}", align="CENTER"))

        return PrintDocument(
            document_type="BARCODE_LABEL",
            title=f"Label {display_code}",
            workstation_id=str(profile.get("workstation_id") or ""),
            profile=profile,
            geometry=geom,
            blocks=blocks,
            meta={
                "variant_id": variant_id,
                "raw_sku": raw_code,
                "barcode_payload": display_code,
                "roll_id": roll_id,
                "copies": max(1, int(copies)),
                "show_price": self.label_show_price,
                "price_text": self.fmt_money(int(v["retail_price_paisa"])) if self.label_show_price else "",
            },
        )

    def build_generic_document(
        self,
        conn: sqlite3.Connection,
        *,
        document_type: str,
        source_type: str,
        source_id: int,
        profile: dict[str, Any],
        title: str | None = None,
        lines: list[tuple[str, str]] | None = None,
    ) -> PrintDocument:
        """Builds structured IR for remaining operational docs (TEST, QUOTATION, PO, GRN, SHIFT_SUMMARY, REPORT, etc.)."""
        if document_type in ("POS_RECEIPT", "FULL_INVOICE_A4A5") and source_type == "SALE" and source_id > 0:
            return self.build_sale_document(conn, sale_id=source_id, document_type=document_type, profile=profile)
        if document_type == "BARCODE_LABEL" and source_type in ("VARIANT", "ROLL") and source_id > 0:
            if source_type == "ROLL":
                r = conn.execute("SELECT variant_id FROM fabric_rolls WHERE id = ?;", (source_id,)).fetchone()
                vid = int(r["variant_id"]) if r else source_id
                return self.build_barcode_label_document(conn, variant_id=vid, roll_id=source_id, profile=profile)
            return self.build_barcode_label_document(conn, variant_id=source_id, profile=profile)

        geom = compute_dot_geometry(profile, global_logo_max_dots=self.logo_max_dots_setting)
        blocks = self._shop_header_blocks(conn, geom, profile)
        doc_title = title or f"{document_type} #{source_id}"
        blocks.append(PrintBlock(kind="TEXT", text=doc_title, align="CENTER", bold=True))
        blocks.append(PrintBlock(kind="RULE", text="-" * geom.chars_per_line))
        if lines:
            for k, v in lines:
                blocks.append(PrintBlock(kind="KV", text=str(k), right_text=str(v)))
        else:
            blocks.append(PrintBlock(kind="KV", text="Document Type:", right_text=document_type))
            blocks.append(PrintBlock(kind="KV", text="Profile Layer:", right_text=str(profile.get("layer") or "")))
            blocks.append(PrintBlock(kind="KV", text="Width / DPI:", right_text=f"{geom.printable_width_mm}mm @ {geom.dpi} DPI"))
            blocks.append(PrintBlock(kind="KV", text="Logo Clamped Dots:", right_text=str(geom.effective_logo_max_dots)))
        blocks.append(PrintBlock(kind="RULE", text="-" * geom.chars_per_line))
        blocks.append(PrintBlock(kind="TEXT", text=self.receipt_footer, align="CENTER"))
        blocks.append(PrintBlock(kind="FEED", text="2"))
        if bool(profile.get("auto_cut")):
            blocks.append(PrintBlock(kind="CUT"))

        return PrintDocument(
            document_type=document_type,
            title=doc_title,
            workstation_id=str(profile.get("workstation_id") or ""),
            profile=profile,
            geometry=geom,
            blocks=blocks,
            meta={"source_type": source_type, "source_id": source_id},
        )
