"""Layer 1: Windows GDI / Qt QPrinter Spooler Driver Renderer."""
from __future__ import annotations

from app.printing.templates import PrintDocument


def print_via_windows_driver(doc: PrintDocument) -> None:
    """Render PrintDocument directly via Qt QPrinter/QPainter to configured Windows print queue."""
    queue = str(doc.profile.get("windows_queue") or "").strip()
    if not queue:
        raise RuntimeError(f"Printer profile '{doc.profile.get('profile_name')}' has no Windows queue configured.")

    from PySide6.QtCore import QMarginsF, QSizeF, Qt
    from PySide6.QtGui import QFont, QPageLayout, QPageSize, QPainter
    from PySide6.QtPrintSupport import QPrinter

    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setPrinterName(queue)
    printer.setCopyCount(max(1, int(doc.profile.get("copies") or 1)))
    if str(doc.profile.get("colour_mode") or "MONOCHROME") == "MONOCHROME":
        printer.setColorMode(QPrinter.ColorMode.GrayScale)
    else:
        printer.setColorMode(QPrinter.ColorMode.Color)

    orient = (
        QPageLayout.Orientation.Landscape
        if doc.geometry.orientation == "LANDSCAPE"
        else QPageLayout.Orientation.Portrait
    )
    h_mm = float(doc.geometry.paper_height_mm or 297.0)
    page_size = QPageSize(QSizeF(doc.geometry.paper_width_mm, h_mm), QPageSize.Unit.Millimeter)
    margins = QMarginsF(
        float(doc.profile.get("margin_left_mm") or 0.0),
        float(doc.profile.get("margin_top_mm") or 0.0),
        float(doc.profile.get("margin_right_mm") or 0.0),
        float(doc.profile.get("margin_bottom_mm") or 0.0),
    )
    printer.setPageLayout(QPageLayout(page_size, orient, margins, QPageLayout.Unit.Millimeter))

    painter = QPainter(printer)
    if not painter.isActive():
        raise RuntimeError(f"Failed to start Windows print job on queue '{queue}'.")
    try:
        scale = float(doc.geometry.scaling_pct) / 100.0
        painter.scale(scale, scale)
        rect = printer.pageRect(QPrinter.Unit.DevicePixel)
        y = 20
        base_pt = int(doc.profile.get("font_size") or 11)
        family = str(doc.profile.get("font_family") or "Noto Naskh Arabic")

        for blk in doc.blocks:
            if y > rect.height() - 40:
                printer.newPage()
                y = 20
            font = QFont(family, base_pt + (3 if blk.double_size else 0))
            font.setBold(blk.bold)
            painter.setFont(font)
            line_h = int(font.pointSize() * (printer.resolution() / 72.0) * 1.6)
            if blk.kind in ("TEXT", "URDU_TEXT"):
                flags = (
                    Qt.AlignmentFlag.AlignHCenter
                    if blk.align == "CENTER"
                    else (Qt.AlignmentFlag.AlignRight if blk.align == "RIGHT" else Qt.AlignmentFlag.AlignLeft)
                )
                painter.drawText(0, y, int(rect.width()), line_h, flags, blk.text)
                y += line_h
            elif blk.kind in ("KV", "TOTAL"):
                painter.drawText(0, y, int(rect.width() * 0.65), line_h, Qt.AlignmentFlag.AlignLeft, blk.text)
                painter.drawText(int(rect.width() * 0.65), y, int(rect.width() * 0.35), line_h, Qt.AlignmentFlag.AlignRight, blk.right_text)
                y += line_h
            elif blk.kind == "RULE":
                painter.drawLine(0, y + line_h // 2, int(rect.width()), y + line_h // 2)
                y += max(10, line_h // 2)
            elif blk.kind in ("TABLE_HEADER", "TABLE_ROW"):
                col_w = int(rect.width() / max(1, len(blk.columns)))
                for idx, val in enumerate(blk.columns):
                    painter.drawText(idx * col_w, y, col_w, line_h, Qt.AlignmentFlag.AlignLeft, str(val))
                y += line_h
            elif blk.kind == "BARCODE" and blk.barcode_value:
                painter.drawText(0, y, int(rect.width()), line_h, Qt.AlignmentFlag.AlignHCenter, f"*{blk.barcode_value}*")
                y += line_h
    finally:
        painter.end()
