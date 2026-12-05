-- BEDSHEET POS v3.3 - AUTHORITATIVE SQLITE 3 SCHEMA DDL (ALL 74 TABLES: T01-T74)
-- Executed atomically inside BEGIN IMMEDIATE with PRAGMA foreign_keys = ON.

-- T01: shop_profile | Single-row store identity & regional baseline
CREATE TABLE IF NOT EXISTS shop_profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    shop_name TEXT NOT NULL CHECK (length(trim(shop_name)) > 0),
    urdu_name TEXT NOT NULL DEFAULT '',
    tagline TEXT NOT NULL DEFAULT '',
    logo_path TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    secondary_phone TEXT NOT NULL DEFAULT '',
    ntn_number TEXT NOT NULL DEFAULT '',
    strn_number TEXT NOT NULL DEFAULT '',
    currency_code TEXT NOT NULL DEFAULT 'PKR' CHECK (length(currency_code) = 3),
    currency_symbol TEXT NOT NULL DEFAULT 'Rs.',
    timezone TEXT NOT NULL DEFAULT 'Asia/Karachi',
    updated_by INTEGER NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T02: settings_values | Multi-scope typed configuration store (composite PK)
CREATE TABLE IF NOT EXISTS settings_values (
    setting_key TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('GLOBAL','MODULE','WORKSTATION','USER')),
    scope_owner_id TEXT NOT NULL DEFAULT '',
    value_json TEXT NOT NULL,
    value_type TEXT NOT NULL CHECK (value_type IN ('BOOL','INT','DECIMAL','MONEY_PAISA','STR','JSON')),
    version_int INTEGER NOT NULL DEFAULT 1 CHECK (version_int >= 1),
    updated_by INTEGER NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY (setting_key, scope, scope_owner_id),
    CHECK (
        (scope IN ('GLOBAL','MODULE') AND scope_owner_id = '')
        OR (scope IN ('WORKSTATION','USER') AND length(trim(scope_owner_id)) > 0)
    )
);
CREATE INDEX IF NOT EXISTS idx_settings_scope_owner ON settings_values(scope, scope_owner_id);

-- T03: settings_history | Immutable append-only audit trail of configuration edits
CREATE TABLE IF NOT EXISTS settings_history (
    hist_id INTEGER PRIMARY KEY AUTOINCREMENT,
    setting_key TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('GLOBAL','MODULE','WORKSTATION','USER')),
    scope_owner_id TEXT NOT NULL DEFAULT '',
    old_value_json TEXT NULL,
    new_value_json TEXT NOT NULL,
    changed_by INTEGER NULL,
    change_reason TEXT NOT NULL DEFAULT '',
    changed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_settings_hist_key ON settings_history(setting_key, changed_at);
CREATE TRIGGER IF NOT EXISTS trg_settings_history_no_update
BEFORE UPDATE ON settings_history
BEGIN
    SELECT RAISE(ABORT, 'settings_history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_settings_history_no_delete
BEFORE DELETE ON settings_history
BEGIN
    SELECT RAISE(ABORT, 'settings_history is append-only');
END;

-- T04: workstation_profiles | Local PC hardware & counter identity (Section 25.2 fix)
CREATE TABLE IF NOT EXISTS workstation_profiles (
    workstation_id TEXT PRIMARY KEY CHECK (length(trim(workstation_id)) > 0),
    machine_uuid TEXT NOT NULL UNIQUE,
    hostname TEXT NOT NULL,
    counter_name TEXT NOT NULL DEFAULT 'Counter-1',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T05: document_sequences | Atomic transactional counters
CREATE TABLE IF NOT EXISTS document_sequences (
    doc_type TEXT PRIMARY KEY,
    prefix TEXT NOT NULL DEFAULT '',
    next_val INTEGER NOT NULL CHECK (next_val >= 1),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T06: schema_migrations | Applied migration registry
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T07: backup_history | Verified WAL snapshot catalog
CREATE TABLE IF NOT EXISTS backup_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
    sha256 TEXT NOT NULL,
    app_version TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    shop_name TEXT NOT NULL DEFAULT '',
    integrity_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (integrity_status IN ('PENDING','VERIFIED','FAILED')),
    usb_mirror INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T09: users | Staff accounts (Argon2id hashes)
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE CHECK (length(trim(username)) >= 3),
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    pin_hash TEXT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    failed_login_count INTEGER NOT NULL DEFAULT 0,
    lockout_until TEXT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T08: audit_log | Append-only security & operational trail
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id INTEGER NULL REFERENCES users(id),
    approver_id INTEGER NULL REFERENCES users(id),
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    before_json TEXT NULL,
    after_json TEXT NULL,
    reason TEXT NOT NULL DEFAULT '',
    correlation_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity, entity_id, created_at);
CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

-- T10: roles | 6 built-in + custom roles
CREATE TABLE IF NOT EXISTS roles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    is_builtin INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT ''
);

-- T11: permissions | Granular action codes enforced by service layer
CREATE TABLE IF NOT EXISTS permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    area TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);

-- T12: user_roles | Many-to-many assignment between users and roles
CREATE TABLE IF NOT EXISTS user_roles (
    user_id INTEGER NOT NULL REFERENCES users(id),
    role_id INTEGER NOT NULL REFERENCES roles(id),
    PRIMARY KEY (user_id, role_id)
);

-- T13: role_permissions | Many-to-many permission grants assigned to each role
CREATE TABLE IF NOT EXISTS role_permissions (
    role_id INTEGER NOT NULL REFERENCES roles(id),
    permission_id INTEGER NOT NULL REFERENCES permissions(id),
    PRIMARY KEY (role_id, permission_id)
);

-- T14: categories | Hierarchical textile categories (max 5 levels)
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id INTEGER NULL REFERENCES categories(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    urdu_name TEXT NOT NULL DEFAULT '',
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 5),
    is_active INTEGER NOT NULL DEFAULT 1,
    UNIQUE (parent_id, name)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_categories_root_name
ON categories(name) WHERE parent_id IS NULL;

-- T15: brands | Populated only from shop-supplied data (v3.3: no invented brands)
CREATE TABLE IF NOT EXISTS brands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    is_active INTEGER NOT NULL DEFAULT 1
);

-- T16: attributes | Variant axes
CREATE TABLE IF NOT EXISTS attributes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    data_type TEXT NOT NULL DEFAULT 'TEXT' CHECK (data_type IN ('TEXT','NUMBER'))
);

-- T17: attribute_values | Normalized values per axis
CREATE TABLE IF NOT EXISTS attribute_values (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attribute_id INTEGER NOT NULL REFERENCES attributes(id),
    value TEXT NOT NULL,
    urdu_value TEXT NOT NULL DEFAULT '',
    UNIQUE (attribute_id, value)
);

-- T18: units | UoM with decimal precision rules
CREATE TABLE IF NOT EXISTS units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    is_continuous INTEGER NOT NULL DEFAULT 0,
    decimal_places INTEGER NOT NULL DEFAULT 0 CHECK (decimal_places BETWEEN 0 AND 3),
    step_milli INTEGER NOT NULL DEFAULT 1000 CHECK (step_milli > 0)
);

-- T19: unit_conversions | Explicit conversions only (global or per-product)
CREATE TABLE IF NOT EXISTS unit_conversions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_unit_id INTEGER NOT NULL REFERENCES units(id),
    to_unit_id INTEGER NOT NULL REFERENCES units(id),
    product_id INTEGER NULL,
    factor_micro INTEGER NOT NULL CHECK (factor_micro > 0),
    UNIQUE (from_unit_id, to_unit_id, product_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_unit_conv_global
ON unit_conversions(from_unit_id, to_unit_id) WHERE product_id IS NULL;

-- T20: tax_profiles | Rates in basis points
CREATE TABLE IF NOT EXISTS tax_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    tax_rate_bps INTEGER NOT NULL CHECK (tax_rate_bps BETWEEN 0 AND 10000),
    mode TEXT NOT NULL CHECK (mode IN ('INCLUSIVE','EXCLUSIVE')),
    is_active INTEGER NOT NULL DEFAULT 1
);

-- T21: products | Parent master (soft-archive only)
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    brand_id INTEGER NULL REFERENCES brands(id),
    name_en TEXT NOT NULL CHECK (length(trim(name_en)) > 0),
    name_urdu TEXT NOT NULL DEFAULT '',
    short_name TEXT NOT NULL DEFAULT '',
    item_type TEXT NOT NULL DEFAULT 'STANDARD'
        CHECK (item_type IN ('STANDARD','ROLL_FABRIC','VIRTUAL_BUNDLE','PREASSEMBLED_BUNDLE','SERVICE')),
    base_unit_id INTEGER NOT NULL REFERENCES units(id),
    tax_profile_id INTEGER NULL REFERENCES tax_profiles(id),
    track_stock INTEGER NOT NULL DEFAULT 1,
    enforce_min_price INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category_id, is_active);

-- T22: variants | Sellable SKUs; sku = global numeric code (Section 7.5)
CREATE TABLE IF NOT EXISTS variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    sku TEXT NOT NULL UNIQUE,
    attribute_signature TEXT NOT NULL DEFAULT '',
    retail_price_paisa INTEGER NOT NULL DEFAULT 0 CHECK (retail_price_paisa >= 0),
    wholesale_price_paisa INTEGER NOT NULL DEFAULT 0 CHECK (wholesale_price_paisa >= 0),
    min_price_paisa INTEGER NOT NULL DEFAULT 0 CHECK (min_price_paisa >= 0),
    wac_cost_paisa INTEGER NOT NULL DEFAULT 0 CHECK (wac_cost_paisa >= 0),
    reorder_level_milli INTEGER NOT NULL DEFAULT 0 CHECK (reorder_level_milli >= 0),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_variants_parent_signature_active
ON variants(product_id, attribute_signature) WHERE is_active = 1;
CREATE INDEX IF NOT EXISTS idx_variants_sku_active ON variants(sku) WHERE is_active = 1;

-- T23: variant_attributes | Junction
CREATE TABLE IF NOT EXISTS variant_attributes (
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    attribute_value_id INTEGER NOT NULL REFERENCES attribute_values(id),
    PRIMARY KEY (variant_id, attribute_value_id)
);

-- T24: variant_barcodes | Aliases incl. primary synced code; global uniqueness
CREATE TABLE IF NOT EXISTS variant_barcodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    barcode TEXT NOT NULL UNIQUE,
    is_primary INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'INTERNAL' CHECK (source IN ('INTERNAL','MANUFACTURER','MANUAL'))
);
CREATE INDEX IF NOT EXISTS idx_barcodes_variant ON variant_barcodes(variant_id);

-- T25: price_history | Append-only master price changes
CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    field TEXT NOT NULL CHECK (field IN ('retail','wholesale','min')),
    old_paisa INTEGER NOT NULL,
    new_paisa INTEGER NOT NULL CHECK (new_paisa >= 0),
    changed_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TRIGGER IF NOT EXISTS trg_price_history_no_update
BEFORE UPDATE ON price_history
BEGIN
    SELECT RAISE(ABORT, 'price_history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_price_history_no_delete
BEFORE DELETE ON price_history
BEGIN
    SELECT RAISE(ABORT, 'price_history is append-only');
END;

-- T26: price_lists
CREATE TABLE IF NOT EXISTS price_lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    priority INTEGER NOT NULL DEFAULT 100 CHECK (priority >= 1),
    is_active INTEGER NOT NULL DEFAULT 1
);

-- T27: price_list_items
CREATE TABLE IF NOT EXISTS price_list_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    price_list_id INTEGER NOT NULL REFERENCES price_lists(id),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    mode TEXT NOT NULL CHECK (mode IN ('FIXED','PERCENT')),
    value INTEGER NOT NULL CHECK (value >= 0),
    UNIQUE (price_list_id, variant_id)
);

-- T28: promotions | Date-bounded rules
CREATE TABLE IF NOT EXISTS promotions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('VARIANT','BRAND','CATEGORY','ALL')),
    target_id INTEGER NULL,
    discount_type TEXT NOT NULL CHECK (discount_type IN ('PCT','FIXED')),
    discount_value INTEGER NOT NULL CHECK (discount_value >= 0),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100 CHECK (priority >= 1),
    is_active INTEGER NOT NULL DEFAULT 1,
    CHECK (end_at > start_at)
);

-- T29: bundle_components | Virtual/preassembled set composition
CREATE TABLE IF NOT EXISTS bundle_components (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bundle_variant_id INTEGER NOT NULL REFERENCES variants(id),
    component_variant_id INTEGER NOT NULL REFERENCES variants(id),
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    UNIQUE (bundle_variant_id, component_variant_id)
);

-- T30: stock_locations
CREATE TABLE IF NOT EXISTS stock_locations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('SELLABLE','QUARANTINE')),
    is_active INTEGER NOT NULL DEFAULT 1
);

-- T31: fabric_rolls | Thaan roll inventory
CREATE TABLE IF NOT EXISTS fabric_rolls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    roll_code TEXT NOT NULL UNIQUE,
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    location_id INTEGER NOT NULL REFERENCES stock_locations(id),
    original_length_milli INTEGER NOT NULL CHECK (original_length_milli > 0),
    remaining_length_milli INTEGER NOT NULL CHECK (remaining_length_milli >= 0),
    unit_id INTEGER NOT NULL REFERENCES units(id),
    unit_cost_paisa INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_paisa >= 0),
    mill_lot TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','REMNANT','EXHAUSTED','DAMAGED')),
    grn_line_id INTEGER NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_rolls_variant_status ON fabric_rolls(variant_id, status);

-- T32: roll_movements | Append-only roll length ledger
CREATE TABLE IF NOT EXISTS roll_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    roll_id INTEGER NOT NULL REFERENCES fabric_rolls(id),
    delta_milli INTEGER NOT NULL CHECK (delta_milli != 0),
    remaining_after_milli INTEGER NOT NULL CHECK (remaining_after_milli >= 0),
    source_type TEXT NOT NULL,
    source_id INTEGER NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    created_by INTEGER NULL REFERENCES users(id)
);
CREATE TRIGGER IF NOT EXISTS trg_roll_moves_no_update
BEFORE UPDATE ON roll_movements
BEGIN
    SELECT RAISE(ABORT, 'roll_movements is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_roll_moves_no_delete
BEFORE DELETE ON roll_movements
BEGIN
    SELECT RAISE(ABORT, 'roll_movements is append-only');
END;

-- T33: stock_movements | Append-only master stock ledger
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    location_id INTEGER NOT NULL REFERENCES stock_locations(id),
    base_qty_in_milli INTEGER NOT NULL DEFAULT 0 CHECK (base_qty_in_milli >= 0),
    base_qty_out_milli INTEGER NOT NULL DEFAULT 0 CHECK (base_qty_out_milli >= 0),
    source_type TEXT NOT NULL,
    source_id INTEGER NULL,
    unit_cost_snapshot_paisa INTEGER NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    created_by INTEGER NULL REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_stock_moves_variant ON stock_movements(variant_id, location_id, created_at);
CREATE TRIGGER IF NOT EXISTS trg_stock_moves_no_update
BEFORE UPDATE ON stock_movements
BEGIN
    SELECT RAISE(ABORT, 'stock_movements is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_stock_moves_no_delete
BEFORE DELETE ON stock_movements
BEGIN
    SELECT RAISE(ABORT, 'stock_movements is append-only');
END;

-- T34: stock_balances | Materialized cache reconciled to T33
CREATE TABLE IF NOT EXISTS stock_balances (
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    location_id INTEGER NOT NULL REFERENCES stock_locations(id),
    on_hand_milli INTEGER NOT NULL DEFAULT 0 CHECK (on_hand_milli >= 0),
    reserved_milli INTEGER NOT NULL DEFAULT 0 CHECK (reserved_milli >= 0),
    PRIMARY KEY (variant_id, location_id)
);

-- T35: stock_counts
CREATE TABLE IF NOT EXISTS stock_counts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    count_no TEXT NOT NULL UNIQUE,
    location_id INTEGER NOT NULL REFERENCES stock_locations(id),
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','COUNTING','PENDING_APPROVAL','POSTED')),
    blind INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER NULL REFERENCES users(id),
    approved_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    posted_at TEXT NULL
);

-- T36: stock_count_lines
CREATE TABLE IF NOT EXISTS stock_count_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    count_id INTEGER NOT NULL REFERENCES stock_counts(id),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    expected_base_milli INTEGER NOT NULL DEFAULT 0,
    counted_base_milli INTEGER NULL CHECK (counted_base_milli IS NULL OR counted_base_milli >= 0),
    variance_base_milli INTEGER NULL,
    UNIQUE (count_id, variant_id)
);

-- T37: customers | Walk-In + khata accounts
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    urdu_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    alternate_phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    price_list_id INTEGER NULL REFERENCES price_lists(id),
    credit_limit_paisa INTEGER NOT NULL DEFAULT 0 CHECK (credit_limit_paisa >= 0),
    payment_terms_days INTEGER NOT NULL DEFAULT 0 CHECK (payment_terms_days >= 0),
    opening_receivable_paisa INTEGER NOT NULL DEFAULT 0 CHECK (opening_receivable_paisa >= 0),
    is_walkin INTEGER NOT NULL DEFAULT 0,
    block_overdue_credit INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers(phone);

-- T38: customer_measurements | Versioned measurement profiles
CREATE TABLE IF NOT EXISTS customer_measurements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    template_type TEXT NOT NULL CHECK (template_type IN ('CURTAIN','SOFA_COVER','LADIES_SUIT','GENTS_SUIT','CUSTOM')),
    profile_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    stitching_order_id INTEGER NULL,
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T39: loyalty_ledger | Append-only points ledger
CREATE TABLE IF NOT EXISTS loyalty_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    sale_id INTEGER NULL,
    points_delta INTEGER NOT NULL CHECK (points_delta != 0),
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TRIGGER IF NOT EXISTS trg_loyalty_no_update
BEFORE UPDATE ON loyalty_ledger
BEGIN
    SELECT RAISE(ABORT, 'loyalty_ledger is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_loyalty_no_delete
BEFORE DELETE ON loyalty_ledger
BEGIN
    SELECT RAISE(ABORT, 'loyalty_ledger is append-only');
END;

-- T40: suppliers
CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    contact_person TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    ntn_number TEXT NOT NULL DEFAULT '',
    strn_number TEXT NOT NULL DEFAULT '',
    payment_terms_days INTEGER NOT NULL DEFAULT 0 CHECK (payment_terms_days >= 0),
    opening_payable_paisa INTEGER NOT NULL DEFAULT 0 CHECK (opening_payable_paisa >= 0),
    notes TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1
);

-- T41: purchases
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    po_no TEXT NOT NULL UNIQUE,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    order_date TEXT NOT NULL,
    expected_date TEXT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','APPROVED','PARTIALLY_RECEIVED','RECEIVED','CANCELLED')),
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T42: purchase_lines
CREATE TABLE IF NOT EXISTS purchase_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    ordered_qty_milli INTEGER NOT NULL CHECK (ordered_qty_milli > 0),
    received_qty_milli INTEGER NOT NULL DEFAULT 0 CHECK (received_qty_milli >= 0),
    expected_unit_cost_paisa INTEGER NOT NULL DEFAULT 0 CHECK (expected_unit_cost_paisa >= 0),
    tax_profile_id INTEGER NULL REFERENCES tax_profiles(id)
);

-- T43: goods_receipts
CREATE TABLE IF NOT EXISTS goods_receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grn_no TEXT NOT NULL UNIQUE,
    purchase_id INTEGER NULL REFERENCES purchases(id),
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    received_date TEXT NOT NULL,
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T44: goods_receipt_lines
CREATE TABLE IF NOT EXISTS goods_receipt_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grn_id INTEGER NOT NULL REFERENCES goods_receipts(id),
    purchase_line_id INTEGER NULL REFERENCES purchase_lines(id),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    accepted_qty_milli INTEGER NOT NULL CHECK (accepted_qty_milli >= 0),
    rejected_qty_milli INTEGER NOT NULL DEFAULT 0 CHECK (rejected_qty_milli >= 0),
    unit_cost_paisa INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_paisa >= 0),
    landed_extra_paisa INTEGER NOT NULL DEFAULT 0 CHECK (landed_extra_paisa >= 0)
);

-- T45: purchase_invoices | Supplier bills (immutable once posted)
CREATE TABLE IF NOT EXISTS purchase_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pinv_no TEXT NOT NULL UNIQUE,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    supplier_bill_no TEXT NOT NULL,
    grn_id INTEGER NULL REFERENCES goods_receipts(id),
    bill_date TEXT NOT NULL,
    subtotal_paisa INTEGER NOT NULL DEFAULT 0 CHECK (subtotal_paisa >= 0),
    tax_paisa INTEGER NOT NULL DEFAULT 0 CHECK (tax_paisa >= 0),
    freight_paisa INTEGER NOT NULL DEFAULT 0 CHECK (freight_paisa >= 0),
    loading_paisa INTEGER NOT NULL DEFAULT 0 CHECK (loading_paisa >= 0),
    total_paisa INTEGER NOT NULL CHECK (total_paisa >= 0),
    paid_paisa INTEGER NOT NULL DEFAULT 0 CHECK (paid_paisa >= 0),
    status TEXT NOT NULL DEFAULT 'POSTED' CHECK (status IN ('POSTED','VOIDED')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (supplier_id, supplier_bill_no)
);

-- T46: supplier_payments
CREATE TABLE IF NOT EXISTS supplier_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pay_no TEXT NOT NULL UNIQUE,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    pay_date TEXT NOT NULL,
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    source TEXT NOT NULL CHECK (source IN ('CASH','BANK')),
    reference_no TEXT NOT NULL DEFAULT '',
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T47: purchase_returns | Debit notes (headers; lines in T69)
CREATE TABLE IF NOT EXISTS purchase_returns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pr_no TEXT NOT NULL UNIQUE,
    original_grn_id INTEGER NULL REFERENCES goods_receipts(id),
    original_pinv_id INTEGER NULL REFERENCES purchase_invoices(id),
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    return_date TEXT NOT NULL,
    settlement_mode TEXT NOT NULL CHECK (settlement_mode IN ('DEBIT_NOTE','CASH_REFUND','BANK_REFUND')),
    reason TEXT NOT NULL DEFAULT '',
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T51: cash_sessions | One OPEN per workstation (partial unique index)
CREATE TABLE IF NOT EXISTS cash_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workstation_id TEXT NOT NULL REFERENCES workstation_profiles(workstation_id),
    opened_by INTEGER NULL REFERENCES users(id),
    opened_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    opening_float_paisa INTEGER NOT NULL DEFAULT 0 CHECK (opening_float_paisa >= 0),
    expected_cash_paisa INTEGER NULL,
    counted_paisa INTEGER NULL,
    variance_paisa INTEGER NULL,
    variance_reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','CLOSED')),
    closed_at TEXT NULL,
    approved_by INTEGER NULL REFERENCES users(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_shift_per_ws
ON cash_sessions(workstation_id) WHERE status = 'OPEN';

-- T52: cash_movements | Append-only drawer ledger
CREATE TABLE IF NOT EXISTS cash_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES cash_sessions(id),
    direction TEXT NOT NULL CHECK (direction IN ('IN','OUT')),
    source_type TEXT NOT NULL,
    source_id INTEGER NULL,
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TRIGGER IF NOT EXISTS trg_cash_moves_no_update
BEFORE UPDATE ON cash_movements
BEGIN
    SELECT RAISE(ABORT, 'cash_movements is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_cash_moves_no_delete
BEFORE DELETE ON cash_movements
BEGIN
    SELECT RAISE(ABORT, 'cash_movements is append-only');
END;

-- T53: payment_methods | Tender master
CREATE TABLE IF NOT EXISTS payment_methods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    affects_cash_drawer INTEGER NOT NULL DEFAULT 0,
    requires_reference INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1
);

-- T48: sales | Immutable posted invoices
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
    customer_id INTEGER NULL REFERENCES customers(id),
    price_tier TEXT NOT NULL DEFAULT 'RETAIL' CHECK (price_tier IN ('RETAIL','WHOLESALE')),
    subtotal_paisa INTEGER NOT NULL CHECK (subtotal_paisa >= 0),
    line_disc_paisa INTEGER NOT NULL DEFAULT 0 CHECK (line_disc_paisa >= 0),
    order_disc_paisa INTEGER NOT NULL DEFAULT 0 CHECK (order_disc_paisa >= 0),
    tax_paisa INTEGER NOT NULL DEFAULT 0 CHECK (tax_paisa >= 0),
    grand_total_paisa INTEGER NOT NULL CHECK (grand_total_paisa >= 0),
    paid_paisa INTEGER NOT NULL DEFAULT 0 CHECK (paid_paisa >= 0),
    balance_paisa INTEGER NOT NULL DEFAULT 0 CHECK (balance_paisa >= 0),
    status TEXT NOT NULL DEFAULT 'POSTED' CHECK (status IN ('POSTED','VOIDED')),
    shift_id INTEGER NULL REFERENCES cash_sessions(id),
    workstation_id TEXT NULL REFERENCES workstation_profiles(workstation_id),
    cashier_id INTEGER NULL REFERENCES users(id),
    posted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_sales_posted_at ON sales(posted_at);

-- T49: sale_lines | Frozen snapshots (Section 4.2)
CREATE TABLE IF NOT EXISTS sale_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    line_no INTEGER NOT NULL CHECK (line_no >= 1),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    roll_id INTEGER NULL REFERENCES fabric_rolls(id),
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    unit_id INTEGER NOT NULL REFERENCES units(id),
    unit_rate_paisa INTEGER NOT NULL CHECK (unit_rate_paisa >= 0),
    line_disc_paisa INTEGER NOT NULL DEFAULT 0 CHECK (line_disc_paisa >= 0),
    order_disc_alloc_paisa INTEGER NOT NULL DEFAULT 0 CHECK (order_disc_alloc_paisa >= 0),
    tax_rate_snapshot_bps INTEGER NOT NULL DEFAULT 0 CHECK (tax_rate_snapshot_bps >= 0),
    tax_paisa INTEGER NOT NULL DEFAULT 0 CHECK (tax_paisa >= 0),
    line_total_paisa INTEGER NOT NULL CHECK (line_total_paisa >= 0),
    cost_snapshot_paisa INTEGER NOT NULL DEFAULT 0 CHECK (cost_snapshot_paisa >= 0),
    price_override INTEGER NOT NULL DEFAULT 0,
    UNIQUE (sale_id, line_no)
);

-- T50: sale_payments | Multi-tender splits
CREATE TABLE IF NOT EXISTS sale_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    payment_method_id INTEGER NOT NULL REFERENCES payment_methods(id),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    reference_no TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T54: held_sales | Parked carts (CartState serialization)
CREATE TABLE IF NOT EXISTS held_sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hold_no TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',
    cart_json TEXT NOT NULL,
    customer_id INTEGER NULL REFERENCES customers(id),
    workstation_id TEXT NULL REFERENCES workstation_profiles(workstation_id),
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    expires_at TEXT NULL
);

-- T55: quotations
CREATE TABLE IF NOT EXISTS quotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_no TEXT NOT NULL UNIQUE,
    customer_id INTEGER NULL REFERENCES customers(id),
    valid_until TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','CONVERTED','EXPIRED','CANCELLED')),
    converted_sale_id INTEGER NULL REFERENCES sales(id),
    terms_note TEXT NOT NULL DEFAULT '',
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T56: quotation_lines
CREATE TABLE IF NOT EXISTS quotation_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quotation_id INTEGER NOT NULL REFERENCES quotations(id),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    unit_id INTEGER NOT NULL REFERENCES units(id),
    proposed_rate_paisa INTEGER NOT NULL CHECK (proposed_rate_paisa >= 0),
    discount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (discount_paisa >= 0)
);

-- T57: sales_orders | Advance sales orders
CREATE TABLE IF NOT EXISTS sales_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    promised_date TEXT NULL,
    reserve_stock INTEGER NOT NULL DEFAULT 0,
    deposit_paisa INTEGER NOT NULL DEFAULT 0 CHECK (deposit_paisa >= 0),
    status TEXT NOT NULL DEFAULT 'BOOKED' CHECK (status IN ('BOOKED','COMPLETED','CANCELLED')),
    converted_sale_id INTEGER NULL REFERENCES sales(id),
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T58: sales_order_lines
CREATE TABLE IF NOT EXISTS sales_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES sales_orders(id),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    agreed_rate_paisa INTEGER NOT NULL CHECK (agreed_rate_paisa >= 0)
);

-- T59: stitching_orders | Tailoring work orders
CREATE TABLE IF NOT EXISTS stitching_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_no TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    measurement_profile_id INTEGER NULL REFERENCES customer_measurements(id),
    tailor_user_id INTEGER NULL REFERENCES users(id),
    due_date TEXT NULL,
    status TEXT NOT NULL DEFAULT 'INQUIRY' CHECK (status IN ('INQUIRY','CONFIRMED','IN_PROGRESS','READY','DELIVERED','CANCELLED')),
    labour_charge_paisa INTEGER NOT NULL DEFAULT 0 CHECK (labour_charge_paisa >= 0),
    advance_paid_paisa INTEGER NOT NULL DEFAULT 0 CHECK (advance_paid_paisa >= 0),
    converted_sale_id INTEGER NULL REFERENCES sales(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T60: stitching_order_lines
CREATE TABLE IF NOT EXISTS stitching_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES stitching_orders(id),
    line_kind TEXT NOT NULL CHECK (line_kind IN ('FABRIC_ISSUED','LABOUR','CHARGE')),
    variant_id INTEGER NULL REFERENCES variants(id),
    qty_milli INTEGER NOT NULL DEFAULT 0 CHECK (qty_milli >= 0),
    rate_paisa INTEGER NOT NULL DEFAULT 0 CHECK (rate_paisa >= 0)
);

-- T61: deliveries | Dispatch & COD
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_no TEXT NOT NULL UNIQUE,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    recipient_name TEXT NOT NULL DEFAULT '',
    recipient_phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    courier TEXT NOT NULL DEFAULT '',
    tracking_ref TEXT NOT NULL DEFAULT '',
    cod_amount_paisa INTEGER NOT NULL DEFAULT 0 CHECK (cod_amount_paisa >= 0),
    cod_reconciled INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','DISPATCHED','DELIVERED','FAILED','RETURNED'))
);

-- T62: delivery_events
CREATE TABLE IF NOT EXISTS delivery_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id INTEGER NOT NULL REFERENCES deliveries(id),
    event_type TEXT NOT NULL,
    event_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    note TEXT NOT NULL DEFAULT '',
    actor_id INTEGER NULL REFERENCES users(id)
);

-- T63: sale_returns
CREATE TABLE IF NOT EXISTS sale_returns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    return_no TEXT NOT NULL UNIQUE,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    return_date TEXT NOT NULL,
    settlement_mode TEXT NOT NULL CHECK (settlement_mode IN ('CASH_REFUND','ORIGINAL_MODE','STORE_CREDIT','EXCHANGE')),
    manager_approved_by INTEGER NULL REFERENCES users(id),
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T64: return_lines
CREATE TABLE IF NOT EXISTS return_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    return_id INTEGER NOT NULL REFERENCES sale_returns(id),
    sale_line_id INTEGER NOT NULL REFERENCES sale_lines(id),
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    disposition TEXT NOT NULL CHECK (disposition IN ('RESTOCK','DAMAGED')),
    measured_length_milli INTEGER NULL CHECK (measured_length_milli IS NULL OR measured_length_milli > 0),
    restock_roll_id INTEGER NULL REFERENCES fabric_rolls(id)
);

-- T65: store_credits
CREATE TABLE IF NOT EXISTS store_credits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    return_id INTEGER NULL REFERENCES sale_returns(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    redeemed_paisa INTEGER NOT NULL DEFAULT 0 CHECK (redeemed_paisa >= 0),
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','REDEEMED','EXPIRED')),
    expires_at TEXT NULL
);

-- T66: customer_payments
CREATE TABLE IF NOT EXISTS customer_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_no TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    pay_date TEXT NOT NULL,
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    source TEXT NOT NULL CHECK (source IN ('CASH','BANK','WALLET')),
    reference_no TEXT NOT NULL DEFAULT '',
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T67: payment_allocations
CREATE TABLE IF NOT EXISTS payment_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_payment_id INTEGER NOT NULL REFERENCES customer_payments(id),
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0)
);

-- T68: supplier_payment_allocations
CREATE TABLE IF NOT EXISTS supplier_payment_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_payment_id INTEGER NOT NULL REFERENCES supplier_payments(id),
    purchase_invoice_id INTEGER NOT NULL REFERENCES purchase_invoices(id),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0)
);

-- T69: purchase_return_lines
CREATE TABLE IF NOT EXISTS purchase_return_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    return_id INTEGER NOT NULL REFERENCES purchase_returns(id),
    grn_line_id INTEGER NULL REFERENCES goods_receipt_lines(id),
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    qty_milli INTEGER NOT NULL CHECK (qty_milli > 0),
    unit_cost_paisa INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_paisa >= 0),
    roll_id INTEGER NULL REFERENCES fabric_rolls(id)
);

-- T71: expense_categories
CREATE TABLE IF NOT EXISTS expense_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    is_active INTEGER NOT NULL DEFAULT 1
);

-- T70: expenses
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_no TEXT NOT NULL UNIQUE,
    expense_date TEXT NOT NULL,
    category_id INTEGER NOT NULL REFERENCES expense_categories(id),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    source TEXT NOT NULL CHECK (source IN ('CASH','BANK')),
    reference_no TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- T72: printer_profiles | Per-workstation printing configuration (SCR-28 v3.3)
CREATE TABLE IF NOT EXISTS printer_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workstation_id TEXT NOT NULL REFERENCES workstation_profiles(workstation_id),
    profile_name TEXT NOT NULL,
    connection_type TEXT NOT NULL CHECK (connection_type IN ('USB','LAN','WIFI','BLUETOOTH_COM','SHARED','FILE_PDF')),
    windows_queue TEXT NOT NULL DEFAULT '',
    layer TEXT NOT NULL CHECK (layer IN ('DRIVER','ESCPOS','ZPL','PDF')),
    paper_preset TEXT NOT NULL DEFAULT 'ROLL_80MM',
    paper_width_mm REAL NOT NULL DEFAULT 80.0 CHECK (paper_width_mm > 0),
    paper_height_mm REAL,
    printable_width_mm REAL NOT NULL DEFAULT 72.0 CHECK (printable_width_mm > 0),
    dpi INTEGER NOT NULL DEFAULT 203 CHECK (dpi > 0),
    margin_top_mm REAL NOT NULL DEFAULT 0,
    margin_right_mm REAL NOT NULL DEFAULT 0,
    margin_bottom_mm REAL NOT NULL DEFAULT 0,
    margin_left_mm REAL NOT NULL DEFAULT 0,
    orientation TEXT NOT NULL DEFAULT 'PORTRAIT' CHECK (orientation IN ('PORTRAIT','LANDSCAPE')),
    scaling_pct INTEGER NOT NULL DEFAULT 100 CHECK (scaling_pct BETWEEN 50 AND 200),
    copies INTEGER NOT NULL DEFAULT 1 CHECK (copies BETWEEN 1 AND 9),
    colour_mode TEXT NOT NULL DEFAULT 'MONOCHROME' CHECK (colour_mode IN ('MONOCHROME','COLOUR')),
    logo_max_dots INTEGER NOT NULL DEFAULT 384 CHECK (logo_max_dots > 0),
    logo_alignment TEXT NOT NULL DEFAULT 'CENTER' CHECK (logo_alignment IN ('LEFT','CENTER','RIGHT')),
    font_family TEXT NOT NULL DEFAULT 'Noto Naskh Arabic',
    font_size INTEGER NOT NULL DEFAULT 12 CHECK (font_size BETWEEN 6 AND 48),
    urdu_raster INTEGER NOT NULL DEFAULT 1,
    auto_cut INTEGER NOT NULL DEFAULT 0,
    drawer_kick INTEGER NOT NULL DEFAULT 0,
    UNIQUE (workstation_id, profile_name)
);

-- T73: document_printer_map | 13-document routing matrix
CREATE TABLE IF NOT EXISTS document_printer_map (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workstation_id TEXT NOT NULL REFERENCES workstation_profiles(workstation_id),
    document_type TEXT NOT NULL CHECK (document_type IN (
        'POS_RECEIPT','FULL_INVOICE_A4A5','QUOTATION','SALES_ORDER_SLIP','STITCHING_SLIP',
        'DISPATCH_COD_SLIP','PURCHASE_ORDER','GOODS_RECEIPT','BARCODE_LABEL',
        'CUSTOMER_STATEMENT','SUPPLIER_STATEMENT','SHIFT_SUMMARY','REPORT'
    )),
    printer_profile_id INTEGER NOT NULL REFERENCES printer_profiles(id),
    template_id TEXT NOT NULL DEFAULT 'default',
    UNIQUE (workstation_id, document_type)
);

-- T74: print_jobs | Async print lineage with safe retry
CREATE TABLE IF NOT EXISTS print_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_type TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_id INTEGER NOT NULL,
    printer_profile_id INTEGER NULL REFERENCES printer_profiles(id),
    status TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED','SENT','PRINTED','FAILED')),
    parent_job_id INTEGER NULL REFERENCES print_jobs(id),
    attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts >= 1),
    error_code TEXT NULL,
    correlation_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    completed_at TEXT NULL
);
CREATE INDEX IF NOT EXISTS idx_print_jobs_status ON print_jobs(status, created_at);
