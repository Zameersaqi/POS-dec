"""Layer 3: Vector PDF Generator (A4/A5/Thermal Export & Archive)."""
from __future__ import annotations

from pathlib import Path

from app.printing.templates import PrintDocument


def _escape_pdf_text(text: str) -> str:
    ascii_safe = text.encode("latin-1", errors="replace").decode("latin-1")
    return ascii_safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def compile_vector_pdf_bytes(doc: PrintDocument) -> bytes:
    """Compile PrintDocument IR into valid multi-line Vector PDF 1.4 bytes respecting margins & paper mm."""
    mm_to_pt = 72.0 / 25.4
    w_pt = round(doc.geometry.paper_width_mm * mm_to_pt, 2)
    h_mm = doc.geometry.paper_height_mm if doc.geometry.paper_height_mm is not None else max(140.0, 35.0 + len(doc.blocks) * 6.5)
    h_pt = round(h_mm * mm_to_pt, 2)

    m_left = round(float(doc.profile.get("margin_left_mm") or 6.0) * mm_to_pt, 2)
    m_top = round(float(doc.profile.get("margin_top_mm") or 8.0) * mm_to_pt, 2)
    base_font_pt = max(7, min(18, int(doc.profile.get("font_size") or 10)))

    # Convert IR blocks into textual PDF draw instructions (paginate cleanly for fixed sheets)
    usable_w = max(80.0, w_pt - m_left * 2)
    y = h_pt - m_top - base_font_pt
    pages_ops: list[list[str]] = [[]]

    def push_line(text: str, *, size_pt: int = base_font_pt, bold: bool = False, align: str = "LEFT") -> None:
        nonlocal y
        if y < (m_top + 20.0):
            pages_ops.append([])
            y = h_pt - m_top - size_pt
        est_w = len(text) * (size_pt * 0.52)
        if align == "CENTER":
            x = max(m_left, m_left + (usable_w - est_w) / 2.0)
        elif align == "RIGHT":
            x = max(m_left, m_left + usable_w - est_w)
        else:
            x = m_left
        font_ref = "/F2" if bold else "/F1"
        pages_ops[-1].append(f"BT {font_ref} {size_pt} Tf {x:.2f} {y:.2f} Td ({_escape_pdf_text(text)}) Tj ET")
        y -= size_pt * 1.45

    for blk in doc.blocks:
        if blk.kind in ("TEXT", "URDU_TEXT"):
            sz = base_font_pt + 2 if blk.double_size else base_font_pt
            push_line(blk.text, size_pt=sz, bold=blk.bold, align=blk.align)
        elif blk.kind == "RULE":
            push_line("-" * min(90, doc.geometry.chars_per_line), size_pt=max(7, base_font_pt - 1))
        elif blk.kind in ("KV", "TOTAL"):
            sz = base_font_pt + 2 if blk.double_size else base_font_pt
            gap = "   "
            push_line(f"{blk.text}{gap}{blk.right_text}", size_pt=sz, bold=blk.bold)
        elif blk.kind in ("TABLE_HEADER", "TABLE_ROW"):
            line = " | ".join(str(c) for c in blk.columns)
            push_line(line, size_pt=max(7, base_font_pt - 1), bold=blk.bold)
        elif blk.kind == "BARCODE" and blk.barcode_value:
            push_line(f"[||| BARCODE: {blk.barcode_value} |||]", size_pt=base_font_pt, bold=True, align="CENTER")

    # Assemble minimal standards-compliant PDF 1.4 file
    objects: list[bytes] = []
    # 1: Catalog, 2: Pages, 3: F1 Regular, 4: F2 Bold
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")

    page_obj_ids: list[int] = []
    content_obj_ids: list[int] = []
    next_id = 5
    for _ in pages_ops:
        page_obj_ids.append(next_id)
        content_obj_ids.append(next_id + 1)
        next_id += 2

    kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects.append(f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_ids)} >>\nendobj\n".encode("ascii"))
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n")
    objects.append(b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier-Bold >>\nendobj\n")

    for idx, ops in enumerate(pages_ops):
        pid = page_obj_ids[idx]
        cid = content_obj_ids[idx]
        stream_data = ("\n".join(ops) + "\n").encode("latin-1", errors="replace")
        objects.append(
            (
                f"{pid} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w_pt} {h_pt}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {cid} 0 R >>\nendobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{cid} 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"endstream\nendobj\n"
        )

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(buf)


def write_pdf_file(doc: PrintDocument, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(compile_vector_pdf_bytes(doc))
    return output_path
