"""Physical-to-Dot Geometry Calculator for Thermal, Label & Vector Page Printers (AT-05 / PRT-01..04)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MM_PER_INCH = 25.4

PAPER_PRESETS: dict[str, dict[str, Any]] = {
    "ROLL_58MM": {
        "paper_width_mm": 58.0,
        "paper_height_mm": None,
        "printable_width_mm": 48.0,
        "default_dpi": 203,
        "default_logo_max_dots": 384,
    },
    "ROLL_80MM": {
        "paper_width_mm": 80.0,
        "paper_height_mm": None,
        "printable_width_mm": 72.0,
        "default_dpi": 203,
        "default_logo_max_dots": 576,
    },
    "A4": {
        "paper_width_mm": 210.0,
        "paper_height_mm": 297.0,
        "printable_width_mm": 190.0,
        "default_dpi": 300,
        "default_logo_max_dots": 600,
    },
    "A5": {
        "paper_width_mm": 148.0,
        "paper_height_mm": 210.0,
        "printable_width_mm": 132.0,
        "default_dpi": 300,
        "default_logo_max_dots": 500,
    },
    "LABEL_50x25": {
        "paper_width_mm": 50.0,
        "paper_height_mm": 25.0,
        "printable_width_mm": 46.0,
        "default_dpi": 203,
        "default_logo_max_dots": 256,
    },
    "LABEL_40x30": {
        "paper_width_mm": 40.0,
        "paper_height_mm": 30.0,
        "printable_width_mm": 36.0,
        "default_dpi": 203,
        "default_logo_max_dots": 256,
    },
    "LABEL_38x25": {
        "paper_width_mm": 38.0,
        "paper_height_mm": 25.0,
        "printable_width_mm": 34.0,
        "default_dpi": 203,
        "default_logo_max_dots": 256,
    },
}


@dataclass(frozen=True)
class DotGeometry:
    dpi: int
    orientation: str
    scaling_pct: int
    paper_width_mm: float
    paper_height_mm: float | None
    printable_width_mm: float
    paper_width_dots: int
    paper_height_dots: int | None
    printable_width_dots: int
    margin_top_dots: int
    margin_right_dots: int
    margin_bottom_dots: int
    margin_left_dots: int
    effective_logo_max_dots: int
    chars_per_line: int


def mm_to_dots(mm: float, dpi: int, scaling_pct: int = 100) -> int:
    """Convert physical millimeters to integer dots rounded cleanly to nearest dot."""
    if mm <= 0 or dpi <= 0:
        return 0
    return max(1, round((float(mm) / MM_PER_INCH) * int(dpi) * (float(scaling_pct) / 100.0)))


def compute_dot_geometry(profile: dict[str, Any], *, global_logo_max_dots: int | None = None) -> DotGeometry:
    """Derive exact dot & character column geometry from a printer_profiles record."""
    dpi = int(profile.get("dpi") or 203)
    scaling_pct = int(profile.get("scaling_pct") or 100)
    orientation = str(profile.get("orientation") or "PORTRAIT").upper()

    raw_w_mm = float(profile.get("paper_width_mm") or 80.0)
    raw_h_mm = float(profile["paper_height_mm"]) if profile.get("paper_height_mm") is not None else None
    raw_printable_mm = float(profile.get("printable_width_mm") or raw_w_mm)

    m_top = float(profile.get("margin_top_mm") or 0.0)
    m_right = float(profile.get("margin_right_mm") or 0.0)
    m_bottom = float(profile.get("margin_bottom_mm") or 0.0)
    m_left = float(profile.get("margin_left_mm") or 0.0)

    if orientation == "LANDSCAPE" and raw_h_mm is not None:
        eff_w_mm = raw_h_mm
        eff_h_mm: float | None = raw_w_mm
        eff_printable_mm = min(eff_w_mm, max(10.0, eff_w_mm - m_left - m_right))
    else:
        eff_w_mm = raw_w_mm
        eff_h_mm = raw_h_mm
        eff_printable_mm = min(raw_printable_mm, max(10.0, eff_w_mm - m_left - m_right))

    paper_w_dots = mm_to_dots(eff_w_mm, dpi, 100)
    paper_h_dots = mm_to_dots(eff_h_mm, dpi, 100) if eff_h_mm is not None else None
    printable_w_dots = mm_to_dots(eff_printable_mm, dpi, scaling_pct)

    m_top_d = mm_to_dots(m_top, dpi, 100) if m_top > 0 else 0
    m_right_d = mm_to_dots(m_right, dpi, 100) if m_right > 0 else 0
    m_bottom_d = mm_to_dots(m_bottom, dpi, 100) if m_bottom > 0 else 0
    m_left_d = mm_to_dots(m_left, dpi, 100) if m_left > 0 else 0

    prof_logo_cap = int(profile.get("logo_max_dots") or 384)
    caps = [prof_logo_cap, printable_w_dots]
    if global_logo_max_dots is not None and global_logo_max_dots > 0:
        caps.append(int(global_logo_max_dots))
    eff_logo_max_dots = max(8, min(caps))

    # Standard ESC/POS Font A is 12 dots wide -> e.g. 576 / 12 = 48 chars on 80mm, 384 / 12 = 32 chars on 58mm
    chars_per_line = max(24, printable_w_dots // 12)

    return DotGeometry(
        dpi=dpi,
        orientation=orientation,
        scaling_pct=scaling_pct,
        paper_width_mm=eff_w_mm,
        paper_height_mm=eff_h_mm,
        printable_width_mm=eff_printable_mm,
        paper_width_dots=paper_w_dots,
        paper_height_dots=paper_h_dots,
        printable_width_dots=printable_w_dots,
        margin_top_dots=m_top_d,
        margin_right_dots=m_right_d,
        margin_bottom_dots=m_bottom_d,
        margin_left_dots=m_left_d,
        effective_logo_max_dots=eff_logo_max_dots,
        chars_per_line=chars_per_line,
    )
