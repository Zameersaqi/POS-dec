"""Pure headless POS CartState, serialization, largest-remainder discount proration, and CartCalculator (AT-02, UT-04, CART-01..06)."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.config.errors import ValidationError
from app.domain.quantity import validate_unit_qty_milli
from app.domain.tax import compute_line_tax


@dataclass
class CartLine:
    variant_id: int
    sku: str
    product_name: str
    unit_id: int
    unit_code: str
    qty_milli: int
    unit_rate_paisa: int
    catalog_unit_rate_paisa: int
    min_price_paisa: int = 0
    enforce_min_price: bool = True
    wac_cost_paisa: int = 0
    is_continuous: bool = False
    decimal_places: int = 0
    item_type: str = "STANDARD"
    attribute_signature: str = ""
    product_name_urdu: str = ""
    roll_id: int | None = None
    roll_code: str = ""
    line_disc_mode: str = "FIXED"  # FIXED | PCT
    line_disc_value: int = 0  # paisa if FIXED, basis points (100=1%) if PCT
    tax_rate_bps: int = 0
    tax_mode: str = "EXCLUSIVE"
    price_override: bool = False
    override_approver_id: int | None = None
    line_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_id": self.line_id,
            "variant_id": self.variant_id,
            "sku": self.sku,
            "product_name": self.product_name,
            "product_name_urdu": self.product_name_urdu,
            "attribute_signature": self.attribute_signature,
            "item_type": self.item_type,
            "unit_id": self.unit_id,
            "unit_code": self.unit_code,
            "is_continuous": self.is_continuous,
            "decimal_places": self.decimal_places,
            "qty_milli": self.qty_milli,
            "unit_rate_paisa": self.unit_rate_paisa,
            "catalog_unit_rate_paisa": self.catalog_unit_rate_paisa,
            "min_price_paisa": self.min_price_paisa,
            "enforce_min_price": self.enforce_min_price,
            "wac_cost_paisa": self.wac_cost_paisa,
            "roll_id": self.roll_id,
            "roll_code": self.roll_code,
            "line_disc_mode": self.line_disc_mode,
            "line_disc_value": self.line_disc_value,
            "tax_rate_bps": self.tax_rate_bps,
            "tax_mode": self.tax_mode,
            "price_override": self.price_override,
            "override_approver_id": self.override_approver_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CartLine:
        return cls(**data)


@dataclass
class CartState:
    customer_id: int = 1
    customer_name: str = "Walk-In Customer"
    price_tier: str = "RETAIL"
    price_list_id: int | None = None
    lines: list[CartLine] = field(default_factory=list)
    order_disc_mode: str = "FIXED"  # FIXED | PCT
    order_disc_value: int = 0  # paisa if FIXED, basis points (100=1%) if PCT
    discount_reason: str = ""
    discount_approver_id: int | None = None

    def add_or_increment_line(
        self,
        new_line: CartLine,
        *,
        duplicate_policy: str = "INCREMENT_QTY",
    ) -> CartLine:
        """Merge matching non-roll variant rows when policy is INCREMENT_QTY."""
        if (
            duplicate_policy == "INCREMENT_QTY"
            and new_line.roll_id is None
            and new_line.item_type != "ROLL_FABRIC"
        ):
            for existing in self.lines:
                if (
                    existing.variant_id == new_line.variant_id
                    and existing.roll_id is None
                    and existing.unit_rate_paisa == new_line.unit_rate_paisa
                ):
                    existing.qty_milli += new_line.qty_milli
                    return existing
        self.lines.append(new_line)
        return new_line

    def remove_line(self, index: int) -> None:
        if 0 <= index < len(self.lines):
            self.lines.pop(index)

    def clear(self) -> None:
        self.lines.clear()
        self.order_disc_mode = "FIXED"
        self.order_disc_value = 0
        self.discount_reason = ""
        self.discount_approver_id = None
        self.customer_id = 1
        self.customer_name = "Walk-In Customer"
        self.price_list_id = None

    def to_json(self) -> str:
        payload = {
            "customer_id": self.customer_id,
            "customer_name": self.customer_name,
            "price_tier": self.price_tier,
            "price_list_id": self.price_list_id,
            "order_disc_mode": self.order_disc_mode,
            "order_disc_value": self.order_disc_value,
            "discount_reason": self.discount_reason,
            "discount_approver_id": self.discount_approver_id,
            "lines": [ln.to_dict() for ln in self.lines],
        }
        return json.dumps(payload, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str) -> CartState:
        payload = json.loads(raw)
        return cls(
            customer_id=int(payload.get("customer_id", 1)),
            customer_name=str(payload.get("customer_name", "Walk-In Customer")),
            price_tier=str(payload.get("price_tier", "RETAIL")),
            price_list_id=payload.get("price_list_id"),
            order_disc_mode=str(payload.get("order_disc_mode", "FIXED")),
            order_disc_value=int(payload.get("order_disc_value", 0)),
            discount_reason=str(payload.get("discount_reason", "")),
            discount_approver_id=payload.get("discount_approver_id"),
            lines=[CartLine.from_dict(x) for x in payload.get("lines", [])],
        )


@dataclass(frozen=True)
class ComputedCartLine:
    line_no: int
    source: CartLine
    line_gross_paisa: int
    line_disc_paisa: int
    after_line_disc_paisa: int
    order_disc_alloc_paisa: int
    taxable_net_paisa: int
    tax_paisa: int
    line_total_paisa: int
    below_min_price: bool


@dataclass(frozen=True)
class CartCalculation:
    lines: tuple[ComputedCartLine, ...]
    subtotal_paisa: int
    line_disc_paisa: int
    order_disc_paisa: int
    tax_paisa: int
    grand_total_paisa: int
    effective_discount_pct: Decimal
    requires_discount_pin: bool
    requires_discount_reason: bool
    requires_min_price_pin: bool
    exceeds_max_discount_cap: bool


class CartCalculator:
    """Stateless fixed-point cart calculation & discount policy evaluator."""

    @staticmethod
    def _allocate_largest_remainder(total_to_alloc: int, weights: list[int]) -> list[int]:
        """Distribute total_to_alloc proportionally by weights with zero 1-paisa drift (AT-02)."""
        n = len(weights)
        if n == 0 or total_to_alloc <= 0:
            return [0] * n
        weight_sum = sum(weights)
        if weight_sum <= 0:
            return [0] * n

        exact_num = [Decimal(total_to_alloc) * Decimal(w) for w in weights]
        floors = [int(num // Decimal(weight_sum)) for num in exact_num]
        remainders = [
            (num % Decimal(weight_sum), idx)
            for idx, num in enumerate(exact_num)
        ]
        remainder_units = total_to_alloc - sum(floors)
        remainders.sort(key=lambda pair: (-pair[0], pair[1]))
        for i in range(remainder_units):
            floors[remainders[i][1]] += 1
        return floors

    @classmethod
    def compute(
        cls,
        cart: CartState,
        *,
        cashier_max_disc_pct: Decimal = Decimal("5.0"),
        max_total_disc_pct: Decimal = Decimal("25.0"),
        require_reason_above_paisa: int = 500000,
        enforce_min_price_global: bool = True,
    ) -> CartCalculation:
        if not cart.lines:
            return CartCalculation(
                lines=(),
                subtotal_paisa=0,
                line_disc_paisa=0,
                order_disc_paisa=0,
                tax_paisa=0,
                grand_total_paisa=0,
                effective_discount_pct=Decimal("0"),
                requires_discount_pin=False,
                requires_discount_reason=False,
                requires_min_price_pin=False,
                exceeds_max_discount_cap=False,
            )

        line_grosses: list[int] = []
        line_discs: list[int] = []
        after_line_discs: list[int] = []

        for ln in cart.lines:
            validate_unit_qty_milli(
                ln.qty_milli,
                unit={"code": ln.unit_code, "is_continuous": ln.is_continuous},
            )
            if ln.unit_rate_paisa < 0:
                raise ValidationError("Unit price cannot be negative.")
            gross = int(
                (
                    (Decimal(ln.qty_milli) * Decimal(ln.unit_rate_paisa)) / Decimal("1000")
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
            if ln.line_disc_mode == "PCT":
                if ln.line_disc_value < 0 or ln.line_disc_value > 10000:
                    raise ValidationError("Line discount percentage must be between 0% and 100%.")
                ldisc = int(
                    (
                        (Decimal(gross) * Decimal(ln.line_disc_value)) / Decimal("10000")
                    ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                )
            else:
                if ln.line_disc_value < 0:
                    raise ValidationError("Line discount cannot be negative.")
                ldisc = min(gross, int(ln.line_disc_value))

            line_grosses.append(gross)
            line_discs.append(ldisc)
            after_line_discs.append(gross - ldisc)

        subtotal_paisa = sum(line_grosses)
        total_line_disc_paisa = sum(line_discs)
        net_before_order_disc = sum(after_line_discs)

        if cart.order_disc_mode == "PCT":
            if cart.order_disc_value < 0 or cart.order_disc_value > 10000:
                raise ValidationError("Order discount percentage must be between 0% and 100%.")
            order_disc_total = int(
                (
                    (Decimal(net_before_order_disc) * Decimal(cart.order_disc_value))
                    / Decimal("10000")
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
        else:
            if cart.order_disc_value < 0:
                raise ValidationError("Order discount cannot be negative.")
            order_disc_total = min(net_before_order_disc, int(cart.order_disc_value))

        order_allocs = cls._allocate_largest_remainder(order_disc_total, after_line_discs)

        computed_lines: list[ComputedCartLine] = []
        total_tax_paisa = 0
        grand_total_paisa = 0
        any_below_min = False

        for idx, ln in enumerate(cart.lines):
            alloc = order_allocs[idx]
            taxable_base = after_line_discs[idx] - alloc
            tax_res = compute_line_tax(
                taxable_base,
                tax_rate_bps=ln.tax_rate_bps,
                tax_mode=ln.tax_mode,
            )
            total_tax_paisa += tax_res.tax_paisa
            grand_total_paisa += tax_res.gross_total_paisa

            below_min = (
                enforce_min_price_global
                and ln.enforce_min_price
                and ln.min_price_paisa > 0
                and ln.unit_rate_paisa < ln.min_price_paisa
            )
            if below_min:
                any_below_min = True

            computed_lines.append(
                ComputedCartLine(
                    line_no=idx + 1,
                    source=ln,
                    line_gross_paisa=line_grosses[idx],
                    line_disc_paisa=line_discs[idx],
                    after_line_disc_paisa=after_line_discs[idx],
                    order_disc_alloc_paisa=alloc,
                    taxable_net_paisa=tax_res.taxable_net_paisa,
                    tax_paisa=tax_res.tax_paisa,
                    line_total_paisa=tax_res.gross_total_paisa,
                    below_min_price=below_min,
                )
            )

        total_disc_paisa = total_line_disc_paisa + order_disc_total
        if subtotal_paisa > 0:
            eff_pct = (
                (Decimal(total_disc_paisa) * Decimal("100")) / Decimal(subtotal_paisa)
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            eff_pct = Decimal("0")

        requires_disc_pin = eff_pct > cashier_max_disc_pct and cart.discount_approver_id is None
        requires_reason = (
            require_reason_above_paisa > 0
            and total_disc_paisa > require_reason_above_paisa
            and not cart.discount_reason.strip()
        )
        exceeds_max_cap = eff_pct > max_total_disc_pct
        requires_min_pin = any_below_min and any(
            cl.below_min_price and cl.source.override_approver_id is None for cl in computed_lines
        )

        return CartCalculation(
            lines=tuple(computed_lines),
            subtotal_paisa=subtotal_paisa,
            line_disc_paisa=total_line_disc_paisa,
            order_disc_paisa=order_disc_total,
            tax_paisa=total_tax_paisa,
            grand_total_paisa=grand_total_paisa,
            effective_discount_pct=eff_pct,
            requires_discount_pin=requires_disc_pin,
            requires_discount_reason=requires_reason,
            requires_min_price_pin=requires_min_pin,
            exceeds_max_discount_cap=exceeds_max_cap,
        )
