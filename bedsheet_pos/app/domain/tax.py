"""Pure integer-paisa Tax Engine supporting EXCLUSIVE and INCLUSIVE modes (UT-03, ST-05)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.config.errors import ValidationError

BPS_SCALE = Decimal("10000")


@dataclass(frozen=True)
class LineTaxResult:
    taxable_net_paisa: int
    tax_paisa: int
    gross_total_paisa: int
    tax_rate_bps: int
    tax_mode: str


def compute_line_tax(
    amount_after_discounts_paisa: int,
    *,
    tax_rate_bps: int,
    tax_mode: str,
) -> LineTaxResult:
    """Compute exact tax and line total in integer paisa using ROUND_HALF_UP."""
    amt = int(amount_after_discounts_paisa)
    bps = int(tax_rate_bps)
    mode = str(tax_mode or "EXCLUSIVE").strip().upper()
    if amt < 0:
        raise ValidationError("Taxable line amount cannot be negative.")
    if bps < 0 or bps > 10000:
        raise ValidationError("Tax rate must be between 0 and 10000 basis points.")
    if mode not in ("EXCLUSIVE", "INCLUSIVE"):
        raise ValidationError(f"Unsupported tax mode '{tax_mode}'.")

    if bps == 0 or amt == 0:
        return LineTaxResult(
            taxable_net_paisa=amt,
            tax_paisa=0,
            gross_total_paisa=amt,
            tax_rate_bps=bps,
            tax_mode=mode,
        )

    if mode == "EXCLUSIVE":
        tax_p = int(
            ((Decimal(amt) * Decimal(bps)) / BPS_SCALE).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        return LineTaxResult(
            taxable_net_paisa=amt,
            tax_paisa=tax_p,
            gross_total_paisa=amt + tax_p,
            tax_rate_bps=bps,
            tax_mode=mode,
        )

    # INCLUSIVE: back-calculate net cleanly so net + tax == inclusive total (zero penny drift)
    net_p = int(
        ((Decimal(amt) * BPS_SCALE) / (BPS_SCALE + Decimal(bps))).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )
    tax_p = amt - net_p
    return LineTaxResult(
        taxable_net_paisa=net_p,
        tax_paisa=tax_p,
        gross_total_paisa=amt,
        tax_rate_bps=bps,
        tax_mode=mode,
    )
