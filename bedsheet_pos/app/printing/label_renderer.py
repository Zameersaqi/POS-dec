"""Barcode Label Compilation & Sheet Helper (AT-06 / PRT-06)."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.printing.pdf_layer import compile_vector_pdf_bytes
from app.printing.templates import DocumentTemplateBuilder, PrintDocument
from app.printing.zpl_layer import compile_tspl, compile_zpl


def compile_barcode_label_payload(
    conn: sqlite3.Connection,
    *,
    variant_id: int,
    profile: dict[str, Any],
    settings: dict[str, Any],
    roll_id: int | None = None,
    copies: int = 1,
    dialect: str = "ZPL",
) -> tuple[PrintDocument, bytes]:
    """Build barcode label document & compile into ZPL, TSPL, or PDF vector sheet."""
    builder = DocumentTemplateBuilder(settings)
    doc = builder.build_barcode_label_document(
        conn,
        variant_id=variant_id,
        profile=profile,
        roll_id=roll_id,
        copies=copies,
    )
    layer = str(profile.get("layer") or "ZPL").upper()
    if layer == "PDF" or dialect.upper() == "PDF":
        return doc, compile_vector_pdf_bytes(doc)
    if dialect.upper() == "TSPL":
        return doc, compile_tspl(doc)
    return doc, compile_zpl(doc)
