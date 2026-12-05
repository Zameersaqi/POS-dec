"""Deterministic integer-paisa money arithmetic & whole-PKR formatting (Section 6 / Part 5)."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from app.config.errors import ValidationError

PAISA_PER_PKR = Decimal("100")


def pkr_to_paisa(amount: str | int | Decimal) -> int:
    """Parse user-entered PKR amount (never binary float) into integer paisa using ROUND_HALF_UP."""
    if isinstance(amount, float):
        raise ValidationError("Binary float is forbidden for monetary inputs; pass str, int, or Decimal.")
    try:
        dec = Decimal(str(amount).replace(",", "").strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"Invalid currency amount: '{amount}'.") from exc
    if not dec.is_finite():
        raise ValidationError("Currency amount must be finite.")
    return int((dec * PAISA_PER_PKR).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def paisa_to_decimal_pkr(paisa: int) -> Decimal:
    return (Decimal(int(paisa)) / PAISA_PER_PKR).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_money_pkr(
    paisa: int,
    *,
    symbol: str = "Rs.",
    decimals: int = 0,
    include_symbol: bool = True,
) -> str:
    """Format integer paisa for UI/prints; reg.currency_decimals=0 renders rounded whole PKR."""
    dec_pkr = Decimal(int(paisa)) / PAISA_PER_PKR
    if decimals == 0:
        rounded = int(dec_pkr.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        formatted = f"{rounded:,}"
    else:
        rounded = dec_pkr.quantize(Decimal(f"0.{'0' * decimals}"), rounding=ROUND_HALF_UP)
        formatted = f"{rounded:,.{decimals}f}"
    return f"{symbol} {formatted}" if include_symbol and symbol else formatted


def apply_pct_discount(amount_paisa: int, pct: Decimal | str | int) -> int:
    """Compute percentage discount in paisa with ROUND_HALF_UP."""
    try:
        pct_dec = Decimal(str(pct))
    except InvalidOperation as exc:
        raise ValidationError(f"Invalid discount percentage: '{pct}'.") from exc
    if pct_dec < Decimal("0") or pct_dec > Decimal("100"):
        raise ValidationError("Discount percentage must be between 0 and 100.")
    raw = (Decimal(int(amount_paisa)) * pct_dec) / Decimal("100")
    return int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
