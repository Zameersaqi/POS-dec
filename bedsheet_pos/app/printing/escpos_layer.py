"""Layer 2: ESC/POS Raw Command Compiler & Cash Drawer Pulse Dispatch."""
from __future__ import annotations

import socket
from pathlib import Path

from app.printing.templates import PrintDocument
from app.printing.urdu_raster import clamp_logo_bitmap, rasterize_urdu_text

ESC_INIT = b"\x1b@"
ESC_ALIGN_LEFT = b"\x1ba\x00"
ESC_ALIGN_CENTER = b"\x1ba\x01"
ESC_ALIGN_RIGHT = b"\x1ba\x02"
ESC_BOLD_ON = b"\x1bE\x01"
ESC_BOLD_OFF = b"\x1bE\x00"
ESC_DOUBLE_ON = b"\x1d!\x11"
ESC_DOUBLE_OFF = b"\x1d!\x00"
GS_PARTIAL_CUT = b"\x1dV\x42\x00"
ESC_DRAWER_KICK_PIN2 = b"\x1bp\x00\x19\xfa"


def compile_escpos(doc: PrintDocument) -> bytes:
    """Compile PrintDocument IR into exact ESC/POS raw byte payload."""
    out = bytearray()
    out.extend(ESC_INIT)
    cpl = doc.geometry.chars_per_line

    for blk in doc.blocks:
        if blk.align == "CENTER":
            out.extend(ESC_ALIGN_CENTER)
        elif blk.align == "RIGHT":
            out.extend(ESC_ALIGN_RIGHT)
        else:
            out.extend(ESC_ALIGN_LEFT)

        if blk.kind == "LOGO" and blk.logo_path:
            bmp = clamp_logo_bitmap(blk.logo_path, blk.max_width_dots)
            out.extend(bmp.to_escpos_gs_v0())
            out.extend(b"\n")
        elif blk.kind == "URDU_TEXT":
            if bool(doc.profile.get("urdu_raster", 1)):
                bmp = rasterize_urdu_text(
                    blk.text,
                    max_width_dots=min(blk.max_width_dots, doc.geometry.printable_width_dots),
                    font_size=int(doc.profile.get("font_size") or 18),
                    font_family=str(doc.profile.get("font_family") or "Noto Naskh Arabic"),
                    align=blk.align,
                )
                out.extend(bmp.to_escpos_gs_v0())
                out.extend(b"\n")
            else:
                out.extend((blk.text + "\n").encode("utf-8", errors="replace"))
        elif blk.kind in ("TEXT", "RULE"):
            if blk.bold:
                out.extend(ESC_BOLD_ON)
            if blk.double_size:
                out.extend(ESC_DOUBLE_ON)
            text = blk.text if blk.kind == "TEXT" else ("-" * cpl)
            out.extend((text + "\n").encode("cp437", errors="replace"))
            if blk.double_size:
                out.extend(ESC_DOUBLE_OFF)
            if blk.bold:
                out.extend(ESC_BOLD_OFF)
        elif blk.kind in ("KV", "TOTAL"):
            if blk.bold:
                out.extend(ESC_BOLD_ON)
            if blk.double_size:
                out.extend(ESC_DOUBLE_ON)
            eff_cpl = cpl // 2 if blk.double_size else cpl
            left = blk.text[: max(1, eff_cpl - len(blk.right_text) - 1)]
            space = max(1, eff_cpl - len(left) - len(blk.right_text))
            line = f"{left}{' ' * space}{blk.right_text}"
            out.extend((line + "\n").encode("cp437", errors="replace"))
            if blk.double_size:
                out.extend(ESC_DOUBLE_OFF)
            if blk.bold:
                out.extend(ESC_BOLD_OFF)
        elif blk.kind in ("TABLE_HEADER", "TABLE_ROW"):
            if blk.bold:
                out.extend(ESC_BOLD_ON)
            cols = list(blk.columns)
            widths = list(blk.widths) if blk.widths else [cpl // max(1, len(cols))] * len(cols)
            parts: list[str] = []
            for idx, val in enumerate(cols):
                w = widths[idx] if idx < len(widths) else 8
                txt = str(val)[:w]
                parts.append(txt.ljust(w) if idx == 0 else txt.rjust(w))
            row_str = "".join(parts)[:cpl]
            out.extend((row_str + "\n").encode("cp437", errors="replace"))
            if blk.bold:
                out.extend(ESC_BOLD_OFF)
        elif blk.kind == "BARCODE":
            data = blk.barcode_value.encode("ascii", errors="ignore")[:32]
            if data:
                # Code 128 HRI below (GS H 2, GS h 56, GS w 2, GS k 73 len data)
                out.extend(b"\x1dH\x02\x1dh\x38\x1dw\x02")
                out.extend(bytes([0x1D, 0x6B, 73, len(data) + 2]))
                out.extend(b"{B" + data + b"\n")
        elif blk.kind == "FEED":
            lines = max(1, min(10, int(blk.text or "2")))
            out.extend(bytes([0x1B, 0x64, lines]))
        elif blk.kind == "CUT":
            out.extend(GS_PARTIAL_CUT)
        elif blk.kind == "DRAWER_KICK":
            out.extend(ESC_DRAWER_KICK_PIN2)

    copies = max(1, int(doc.profile.get("copies") or 1))
    return bytes(out) * copies


def dispatch_raw_bytes(payload: bytes, *, connection_type: str, target: str) -> None:
    """Send compiled RAW ESC/POS or ZPL bytes to LAN IP:port, Windows RAW queue, or local output file."""
    conn_t = connection_type.upper()
    if conn_t in ("LAN", "WIFI"):
        host, _, port_s = target.partition(":")
        port = int(port_s or "9100")
        with socket.create_connection((host.strip(), port), timeout=5.0) as sock:
            sock.sendall(payload)
        return

    if conn_t in ("USB", "SHARED"):
        try:
            import win32print  # type: ignore

            h = win32print.OpenPrinter(target)
            try:
                win32print.StartDocPrinter(h, 1, ("BedsheetPOS RAW Job", None, "RAW"))
                try:
                    win32print.StartPagePrinter(h)
                    win32print.WritePrinter(h, payload)
                    win32print.EndPagePrinter(h)
                finally:
                    win32print.EndDocPrinter(h)
            finally:
                win32print.ClosePrinter(h)
            return
        except ImportError as exc:
            raise RuntimeError("Windows RAW print spooler requires pywin32 on Windows.") from exc

    if conn_t == "BLUETOOTH_COM":
        try:
            import serial  # type: ignore

            with serial.Serial(target, baudrate=9600, timeout=5) as ser:
                ser.write(payload)
            return
        except ImportError as exc:
            raise RuntimeError("Bluetooth COM printing requires pyserial.") from exc

    if conn_t == "FILE_PDF" and target:
        Path(target).write_bytes(payload)
