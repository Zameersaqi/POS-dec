"""Pure domain pricing resolution across tier, price lists, and date-bounded promotions."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any


@dataclass(frozen=True)
class PriceListRule:
    price_list_id: int
    price_list_name: str
    priority: int
    mode: str  # FIXED | PERCENT
    value: int  # paisa when FIXED, basis points (or pct*100) / integer percent? Check convention!


@dataclass(frozen=True)
class PromotionRule:
    promotion_id: int
    name: str
    scope: str  # VARIANT | BRAND | CATEGORY | ALL
    target_id: int | None
    discount_type: str  # PCT | FIXED
    discount_value: int  # basis points (100 = 1%) or paisa? Using integer bps for PCT (0..10000) or whole/scaled
    start_at: str
    end_at: str
    priority: int
    is_active: bool = True


@dataclass(frozen=True)
class PriceResolutionResult:
    variant_id: int
    tier: str
    base_price_paisa: int
    price_list_price_paisa: int
    effective_price_paisa: int
    min_price_paisa: int
    applied_price_list: str | None = None
    applied_promotions: tuple[str, ...] = field(default_factory=tuple)


def _pct_value_to_decimal(raw_val: int) -> Decimal:
    """Convert stored integer value (basis points: 1000 = 10.00%) to Decimal percentage."""
    return Decimal(int(raw_val)) / Decimal("100")


def _parse_iso_utc(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_effective_price(
    *,
    variant_id: int,
    product_id: int,
    category_ids_lineage: set[int],
    brand_id: int | None,
    tier: str,
    retail_price_paisa: int,
    wholesale_price_paisa: int,
    min_price_paisa: int,
    price_list_rules: list[dict[str, Any]] | None = None,
    promotions: list[dict[str, Any]] | None = None,
    now_utc: datetime | None = None,
    enable_auto_promos: bool = True,
) -> PriceResolutionResult:
    """Resolve authoritative unit price in paisa across tier -> highest-priority price list -> active promotions."""
    tier_upper = tier.upper()
    if tier_upper == "WHOLESALE" and wholesale_price_paisa > 0:
        base_price = int(wholesale_price_paisa)
    else:
        base_price = int(retail_price_paisa)

    current_price = base_price
    applied_pl: str | None = None

    if price_list_rules:
        ordered_pl = sorted(price_list_rules, key=lambda r: (int(r["priority"]), int(r["price_list_id"])))
        top_pl = ordered_pl[0]
        applied_pl = str(top_pl["price_list_name"])
        if top_pl["mode"] == "FIXED":
            current_price = max(0, int(top_pl["value"]))
        elif top_pl["mode"] == "PERCENT":
            # value is basis points off base_price (e.g. 1000 = 10% off base_price)
            pct = _pct_value_to_decimal(int(top_pl["value"]))
            disc = int(((Decimal(base_price) * pct) / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            current_price = max(0, base_price - disc)

    pl_price = current_price
    applied_promos: list[str] = []

    if enable_auto_promos and promotions:
        now = now_utc or datetime.now(timezone.utc)
        matching: list[dict[str, Any]] = []
        scope_rank = {"VARIANT": 1, "BRAND": 2, "CATEGORY": 3, "ALL": 4}
        for p in promotions:
            if not int(p.get("is_active", 1)):
                continue
            try:
                start_dt = _parse_iso_utc(str(p["start_at"]))
                end_dt = _parse_iso_utc(str(p["end_at"]))
            except ValueError:
                continue
            if not (start_dt <= now <= end_dt):
                continue

            sc = str(p["scope"]).upper()
            tid = p.get("target_id")
            if sc == "VARIANT" and tid == variant_id:
                matching.append(p)
            elif sc == "BRAND" and brand_id is not None and tid == brand_id:
                matching.append(p)
            elif sc == "CATEGORY" and tid is not None and int(tid) in category_ids_lineage:
                matching.append(p)
            elif sc == "ALL":
                matching.append(p)

        if matching:
            matching.sort(
                key=lambda p: (
                    int(p.get("priority", 100)),
                    scope_rank.get(str(p["scope"]).upper(), 99),
                    int(p["id"]),
                )
            )
            best = matching[0]
            dtype = str(best["discount_type"]).upper()
            dval = int(best["discount_value"])
            if dtype == "FIXED":
                current_price = max(0, current_price - dval)
            elif dtype == "PCT":
                pct = _pct_value_to_decimal(dval)
                disc = int(
                    ((Decimal(current_price) * pct) / Decimal("100")).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
                current_price = max(0, current_price - disc)
            applied_promos.append(str(best["name"]))

    return PriceResolutionResult(
        variant_id=variant_id,
        tier=tier_upper,
        base_price_paisa=base_price,
        price_list_price_paisa=pl_price,
        effective_price_paisa=max(0, current_price),
        min_price_paisa=int(min_price_paisa),
        applied_price_list=applied_pl,
        applied_promotions=tuple(applied_promos),
    )
