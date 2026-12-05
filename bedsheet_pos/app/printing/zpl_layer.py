"""Layer 2: ZPL II & TSPL Barcode Label Compiler."""
from __future__ import annotations

from app.printing.templates import PrintDocument


def compile_zpl(doc: PrintDocument) -> bytes:
    """Compile BARCODE_LABEL PrintDocument IR into ZPL II commands bounded by physical dot geometry."""
    geom = doc.geometry
    pw = max(120, geom.paper_width_dots)
    ll = max(100, geom.paper_height_dots or 200)
    copies = max(1, int(doc.meta.get("copies") or doc.profile.get("copies") or 1))

    lines: list[str] = ["^XA", f"^PW{pw}", f"^LL{ll}", "^CI28"]
    y = max(12, geom.margin_top_dots + 12)
    x = max(12, geom.margin_left_dots + 12)
    text_w = max(80, geom.printable_width_dots - 16)

    for blk in doc.blocks:
        if blk.kind == "TEXT" and blk.text.strip():
            font_h = 26 if blk.bold else 20
            font_w = 22 if blk.bold else 18
            lines.append(f"^FO{x},{y}^A0N,{font_h},{font_w}^FB{text_w},1,0,C^FD{blk.text.strip()}^FS")
            y += font_h + 6
        elif blk.kind == "BARCODE" and blk.barcode_value:
            bar_h = max(48, min(90, ll - y - 48))
            bx = max(x, (pw - min(text_w, max(120, len(blk.barcode_value) * 18))) // 2)
            lines.append(f"^FO{bx},{y}^BY2,2,{bar_h}^BCN,{bar_h},Y,N,N^FD{blk.barcode_value}^FS")
            y += bar_h + 26
        elif blk.kind == "KV" and blk.text.strip():
            lines.append(f"^FO{x},{y}^A0N,18,16^FD{blk.text} {blk.right_text}^FS")
            y += 22

    lines.append(f"^PQ{copies},0,1,Y")
    lines.append("^XZ")
    return ("\n".join(lines) + "\n").encode("utf-8")


def compile_tspl(doc: PrintDocument) -> bytes:
    """Alternative TSPL label output for TSC/Xprinter thermal label devices."""
    geom = doc.geometry
    w_mm = round(geom.paper_width_mm, 1)
    h_mm = round(geom.paper_height_mm or 25.0, 1)
    copies = max(1, int(doc.meta.get("copies") or doc.profile.get("copies") or 1))
    cmds: list[str] = [f"SIZE {w_mm} mm, {h_mm} mm", "GAP 2 mm, 0 mm", "DIRECTION 1", "CLS"]
    y = 16
    for blk in doc.blocks:
        if blk.kind == "TEXT" and blk.text.strip():
            safe = blk.text.replace('"', "'")
            cmds.append(f'TEXT 20,{y},"2",0,1,1,"{safe}"')
            y += 26
        elif blk.kind == "BARCODE" and blk.barcode_value:
            cmds.append(f'BARCODE 24,{y},"128",56,1,0,2,2,"{blk.barcode_value}"')
            y += 82
    cmds.append(f"PRINT {copies},1")
    return ("\r\n".join(cmds) + "\r\n").encode("utf-8")
