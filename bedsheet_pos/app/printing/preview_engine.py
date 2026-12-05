"""True Engine-Parity Print Preview Engine (AT-05): renders directly from PrintDocument IR & DotGeometry."""
from __future__ import annotations

import html
from dataclasses import dataclass, field
from typing import Any

from app.printing.dot_geometry import DotGeometry
from app.printing.templates import PrintDocument
from app.printing.urdu_raster import clamp_logo_bitmap


@dataclass(frozen=True)
class PreviewDocument:
    title: str
    document_type: str
    layer: str
    geometry: DotGeometry
    preview_text: str
    preview_html: str
    logo_rendered_width_dots: int | None = None
    barcode_payloads: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)


class TruePreviewEngine:
    """Renders exact geometry-matched previews from the identical IR compiled by ESC/POS, ZPL, PDF, and Driver."""

    @classmethod
    def render(cls, doc: PrintDocument) -> PreviewDocument:
        geom = doc.geometry
        cpl = geom.chars_per_line
        lines: list[str] = []
        html_rows: list[str] = []
        logo_width: int | None = None
        barcodes: list[str] = []
        warnings: list[str] = []

        if geom.printable_width_mm > geom.paper_width_mm:
            warnings.append("Printable width exceeds paper width.")

        for blk in doc.blocks:
            if blk.kind == "LOGO":
                bmp = clamp_logo_bitmap(blk.logo_path, blk.max_width_dots)
                logo_width = bmp.width_dots
                if logo_width > geom.effective_logo_max_dots:
                    warnings.append(f"Logo width {logo_width} exceeds clamped cap {geom.effective_logo_max_dots}.")
                marker = f"[LOGO {bmp.width_dots}x{bmp.height_dots} dots | {blk.align}]"
                lines.append(marker.center(cpl) if blk.align == "CENTER" else marker)
                html_rows.append(
                    f'<div style="text-align:{blk.align.lower()};padding:4px 0;">'
                    f'<span style="display:inline-block;border:1px dashed #64748B;padding:4px 8px;font-size:11px;">'
                    f'{html.escape(marker)}</span></div>'
                )
            elif blk.kind in ("TEXT", "URDU_TEXT"):
                t = blk.text.strip()
                if blk.align == "CENTER":
                    lines.append(t.center(cpl))
                elif blk.align == "RIGHT":
                    lines.append(t.rjust(cpl))
                else:
                    lines.append(t)
                weight = "700" if blk.bold else "400"
                fsize = "15px" if blk.double_size else "12px"
                direction = "rtl" if blk.kind == "URDU_TEXT" else "ltr"
                html_rows.append(
                    f'<div dir="{direction}" style="text-align:{blk.align.lower()};font-weight:{weight};font-size:{fsize};">{html.escape(t)}</div>'
                )
            elif blk.kind == "RULE":
                rule = "-" * cpl
                lines.append(rule)
                html_rows.append('<hr style="border:none;border-top:1px dashed #94A3B8;margin:4px 0;"/>')
            elif blk.kind in ("KV", "TOTAL"):
                eff = cpl // 2 if blk.double_size else cpl
                left = blk.text[: max(1, eff - len(blk.right_text) - 1)]
                gap = max(1, eff - len(left) - len(blk.right_text))
                lines.append(f"{left}{' ' * gap}{blk.right_text}")
                weight = "700" if blk.bold else "400"
                fsize = "15px" if blk.double_size else "12px"
                html_rows.append(
                    f'<div style="display:flex;justify-content:space-between;font-weight:{weight};font-size:{fsize};">'
                    f'<span>{html.escape(blk.text)}</span><span>{html.escape(blk.right_text)}</span></div>'
                )
            elif blk.kind in ("TABLE_HEADER", "TABLE_ROW"):
                widths = list(blk.widths) if blk.widths else [cpl // max(1, len(blk.columns))] * len(blk.columns)
                parts: list[str] = []
                td_html: list[str] = []
                for idx, val in enumerate(blk.columns):
                    w = widths[idx] if idx < len(widths) else 8
                    txt = str(val)[:w]
                    parts.append(txt.ljust(w) if idx == 0 else txt.rjust(w))
                    align = "left" if idx == 0 else "right"
                    td_html.append(f'<td style="text-align:{align};padding:1px 3px;">{html.escape(str(val))}</td>')
                lines.append("".join(parts)[:cpl])
                weight = "700" if blk.bold else "400"
                html_rows.append(f'<table style="width:100%;font-size:11px;font-weight:{weight};"><tr>{"".join(td_html)}</tr></table>')
            elif blk.kind == "BARCODE" and blk.barcode_value:
                barcodes.append(blk.barcode_value)
                bar_str = f"||| {blk.barcode_value} |||"
                lines.append(bar_str.center(cpl))
                html_rows.append(
                    f'<div style="text-align:center;margin:6px 0;">'
                    f'<div style="font-family:monospace;letter-spacing:2px;font-weight:700;">|||||||||||||||</div>'
                    f'<div style="font-size:11px;">{html.escape(blk.barcode_human or blk.barcode_value)}</div></div>'
                )

        # Render exact paper-width container so preview geometry reflects mm/dots 1:1
        px_width = max(240, min(820, round(geom.paper_width_mm * 3.78)))
        pad_l = round(float(doc.profile.get("margin_left_mm") or 2.0) * 3.78)
        pad_r = round(float(doc.profile.get("margin_right_mm") or 2.0) * 3.78)
        pad_t = round(float(doc.profile.get("margin_top_mm") or 3.0) * 3.78)
        pad_b = round(float(doc.profile.get("margin_bottom_mm") or 3.0) * 3.78)
        html_doc = (
            f'<div style="width:{px_width}px;background:#FFFFFF;color:#0F172A;'
            f'border:1px solid #CBD5E1;padding:{pad_t}px {pad_r}px {pad_b}px {pad_l}px;'
            f'font-family:\'{html.escape(str(doc.profile.get("font_family") or "Noto Naskh Arabic"))}\',monospace;">'
            + "".join(html_rows)
            + "</div>"
        )

        return PreviewDocument(
            title=doc.title,
            document_type=doc.document_type,
            layer=str(doc.profile.get("layer") or "PDF"),
            geometry=geom,
            preview_text="\n".join(lines),
            preview_html=html_doc,
            logo_rendered_width_dots=logo_width,
            barcode_payloads=tuple(barcodes),
            warnings=tuple(warnings),
        )
