"""Authoritative 36-category, 9-group typed SettingsRegistry (Section 18.1-18.3)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from app.config.errors import ValidationError

PARENT_GROUPS: tuple[str, ...] = (
    "General",
    "Sales & Billing",
    "Catalogue & Inventory",
    "Pricing & Marketing",
    "Purchasing & Parties",
    "Operations & Finance",
    "People, Security & Audit",
    "Printing, Hardware & Appearance",
    "System & Data",
)

CATEGORIES: dict[int, tuple[str, str]] = {
    1: ("General & Shop Profile", "General"),
    2: ("Sales & POS", "Sales & Billing"),
    3: ("Invoices & Quotations", "Sales & Billing"),
    4: ("Products & Variants", "Catalogue & Inventory"),
    5: ("Pricing & Discounts", "Pricing & Marketing"),
    6: ("Tax", "Pricing & Marketing"),
    7: ("Promotions & Offers", "Pricing & Marketing"),
    8: ("Inventory & Stock", "Catalogue & Inventory"),
    9: ("Fabric Rolls (Thaan)", "Catalogue & Inventory"),
    10: ("Purchasing", "Purchasing & Parties"),
    11: ("Suppliers", "Purchasing & Parties"),
    12: ("Customers & Credit", "Purchasing & Parties"),
    13: ("Payments & Tenders", "Operations & Finance"),
    14: ("Returns & Exchanges", "Operations & Finance"),
    15: ("Delivery & Dispatch", "Operations & Finance"),
    16: ("Stitching & Tailoring", "Operations & Finance"),
    17: ("Cash & Shifts", "Operations & Finance"),
    18: ("Expenses", "Operations & Finance"),
    19: ("Reports & Exports", "System & Data"),
    20: ("Users & Authentication", "People, Security & Audit"),
    21: ("Audit Trail", "People, Security & Audit"),
    22: ("Backup & Restore", "System & Data"),
    23: ("Database Maintenance", "System & Data"),
    24: ("Import/Export", "System & Data"),
    25: ("Printing, Barcodes & Templates", "Printing, Hardware & Appearance"),
    26: ("Dashboard & KPIs", "General"),
    27: ("Advance Orders & Bookings", "Sales & Billing"),
    28: ("Loyalty Program", "Pricing & Marketing"),
    29: ("Stocktake", "Catalogue & Inventory"),
    30: ("UI & Appearance", "Printing, Hardware & Appearance"),
    31: ("Language & Regional", "Printing, Hardware & Appearance"),
    32: ("Keyboard Shortcuts", "Printing, Hardware & Appearance"),
    33: ("Workstation & Hardware", "Printing, Hardware & Appearance"),
    34: ("Application Updates", "System & Data"),
    35: ("Advanced Settings", "System & Data"),
    36: ("Diagnostics & Maintenance", "System & Data"),
}

ValidatorFn = Callable[[Any], Any]


@dataclass(frozen=True)
class SettingDefinition:
    """16-attribute typed setting specification (Section 18.1)."""

    key: str
    category_id: int
    category_name: str
    group_name: str
    label: str
    description: str
    value_type: str  # BOOL | INT | DECIMAL | MONEY_PAISA | STR | JSON
    default_value: Any
    scope: str  # GLOBAL | MODULE | WORKSTATION | USER
    required_permission: str | None
    effect_timing: str
    restart_required: str
    preview_target: str
    backup_policy: str  # Yes | No | Exportable
    audit_level: str  # Yes | No | Mandatory
    dependencies: tuple[str, ...] = field(default_factory=tuple)
    widget_hint: str = "Text"
    choices: tuple[Any, ...] = field(default_factory=tuple)
    min_value: int | Decimal | None = None
    max_value: int | Decimal | None = None
    locked: bool = False
    read_only: bool = False
    validator_fn: ValidatorFn | None = None


def _coerce_bool(val: Any, key: str) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, int) and val in (0, 1):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    raise ValidationError(f"Setting '{key}' cannot be saved: expected boolean value.")


def _coerce_int(val: Any, defn: SettingDefinition) -> int:
    if isinstance(val, bool):
        raise ValidationError(f"Setting '{defn.key}' cannot be saved: expected integer.")
    try:
        num = int(val)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"Setting '{defn.key}' cannot be saved: expected integer.") from exc
    if defn.min_value is not None and num < int(defn.min_value):
        raise ValidationError(
            f"Setting '{defn.key}' cannot be saved: value {num} is below minimum {defn.min_value}."
        )
    if defn.max_value is not None and num > int(defn.max_value):
        raise ValidationError(
            f"Setting '{defn.key}' cannot be saved: value {num} exceeds maximum {defn.max_value}."
        )
    return num


def _coerce_decimal_str(val: Any, defn: SettingDefinition) -> str:
    try:
        dec = Decimal(str(val).strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValidationError(f"Setting '{defn.key}' cannot be saved: invalid decimal number.") from exc
    if not dec.is_finite():
        raise ValidationError(f"Setting '{defn.key}' cannot be saved: non-finite decimal.")
    if defn.min_value is not None and dec < Decimal(str(defn.min_value)):
        raise ValidationError(
            f"Setting '{defn.key}' cannot be saved: value {dec} is below minimum {defn.min_value}."
        )
    if defn.max_value is not None and dec > Decimal(str(defn.max_value)):
        raise ValidationError(
            f"Setting '{defn.key}' cannot be saved: value {dec} exceeds maximum {defn.max_value}."
        )
    return str(dec)


def _coerce_money_paisa(val: Any, defn: SettingDefinition) -> int:
    if isinstance(val, bool):
        raise ValidationError(f"Setting '{defn.key}' cannot be saved: expected integer paisa.")
    try:
        paisa = int(val)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"Setting '{defn.key}' cannot be saved: invalid paisa amount.") from exc
    if paisa < 0:
        raise ValidationError(f"Setting '{defn.key}' cannot be saved: amount cannot be negative.")
    return paisa


def _coerce_str(val: Any, defn: SettingDefinition) -> str:
    if val is None:
        s = ""
    else:
        s = str(val)
    if defn.choices and s not in defn.choices:
        raise ValidationError(
            f"Setting '{defn.key}' cannot be saved: '{s}' must be one of {', '.join(map(str, defn.choices))}."
        )
    return s


def _validate_non_empty(val: Any) -> str:
    s = str(val or "").strip()
    if not s:
        raise ValidationError("Value cannot be empty.")
    return s


def _validate_prefix(val: Any) -> str:
    s = str(val or "").strip()
    if not (1 <= len(s) <= 10):
        raise ValidationError("Prefix must be between 1 and 10 characters.")
    return s


def _validate_currency_decimals(val: Any) -> int:
    num = int(val)
    if num not in (0, 2):
        raise ValidationError("Currency decimals must be 0 (Whole PKR) or 2.")
    return num


def _validate_shortcut(val: Any) -> str:
    s = str(val or "").strip()
    if not s:
        raise ValidationError("Shortcut key cannot be empty.")
    if not re.match(r"^((Ctrl|Alt|Shift)\+)*([A-Za-z0-9]|F[1-9]|F1[0-2])$", s, re.IGNORECASE):
        raise ValidationError(f"Invalid key sequence '{s}'.")
    return s


def _validate_usb_drive(val: Any) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    return str(Path(s))


def _s(
    key: str,
    cat_id: int,
    label: str,
    description: str,
    value_type: str,
    default_value: Any,
    scope: str,
    perm: str | None,
    *,
    effect: str = "Immediate",
    restart: str = "No",
    preview: str = "No",
    backup: str = "Yes",
    audit: str = "Yes",
    deps: tuple[str, ...] = (),
    widget: str = "Text",
    choices: tuple[Any, ...] = (),
    min_val: int | Decimal | None = None,
    max_val: int | Decimal | None = None,
    locked: bool = False,
    read_only: bool = False,
    validator: ValidatorFn | None = None,
) -> SettingDefinition:
    cat_name, group_name = CATEGORIES[cat_id]
    return SettingDefinition(
        key=key,
        category_id=cat_id,
        category_name=cat_name,
        group_name=group_name,
        label=label,
        description=description,
        value_type=value_type,
        default_value=default_value,
        scope=scope,
        required_permission=perm,
        effect_timing=effect,
        restart_required=restart,
        preview_target=preview,
        backup_policy=backup,
        audit_level=audit,
        dependencies=deps,
        widget_hint=widget,
        choices=choices,
        min_value=min_val,
        max_value=max_val,
        locked=locked,
        read_only=read_only,
        validator_fn=validator,
    )


class SettingsRegistry:
    """Authoritative catalog of all 36 settings categories and typed definitions."""

    def __init__(self) -> None:
        defs = [
            # #01 General & Shop Profile
            _s("shop.name", 1, "Shop Name (English)", "Primary shop identity on receipts and invoices.", "STR", "Bedsheet POS Store", "MODULE", "settings.general", preview="Receipt Sample", deps=("shop_profile",), validator=_validate_non_empty),
            _s("shop.urdu_name", 1, "Shop Name (Urdu)", "Urdu shop heading rendered RTL on bilingual receipts.", "STR", "", "MODULE", "settings.general", preview="Receipt Sample", deps=("shop_profile",)),
            _s("shop.logo_path", 1, "Shop Logo", "Stored shop logo image path inside application data.", "STR", "", "MODULE", "settings.general", preview="Receipt Sample", deps=("shop_profile",), widget="ImagePicker"),
            _s("shop.tagline", 1, "Shop Tagline", "Secondary subtitle below shop name.", "STR", "", "MODULE", "settings.general", preview="Receipt Sample", deps=("shop_profile",)),
            _s("shop.return_policy", 1, "Return Policy Text", "Return/exchange policy text printed in receipt footer.", "STR", "Items in original condition may be returned or exchanged within 7 days with invoice.", "MODULE", "settings.general", preview="Receipt Sample", deps=("shop_profile",)),
            _s("shop.setup_completed", 1, "First-Run Setup Completed", "Tracks whether initial shop & owner wizard has finished.", "BOOL", False, "GLOBAL", "settings.general", widget="Toggle", read_only=True),

            # #02 Sales & POS (v3.3 default: PRICE_DISC_BILL)
            _s("pos.hold_expiry_hours", 2, "Held Cart Expiry (Hours)", "Retention duration for parked held sales.", "INT", 72, "MODULE", "settings.pos", min_val=1, max_val=720, widget="SpinBox", deps=("held_sales",)),
            _s("pos.default_price_tier", 2, "Default Price Tier", "Default counter pricing mode.", "STR", "RETAIL", "MODULE", "settings.pos", widget="Dropdown", choices=("RETAIL", "WHOLESALE")),
            _s("pos.enter_chain_mode", 2, "Counter Enter-Chain Mode", "PRICE_DISC_BILL starts at Unit Price (v3.3 default); QTY_PRICE_DISC_BILL retains legacy Qty stage.", "STR", "PRICE_DISC_BILL", "MODULE", "settings.pos", widget="Dropdown", choices=("PRICE_DISC_BILL", "QTY_PRICE_DISC_BILL"), audit="Mandatory"),
            _s("pos.duplicate_scan_increment", 2, "Duplicate Barcode Scan Behaviour", "Action when scanning an item already in the cart.", "STR", "INCREMENT_QTY", "MODULE", "settings.pos", preview="POS Demo", widget="Dropdown", choices=("INCREMENT_QTY", "NEW_LINE", "ASK")),
            _s("pos.enter_chain_include_qty_disc", 2, "Include Qty & Line Disc in Enter Chain", "Optionally include Qty and Line Discount in the primary Enter chain.", "BOOL", False, "MODULE", "settings.pos", preview="POS Demo", widget="Toggle"),

            # #03 Invoices & Quotations
            _s("inv.prefix", 3, "Invoice Prefix", "Prefix string prepended to posted invoice numbers.", "STR", "INV-", "MODULE", "settings.invoices", effect="Next sale", validator=_validate_prefix),
            _s("inv.next_number", 3, "Next Invoice Number", "Next sequential invoice integer (must exceed max existing invoice).", "INT", 1001, "MODULE", "settings.invoices", effect="Next sale", min_val=1, widget="SpinBox", deps=("document_sequences", "sales"), audit="Mandatory"),
            _s("quote.prefix", 3, "Quotation Prefix", "Prefix string for quotations.", "STR", "QT-", "MODULE", "settings.invoices", effect="Next doc", validator=_validate_prefix),
            _s("quote.validity_days", 3, "Quotation Validity (Days)", "Default validity period for new quotes.", "INT", 15, "MODULE", "settings.invoices", effect="Next doc", min_val=1, max_val=365, widget="SpinBox"),
            _s("inv.show_tax_breakdown", 3, "Show Tax Breakdown on Invoice", "Display line/summary tax breakdown on printed sales docs.", "BOOL", True, "MODULE", "settings.invoices", effect="Next doc", widget="Toggle"),

            # #04 Products & Variants
            _s("prod.auto_generate_sku", 4, "Auto-Generate Numeric Product Code", "Automatically issue unique numeric SKUs on variant creation.", "BOOL", True, "MODULE", "settings.products", widget="Toggle"),
            _s("prod.code_sequence_mode", 4, "Product Code Sequence Mode", "Single continuous numeric sequence across all categories.", "STR", "SINGLE_GLOBAL_NUMERIC", "MODULE", "settings.products", widget="Dropdown", choices=("SINGLE_GLOBAL_NUMERIC",), locked=True),
            _s("prod.code_sequence_start", 4, "Product Code Sequence Start", "Seeds global PRODUCT_CODE sequence before first issue; never renumbers.", "INT", 1001, "MODULE", "settings.products", effect="First use", preview="Label Sample", min_val=1, widget="SpinBox", deps=("document_sequences",), audit="Mandatory"),
            _s("prod.sync_barcode_to_code", 4, "Sync Primary Barcode to Code", "Auto-register Code-128 internal barcode matching allocated numeric SKU.", "BOOL", True, "MODULE", "settings.products", widget="Toggle"),
            _s("prod.enforce_min_price", 4, "Enforce Minimum Selling Price", "Block POS rate overrides below min_price_paisa without Manager PIN.", "BOOL", True, "MODULE", "settings.products", preview="POS Demo", widget="Toggle", deps=("variants.min_price_paisa",), audit="Mandatory"),

            # #05 Pricing & Discounts
            _s("disc.cashier_max_pct", 5, "Cashier Max Discount %", "Maximum discount percentage a Cashier can apply without Manager PIN.", "DECIMAL", "5.0", "MODULE", "settings.pricing", preview="Cart Demo", min_val=Decimal("0"), max_val=Decimal("100"), widget="DecimalInput", deps=("pos.approve_discount",), audit="Mandatory"),
            _s("disc.max_total_discount_pct", 5, "Absolute Max Total Discount %", "Hard ceiling preventing combined line/order/promo discount above limit.", "DECIMAL", "25.0", "MODULE", "settings.pricing", preview="Cart Demo", min_val=Decimal("0"), max_val=Decimal("100"), widget="DecimalInput", audit="Mandatory"),
            _s("disc.require_reason_above_paisa", 5, "Require Reason Above (Paisa)", "Mandatory discount reason threshold in paisa.", "MONEY_PAISA", 500000, "MODULE", "settings.pricing", preview="Cart Demo", widget="MoneyInput", audit="Mandatory"),

            # #06 Tax
            _s("tax.default_profile_id", 6, "Default Tax Profile ID", "Default tax_profiles FK applied to newly created products.", "INT", 1, "GLOBAL", "settings.tax", preview="Invoice Sample", min_val=1, widget="SpinBox", deps=("tax_profiles",), audit="Mandatory"),
            _s("tax.inclusive_display", 6, "Tax-Inclusive Shelf Display", "Indicates whether shelf prices include tax by default.", "BOOL", False, "GLOBAL", "settings.tax", preview="Invoice Sample", widget="Toggle", deps=("tax_profiles",), audit="Mandatory"),

            # #07 Promotions & Offers
            _s("promo.enable_auto_rules", 7, "Enable Automatic Promotions", "Evaluate active date-bounded promotions in CartCalculator.", "BOOL", True, "MODULE", "settings.pricing", preview="Cart Demo", widget="Toggle", deps=("promotions",)),

            # #08 Inventory & Stock
            _s("pos.allow_negative_stock", 8, "Allow Negative Stock Sales", "Allow selling when sellable balance is insufficient (audited).", "BOOL", False, "MODULE", "settings.inventory", preview="Stock Panel", widget="Toggle", deps=("stock_balances",), audit="Mandatory"),
            _s("inv.low_stock_threshold_default", 8, "Default Low-Stock Threshold", "Default reorder threshold for new variants.", "INT", 5, "MODULE", "settings.inventory", preview="Stock Panel", min_val=0, max_val=100000, widget="SpinBox"),
            _s("inv.quarantine_location", 8, "Quarantine Location ID", "Default stock_locations ID for rejected/damaged items.", "INT", 2, "MODULE", "settings.inventory", preview="Stock Panel", min_val=1, widget="SpinBox", deps=("stock_locations",), audit="Mandatory"),

            # #09 Fabric Rolls (Thaan)
            _s("roll.remnant_threshold_mtr", 9, "Roll Remnant Threshold (m)", "Remaining length below which rolls auto-transition to REMNANT.", "DECIMAL", "1.500", "MODULE", "settings.inventory", preview="Roll Panel", min_val=Decimal("0"), max_val=Decimal("100"), widget="DecimalInput", deps=("fabric_rolls",)),
            _s("roll.allocation_strategy", 9, "Roll Allocation Strategy", "FIFO suggestion or manual roll selection at POS.", "STR", "FIFO_SUGGEST", "MODULE", "settings.inventory", preview="Roll Panel", widget="Dropdown", choices=("FIFO_SUGGEST", "MANUAL_SELECT"), deps=("fabric_rolls",)),
            _s("uom.gaz_to_meter_factor", 9, "Gaz to Meter Conversion Factor", "Shop-configured conversion factor when explicit GAZ-MTR conversion is used.", "DECIMAL", "0.9144", "GLOBAL", "settings.inventory", min_val=Decimal("0.0001"), max_val=Decimal("10"), widget="DecimalInput"),

            # #10 Purchasing
            _s("po.over_receipt_tolerance_pct", 10, "PO Over-Receipt Tolerance %", "Permitted percentage received above PO quantity.", "DECIMAL", "0.0", "MODULE", "settings.purchasing", min_val=Decimal("0"), max_val=Decimal("100"), widget="DecimalInput", deps=("goods_receipts",)),
            _s("pur.require_grn_for_bill", 10, "Require GRN Before Supplier Bill", "Enforce physical goods receipt before posting vendor invoice.", "BOOL", True, "MODULE", "settings.purchasing", widget="Toggle", deps=("goods_receipts",)),

            # #11 Suppliers
            _s("sup.default_payment_terms_days", 11, "Default Supplier Credit Terms (Days)", "Default vendor payment terms for new suppliers.", "INT", 0, "MODULE", "settings.purchasing", min_val=0, max_val=180, widget="SpinBox", audit="No", deps=("suppliers",)),

            # #12 Customers & Credit
            _s("cust.default_credit_limit_paisa", 12, "Default Customer Credit Limit (Paisa)", "Default khata credit limit for new named customers.", "MONEY_PAISA", 0, "MODULE", "settings.customers", preview="Ledger Sample", widget="MoneyInput", deps=("customers",), audit="Mandatory"),
            _s("cust.block_overdue_credit_sales", 12, "Block Overdue Credit Sales", "Prevent new credit sales when customer has overdue balance.", "BOOL", True, "MODULE", "settings.customers", preview="Ledger Sample", widget="Toggle", deps=("customers",), audit="Mandatory"),
            _s("cust.allow_walkin_credit", 12, "Allow Walk-In Customer Credit", "Permits customer credit tender for Walk-In Customer (normally disabled).", "BOOL", False, "MODULE", "settings.customers", preview="Ledger Sample", widget="Toggle", deps=("customers",), audit="Mandatory"),

            # #13 Payments & Tenders
            _s("pay.require_ref_for_bank_wallet", 13, "Require Reference for Bank/Wallet", "Enforce transaction reference entry on non-cash tenders.", "BOOL", True, "MODULE", "settings.payments", preview="Checkout Demo", widget="Toggle", deps=("payment_methods",)),
            _s("pay.tender_order", 13, "Tender Button Order", "Ordered JSON list of payment method codes shown at checkout.", "JSON", ["CASH", "BANK_TRANSFER", "MANUAL_CARD", "MOBILE_WALLET", "STORE_CREDIT", "CUSTOMER_CREDIT"], "MODULE", "settings.payments", preview="Checkout Demo", deps=("payment_methods",)),

            # #14 Returns & Exchanges
            _s("ret.max_return_window_days", 14, "Max Return Window (Days)", "Maximum days after sale allowed for cashier returns.", "INT", 7, "MODULE", "settings.returns", preview="Return Screen", min_val=0, max_val=365, widget="SpinBox", deps=("sale_returns",), audit="Mandatory"),
            _s("ret.allow_cut_fabric_return", 14, "Allow Cut-Fabric Returns Without Manager", "Whether thaan cut fabric can be returned without Manager PIN.", "BOOL", False, "MODULE", "settings.returns", preview="Return Screen", widget="Toggle", deps=("sale_returns",), audit="Mandatory"),
            _s("ret.manager_approve_above_paisa", 14, "Manager Return Approval Threshold", "Refund value above which Manager PIN is mandatory (0 = always/as configured).", "MONEY_PAISA", 0, "MODULE", "settings.returns", preview="Return Screen", widget="MoneyInput", deps=("sale_returns",), audit="Mandatory"),

            # #15 Delivery & Dispatch
            _s("deliv.enable_dispatch_tracking", 15, "Enable Delivery & COD Tracking", "Enables dispatch board and parcel COD lifecycle.", "BOOL", True, "MODULE", "settings.orders", preview="Dispatch Board", widget="Toggle", deps=("deliveries",)),
            _s("deliv.default_courier", 15, "Default Courier / Rider", "Pre-selected courier name on new dispatches.", "STR", "", "MODULE", "settings.orders", preview="Dispatch Board", deps=("deliveries",)),

            # #16 Stitching & Tailoring
            _s("stch.require_measurement_profile", 16, "Require Measurement Profile on Stitching Job", "Requires attaching a customer measurement template before confirming job.", "BOOL", False, "MODULE", "settings.orders", preview="Job Slip", widget="Toggle", deps=("stitching_orders",)),
            _s("stch.default_labour_variant", 16, "Default Stitching Labour Variant ID", "Optional default service variant ID for tailoring labour.", "JSON", None, "MODULE", "settings.orders", preview="Job Slip", deps=("stitching_orders",)),

            # #17 Cash & Shifts
            _s("cash.variance_tolerance_paisa", 17, "Shift Cash Variance Tolerance (Paisa)", "Variance magnitude allowed before requiring manager PIN & explanation.", "MONEY_PAISA", 10000, "MODULE", "settings.cash", preview="Shift Panel", widget="MoneyInput", deps=("cash_sessions",), audit="Mandatory"),
            _s("cash.opening_float_default_paisa", 17, "Default Opening Float (Paisa)", "Suggested opening drawer float when starting a shift.", "MONEY_PAISA", 0, "MODULE", "settings.cash", preview="Shift Panel", widget="MoneyInput", deps=("cash_sessions",)),
            _s("cash.deny_close_with_variance_unapproved", 17, "Deny Shift Close Without Variance Approval", "Block closing shift with unapproved out-of-tolerance cash variance.", "BOOL", True, "MODULE", "settings.cash", preview="Shift Panel", widget="Toggle", deps=("cash_sessions",), audit="Mandatory"),

            # #18 Expenses
            _s("exp.allow_negative_drawer", 18, "Allow Negative Drawer on Expense/Payout", "Block cash drawer expenses/payouts exceeding expected drawer cash.", "BOOL", False, "MODULE", "settings.cash", widget="Toggle", deps=("expenses",), audit="Mandatory"),
            _s("exp.manager_approval_above_paisa", 18, "Expense Approval Threshold (Paisa)", "Expense amount requiring Manager PIN (0 = no PIN threshold).", "MONEY_PAISA", 0, "MODULE", "settings.cash", widget="MoneyInput", deps=("expenses",), audit="Mandatory"),

            # #19 Reports & Exports
            _s("reports.hide_profit_by_default", 19, "Hide Profit Metrics by Default", "Mask gross/net profit cards unless role holds reports.view_profit.", "BOOL", True, "GLOBAL", "settings.reports", preview="Report Sample", widget="Toggle", audit="No", deps=("reports.view_profit",)),
            _s("reports.export_row_limit", 19, "Report Export Row Limit", "Maximum rows exported to XLSX/CSV/PDF in a single report run.", "INT", 100000, "GLOBAL", "settings.reports", preview="Report Sample", min_val=100, max_val=1000000, widget="SpinBox", audit="No"),

            # #20 Users & Authentication
            _s("sec.idle_lock_minutes", 20, "Idle Auto-Lock Timeout (Minutes)", "Minutes of inactivity before locking POS screen (0 disables).", "INT", 10, "GLOBAL", "settings.security", preview="Lock Screen", min_val=0, max_val=120, widget="SpinBox", deps=("auth_service",), audit="Mandatory"),
            _s("sec.max_failed_logins", 20, "Max Failed Login Attempts", "Consecutive bad password attempts before temporary account lockout.", "INT", 5, "GLOBAL", "settings.security", preview="Lock Screen", min_val=1, max_val=20, widget="SpinBox", deps=("auth_service",), audit="Mandatory"),
            _s("sec.pin_min_length", 20, "Minimum Manager Override PIN Length", "Minimum required digits for manager PINs.", "INT", 4, "GLOBAL", "settings.security", preview="Lock Screen", min_val=4, max_val=8, widget="SpinBox", deps=("auth_service",), audit="Mandatory"),
            _s("sec.session_timeout_minutes", 20, "Absolute Session Timeout (Minutes)", "Maximum login duration before re-authentication (0 = off).", "INT", 0, "GLOBAL", "settings.security", preview="Lock Screen", min_val=0, max_val=1440, widget="SpinBox", deps=("auth_service",), audit="Mandatory"),

            # #21 Audit Trail
            _s("audit.log_price_overrides", 21, "Log All POS Price Overrides", "Locked ON: every POS price override is recorded in audit_log.", "BOOL", True, "GLOBAL", "settings.security", preview="Audit Viewer", widget="Toggle", locked=True, read_only=True, deps=("audit_log",), audit="Mandatory"),
            _s("audit.retention_days", 21, "Audit Retention Period (Days)", "Minimum retention days for audit archive policies.", "INT", 3650, "GLOBAL", "settings.security", preview="Audit Viewer", min_val=365, max_val=36500, widget="SpinBox", deps=("audit_log",), audit="Mandatory"),

            # #22 Backup & Restore
            _s("bak.retention_count", 22, "Backup Retention Count", "Number of recent snapshots retained before automatic pruning.", "INT", 30, "GLOBAL", "settings.data", preview="Backup Panel", min_val=1, max_val=365, widget="SpinBox", deps=("backup_history",), audit="Mandatory"),
            _s("bak.usb_mirror_drive", 22, "USB Mirror Backup Path", "Optional external USB drive/folder for secondary backup mirror.", "STR", "", "GLOBAL", "settings.data", preview="Backup Panel", widget="FolderPicker", validator=_validate_usb_drive, deps=("backup_history",), audit="Mandatory"),
            _s("bak.auto_backup_hour", 22, "Scheduled Daily Backup Hour (0-23, -1=Off)", "Hour of day for automatic scheduled backup (-1 disables hourly schedule).", "INT", -1, "GLOBAL", "settings.data", preview="Backup Panel", min_val=-1, max_val=23, widget="SpinBox", deps=("backup_history",), audit="Mandatory"),
            _s("bak.pre_migration_required", 22, "Require Pre-Migration Backup", "Mandatory WAL snapshot before running schema upgrades.", "BOOL", True, "GLOBAL", "settings.data", preview="Backup Panel", widget="Toggle", deps=("backup_history",), audit="Mandatory"),

            # #23 Database Maintenance
            _s("db.integrity_check_on_start", 23, "Run Quick Integrity Check at Startup", "Verify SQLite integrity on application launch.", "BOOL", True, "GLOBAL", "settings.data", effect="Next start", restart="Yes", preview="Maintenance Panel", widget="Toggle", deps=("SCR-30",), audit="Mandatory"),
            _s("db.auto_vacuum_monthly", 23, "Monthly Scheduled Database Compact", "Run safe backup + VACUUM maintenance monthly.", "BOOL", False, "GLOBAL", "settings.data", effect="Next start", restart="Yes", preview="Maintenance Panel", widget="Toggle", deps=("SCR-30",), audit="Mandatory"),

            # #24 Import/Export
            _s("imp.duplicate_sku_policy", 24, "Import Duplicate SKU Policy", "Action when an imported SKU/name matches an existing item.", "STR", "SKIP_AND_REPORT", "MODULE", "settings.data", preview="Import Dry-Run", widget="Dropdown", choices=("SKIP_AND_REPORT", "UPDATE_EXISTING", "UPDATE_FAIL")),
            _s("imp.create_missing_parents", 24, "Auto-Create Missing Categories/Parents", "Allow import wizard to create genuinely new subcategories/parents.", "BOOL", True, "MODULE", "settings.data", preview="Import Dry-Run", widget="Toggle"),
            _s("exp.csv_encoding", 24, "CSV Export Encoding", "UTF-8-SIG preserves Urdu text in Microsoft Excel.", "STR", "UTF-8-SIG", "MODULE", "settings.data", preview="Import Dry-Run", widget="Dropdown", choices=("UTF-8-SIG", "UTF-8")),
            _s("exp.export_folder", 24, "Default Export Folder", "Preferred directory for PDF/XLSX/CSV exports (blank = AppData exports).", "STR", "", "MODULE", "settings.data", preview="Import Dry-Run", widget="FolderPicker"),

            # #25 Printing, Barcodes & Templates (WORKSTATION scope)
            _s("print.open_drawer_on_cash_sale", 25, "Open Cash Drawer on Cash Sale", "Send RJ11 drawer kick pulse when cash payment posts (if hardware enabled).", "BOOL", False, "WORKSTATION", "settings.printing", preview="Test Print", backup="Exportable", widget="Toggle", deps=("printer_profiles",)),
            _s("print.preview_before_print", 25, "Show Print Preview Before Printing", "Open true engine-parity preview dialog before physical dispatch.", "BOOL", True, "WORKSTATION", "settings.printing", preview="Test Print", backup="Exportable", widget="Toggle", deps=("printer_profiles",)),
            _s("print.label_show_price", 25, "Show Selling Price on Barcode Labels", "Print whole-PKR retail price on barcode stickers.", "BOOL", False, "WORKSTATION", "settings.printing", preview="Test Print", backup="Exportable", widget="Toggle", deps=("printer_profiles",)),
            _s("print.barcode_pad_digits", 25, "Barcode Code-128 Zero-Pad Digits (0-13)", "Zero-pad display digits for barcode symbology only (stored SKU remains bare integer).", "INT", 0, "WORKSTATION", "settings.printing", preview="Test Print", backup="Exportable", min_val=0, max_val=13, widget="SpinBox", deps=("printer_profiles",)),
            _s("tpl.logo_max_dots", 25, "Receipt Logo Max Width (Dots)", "Maximum horizontal dots for thermal raster logo clamping.", "INT", 384, "WORKSTATION", "settings.printing", preview="Test Print", backup="Exportable", min_val=64, max_val=832, widget="SpinBox", deps=("printer_profiles",)),
            _s("tpl.receipt_footer", 25, "Receipt Footer Message", "Custom footer/thank-you text printed at bottom of receipts.", "STR", "Thank you for shopping with us!", "WORKSTATION", "settings.printing", preview="Test Print", backup="Exportable"),

            # #26 Dashboard & KPIs (USER scope)
            _s("dashboard.refresh_seconds", 26, "Dashboard Auto-Refresh (Seconds)", "Interval for automatic live SQL KPI refresh.", "INT", 60, "USER", None, preview="Dashboard", min_val=15, max_val=600, widget="SpinBox", backup="No", audit="No", deps=("SCR-01",)),

            # #27 Advance Orders & Bookings
            _s("orders.reserve_stock_default", 27, "Soft-Reserve Stock on New Advance Orders", "Default state of Reserve Stock toggle when booking orders.", "BOOL", False, "MODULE", "settings.orders", preview="Order Form", widget="Toggle", deps=("sales_orders",)),
            _s("orders.deposit_required_pct", 27, "Suggested Advance Deposit %", "Minimum suggested advance deposit percentage for bridal bookings.", "DECIMAL", "0.0", "MODULE", "settings.orders", preview="Order Form", min_val=Decimal("0"), max_val=Decimal("100"), widget="DecimalInput", deps=("sales_orders",)),

            # #28 Loyalty Program
            _s("loyalty.points_per_paisa", 28, "Loyalty Points Per Paisa", "Accrual rate per paisa spent (0 disables loyalty accrual).", "DECIMAL", "0", "MODULE", "settings.pricing", effect="Next sale", preview="Cart Demo", min_val=Decimal("0"), max_val=Decimal("10"), widget="DecimalInput", deps=("loyalty_ledger",)),
            _s("loyalty.redeem_rate", 28, "Loyalty Point Redemption Value (Paisa)", "Value in paisa per redeemed point (0 disables).", "DECIMAL", "0", "MODULE", "settings.pricing", effect="Next sale", preview="Cart Demo", min_val=Decimal("0"), max_val=Decimal("10000"), widget="DecimalInput", deps=("loyalty_ledger",)),

            # #29 Stocktake
            _s("count.blind_default", 29, "Blind Stocktake Mode by Default", "Hide expected system quantities during physical counting.", "BOOL", True, "MODULE", "settings.inventory", preview="Count Panel", widget="Toggle", deps=("stock_counts",)),
            _s("count.require_approval", 29, "Require Manager Approval for Variance Post", "Require inventory.approve_count before posting stocktake adjustments.", "BOOL", True, "MODULE", "settings.inventory", preview="Count Panel", widget="Toggle", deps=("stock_counts",)),

            # #30 UI & Appearance (USER scope)
            _s("ui.theme", 30, "Application Theme", "Light or Dark theme per user.", "STR", "LIGHT", "USER", None, widget="Dropdown", choices=("LIGHT", "DARK"), backup="Yes", audit="No"),
            _s("ui.font_scale_pct", 30, "UI Font Scale %", "Interface font scaling between 90% and 130%.", "INT", 100, "USER", None, min_val=90, max_val=130, widget="SpinBox", backup="Yes", audit="No"),
            _s("ui.auto_select_numeric_inputs", 30, "Auto-Select Numeric Inputs on Focus", "Selects full quantity/price/discount value on focus for instant overwrite.", "BOOL", True, "USER", None, widget="Toggle", backup="Yes", audit="No"),
            _s("ui.compact_table_rows", 30, "Compact Table Rows", "Reduces vertical row padding for 1366x768 screens.", "BOOL", False, "USER", None, widget="Toggle", backup="Yes", audit="No"),

            # #31 Language & Regional
            _s("reg.ui_language", 31, "UI Language", "Interface locale.", "STR", "en_PK", "GLOBAL", "settings.regional", restart="Language only", widget="Dropdown", choices=("en_PK", "ur_PK")),
            _s("reg.currency_symbol", 31, "Currency Symbol", "Currency symbol rendered on screen and printouts.", "STR", "Rs.", "GLOBAL", "settings.regional", validator=_validate_non_empty),
            _s("reg.currency_decimals", 31, "Display Currency Decimals (0 or 2)", "0 = Whole PKR display (default for Pakistani counter speed).", "INT", 0, "GLOBAL", "settings.regional", widget="Dropdown", choices=(0, 2), validator=_validate_currency_decimals),
            _s("reg.date_format", 31, "Date Format", "Standard display date format.", "STR", "DD-MM-YYYY", "GLOBAL", "settings.regional", widget="Dropdown", choices=("DD-MM-YYYY", "YYYY-MM-DD")),
            _s("reg.timezone", 31, "Timezone", "Store timezone identifier.", "STR", "Asia/Karachi", "GLOBAL", "settings.regional", validator=_validate_non_empty),

            # #32 Keyboard Shortcuts (USER scope)
            _s("keys.focus_search", 32, "Shortcut: Focus Barcode / Search", "Focuses POS barcode/search input from any stage.", "STR", "Ctrl+F", "USER", None, widget="ShortcutEditor", validator=_validate_shortcut, audit="No"),
            _s("keys.select_customer", 32, "Shortcut: Select Customer", "Opens customer lookup selector on POS.", "STR", "F4", "USER", None, widget="ShortcutEditor", validator=_validate_shortcut, audit="No"),
            _s("keys.hold_sale", 32, "Shortcut: Hold / Park Sale", "Parks the active cart into held_sales.", "STR", "F6", "USER", None, widget="ShortcutEditor", validator=_validate_shortcut, audit="No"),
            _s("keys.resume_sale", 32, "Shortcut: Resume Held Sale", "Opens held sales resume picker.", "STR", "F7", "USER", None, widget="ShortcutEditor", validator=_validate_shortcut, audit="No"),
            _s("keys.checkout", 32, "Shortcut: Checkout / Complete Sale", "Opens Total Bill Checkout dialog.", "STR", "F8", "USER", None, widget="ShortcutEditor", validator=_validate_shortcut, audit="No"),

            # #33 Workstation & Hardware (WORKSTATION scope)
            _s("hw.workstation_name", 33, "Workstation / Counter Name", "Display label for this physical POS counter.", "STR", "Counter-1", "WORKSTATION", "settings.hardware", validator=_validate_non_empty),
            _s("hw.scanner_suffix_key", 33, "USB Scanner Suffix Key", "Trailing key emitted by HID barcode scanner.", "STR", "ENTER", "WORKSTATION", "settings.hardware", widget="Dropdown", choices=("ENTER", "TAB")),
            _s("hw.scanner_min_chars", 33, "Scanner Rapid-Keystroke Min Chars", "Minimum characters for rapid barcode scan recognition.", "INT", 4, "WORKSTATION", "settings.hardware", min_val=3, max_val=20, widget="SpinBox"),
            _s("hw.enable_cash_drawer", 33, "Enable RJ11 Cash Drawer Kick", "Hardware capability flag permitting ESC p cash drawer pulses.", "BOOL", False, "WORKSTATION", "settings.hardware", widget="Toggle"),

            # #34 Application Updates (WORKSTATION scope)
            _s("upd.check_local_package_dir", 34, "Offline Installer Folder", "Local folder scanned for signed Bedsheet_POS_Setup.exe updates.", "STR", "%USERPROFILE%\\Downloads", "WORKSTATION", "admin.updates", widget="FolderPicker"),
            _s("upd.require_backup_before_upgrade", 34, "Require Backup Before Upgrade", "Enforces WAL snapshot prior to applying newer migrations.", "BOOL", True, "WORKSTATION", "admin.updates", widget="Toggle"),
            _s("upd.current_schema_version", 34, "Current Database Schema Version", "Latest applied migration version (read-only).", "INT", 4, "WORKSTATION", "admin.updates", read_only=True, widget="ReadOnly"),

            # #35 Advanced Settings (GLOBAL scope)
            _s("adv.sqlite_busy_timeout_ms", 35, "SQLite Busy Timeout (ms)", "Lock wait timeout under concurrent readers/writers.", "INT", 5000, "GLOBAL", "admin.advanced", min_val=1000, max_val=30000, widget="SpinBox"),
            _s("adv.idempotency_ttl_hours", 35, "Checkout Idempotency TTL (Hours)", "Retention window for checkout idempotency checks.", "INT", 24, "GLOBAL", "admin.advanced", min_val=1, max_val=168, widget="SpinBox"),
            _s("adv.enable_wal_full_sync", 35, "Enable Synchronous FULL on Financial Commits", "Elevates SQLite synchronous=FULL for power-loss safety on PCs without UPS.", "BOOL", True, "GLOBAL", "admin.advanced", widget="Toggle"),

            # #36 Diagnostics & Maintenance (WORKSTATION scope)
            _s("diag.log_level", 36, "Diagnostic Log Verbosity", "Rotating log threshold level.", "STR", "INFO", "WORKSTATION", "admin.diagnostics", widget="Dropdown", choices=("INFO", "DEBUG", "WARNING")),
            _s("diag.log_retention_files", 36, "Diagnostic Log Retention Files", "Maximum rotated log files kept on disk.", "INT", 5, "WORKSTATION", "admin.diagnostics", min_val=2, max_val=20, widget="SpinBox"),
        ]
        self._defs: dict[str, SettingDefinition] = {d.key: d for d in defs}

    def get(self, key: str) -> SettingDefinition:
        if key not in self._defs:
            raise ValidationError(f"Unknown setting key: '{key}'.")
        return self._defs[key]

    def all_definitions(self) -> list[SettingDefinition]:
        return list(self._defs.values())

    def by_category(self, category_id: int) -> list[SettingDefinition]:
        return [d for d in self._defs.values() if d.category_id == category_id]

    def search(self, query: str) -> list[SettingDefinition]:
        q = query.strip().lower()
        if not q:
            return self.all_definitions()
        return [
            d
            for d in self._defs.values()
            if q in d.key.lower()
            or q in d.label.lower()
            or q in d.description.lower()
            or q in d.category_name.lower()
            or q in d.group_name.lower()
        ]

    def categories_by_group(self) -> list[tuple[str, list[tuple[int, str]]]]:
        grouped: list[tuple[str, list[tuple[int, str]]]] = []
        for group in PARENT_GROUPS:
            cats = sorted(
                [(cid, cname) for cid, (cname, gname) in CATEGORIES.items() if gname == group],
                key=lambda item: item[0],
            )
            grouped.append((group, cats))
        return grouped


class SettingsValidator:
    """Validates single setting values and cross-key constraints (ST-02, ST-09, KB-08)."""

    def __init__(self, registry: SettingsRegistry) -> None:
        self.registry = registry

    def validate_value(self, key: str, value: Any) -> Any:
        defn = self.registry.get(key)
        if defn.read_only or defn.locked:
            raise ValidationError(
                f"Setting '{key}' cannot be saved: this setting is locked or read-only."
            )

        if defn.value_type == "BOOL":
            coerced: Any = _coerce_bool(value, key)
        elif defn.value_type == "INT":
            coerced = _coerce_int(value, defn)
        elif defn.value_type == "DECIMAL":
            coerced = _coerce_decimal_str(value, defn)
        elif defn.value_type == "MONEY_PAISA":
            coerced = _coerce_money_paisa(value, defn)
        elif defn.value_type == "STR":
            coerced = _coerce_str(value, defn)
        elif defn.value_type == "JSON":
            if isinstance(value, str):
                try:
                    coerced = json.loads(value)
                except json.JSONDecodeError as exc:
                    raise ValidationError(f"Setting '{key}' cannot be saved: invalid JSON.") from exc
            else:
                coerced = value
        else:
            raise ValidationError(f"Unsupported value_type '{defn.value_type}' for '{key}'.")

        if defn.validator_fn is not None:
            coerced = defn.validator_fn(coerced)
        return coerced

    def validate_batch(
        self,
        pending_updates: dict[str, Any],
        effective_current: dict[str, Any],
        *,
        max_existing_invoice_num: int = 0,
    ) -> dict[str, Any]:
        """Validate every key plus cross-key business invariants."""
        validated: dict[str, Any] = {}
        for key, raw_val in pending_updates.items():
            validated[key] = self.validate_value(key, raw_val)

        merged = dict(effective_current)
        merged.update(validated)

        # ST-02: inv.next_number must strictly exceed max existing invoice number
        if "inv.next_number" in validated:
            next_num = int(validated["inv.next_number"])
            if next_num <= max_existing_invoice_num:
                raise ValidationError(
                    f"Setting 'inv.next_number' cannot be saved: {next_num} must be greater than existing max invoice sequence ({max_existing_invoice_num})."
                )

        # Discount hierarchy: cashier_max_pct <= max_total_discount_pct
        cashier_cap = Decimal(str(merged.get("disc.cashier_max_pct", "5.0")))
        total_cap = Decimal(str(merged.get("disc.max_total_discount_pct", "25.0")))
        if cashier_cap > total_cap:
            raise ValidationError(
                "Cashier max discount % cannot exceed absolute max total discount %."
            )

        # ST-09 / KB-08: Duplicate shortcut conflict detection
        shortcut_keys = [k for k in merged if k.startswith("keys.")]
        seen_bindings: dict[str, str] = {}
        for skey in shortcut_keys:
            binding = str(merged[skey]).strip().upper()
            if binding in seen_bindings:
                other_key = seen_bindings[binding]
                other_label = self.registry.get(other_key).label
                cur_label = self.registry.get(skey).label
                raise ValidationError(
                    f"Shortcut conflict: '{merged[skey]}' is already assigned to '{other_label}' and cannot also be bound to '{cur_label}'.",
                    details={"conflicting_keys": [other_key, skey], "binding": merged[skey]},
                )
            seen_bindings[binding] = skey

        return validated
