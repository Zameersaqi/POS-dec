"""Fixed-point milli-unit quantities (scale=1000) and explicit unit conversion domain (Section 6, UT-02)."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from app.config.errors import ValidationError

QTY_SCALE = Decimal("1000")
MICRO_SCALE = Decimal("1000000")


def to_milli(value: str | int | Decimal) -> int:
    """Convert user/Decimal quantity into integer milli-units (ROUND_HALF_UP)."""
    if isinstance(value, float):
        raise ValidationError("Binary float is forbidden for quantities; pass str, int, or Decimal.")
    try:
        dec = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"Invalid quantity: '{value}'.") from exc
    if not dec.is_finite():
        raise ValidationError("Quantity must be finite.")
    return int((dec * QTY_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def milli_to_decimal(milli: int) -> Decimal:
    return Decimal(int(milli)) / QTY_SCALE


def format_qty_milli(milli: int, *, decimal_places: int = 3, is_continuous: bool = True) -> str:
    dec = milli_to_decimal(milli)
    if not is_continuous or decimal_places == 0:
        if dec == int(dec):
            return str(int(dec))
    q_fmt = Decimal("1") if decimal_places == 0 else Decimal(f"0.{'0' * decimal_places}")
    rounded = dec.quantize(q_fmt, rounding=ROUND_HALF_UP)
    if is_continuous and decimal_places > 0:
        s = format(rounded, "f").rstrip("0").rstrip(".")
        return s if s else "0"
    return str(int(rounded))


def factor_to_micro(factor: str | int | Decimal) -> int:
    if isinstance(factor, float):
        raise ValidationError("Binary float is forbidden for conversion factors.")
    try:
        dec = Decimal(str(factor).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"Invalid conversion factor: '{factor}'.") from exc
    if not dec.is_finite() or dec <= 0:
        raise ValidationError("Conversion factor must be greater than zero.")
    micro = int((dec * MICRO_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if micro <= 0:
        raise ValidationError("Conversion factor is too small.")
    return micro


def validate_unit_qty_milli(
    qty_milli: int,
    *,
    unit: dict[str, Any] | None = None,
    unit_code: str | None = None,
    is_continuous: bool | None = None,
    allow_zero: bool = False,
) -> None:
    """Validate discrete vs continuous precision and step rules."""
    if qty_milli < 0 or (qty_milli == 0 and not allow_zero):
        raise ValidationError(
            "Quantity cannot be negative." if allow_zero else "Quantity must be greater than zero."
        )
    if unit is not None:
        is_cont = bool(unit.get("is_continuous", 0))
        code = str(unit.get("code") or unit_code or "")
    else:
        is_cont = bool(is_continuous)
        code = str(unit_code or "")
    if not is_cont and (qty_milli % 1000) != 0:
        raise ValidationError(
            f"Unit '{code}' is discrete and only allows whole numbers."
        )


def convert_qty_milli(
    qty_milli: int,
    *,
    from_unit_code: str,
    to_unit_code: str,
    factor_micro: int | None = None,
) -> int:
    """Convert milli-quantity strictly via explicit conversion factor (UT-02: NO implicit GAZ<->MTR)."""
    f_code = from_unit_code.strip().upper()
    t_code = to_unit_code.strip().upper()
    if f_code == t_code:
        return int(qty_milli)
    if factor_micro is None or int(factor_micro) <= 0:
        raise ValidationError(
            f"No explicit unit conversion defined between '{f_code}' and '{t_code}'. Configure it in Unit Conversions first."
        )
    raw = (Decimal(int(qty_milli)) * Decimal(int(factor_micro))) / MICRO_SCALE
    return int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
