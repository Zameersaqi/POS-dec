-- BEDSHEET POS v3.3 - SEED DEFAULT SHOP PROFILE, DOCUMENT SEQUENCES & 36-CATEGORY SETTINGS DEFAULTS

-- Single-row shop_profile baseline (updated during First-Run Setup Wizard)
INSERT OR IGNORE INTO shop_profile (
    id, shop_name, urdu_name, tagline, currency_code, currency_symbol, timezone
) VALUES (
    1, 'Bedsheet POS Store', '', '', 'PKR', 'Rs.', 'Asia/Karachi'
);

-- Transactional document sequences (T05)
INSERT OR IGNORE INTO document_sequences (doc_type, prefix, next_val) VALUES
    ('INVOICE', 'INV-', 1001),
    ('QUOTE', 'QT-', 1001),
    ('PO', 'PO-', 1001),
    ('GRN', 'GRN-', 1001),
    ('PINV', 'PINV-', 1001),
    ('PR', 'PR-', 1001),
    ('RET', 'RET-', 1001),
    ('SHIFT', 'SHF-', 1001),
    ('ROLL', 'RL-', 1001),
    ('DELIV', 'DEL-', 1001),
    ('STCH', 'STCH-', 1001),
    ('ORDER', 'SO-', 1001),
    ('HOLD', 'HLD-', 1001),
    ('RCP', 'RCP-', 1001),
    ('SPAY', 'SPAY-', 1001),
    ('EXP', 'EXP-', 1001),
    ('COUNT', 'ST-', 1001);

-- Authoritative GLOBAL and MODULE baseline settings (T02) across all 36 categories
INSERT OR IGNORE INTO settings_values (setting_key, scope, scope_owner_id, value_json, value_type) VALUES
    -- #01 General & Shop Profile
    ('shop.name', 'MODULE', '', '"Bedsheet POS Store"', 'STR'),
    ('shop.urdu_name', 'MODULE', '', '""', 'STR'),
    ('shop.logo_path', 'MODULE', '', '""', 'STR'),
    ('shop.tagline', 'MODULE', '', '""', 'STR'),
    ('shop.return_policy', 'MODULE', '', '"Items in original condition may be returned or exchanged within 7 days with invoice."', 'STR'),
    ('shop.setup_completed', 'GLOBAL', '', 'false', 'BOOL'),

    -- #02 Sales & POS (v3.3 enter_chain_mode default = PRICE_DISC_BILL)
    ('pos.hold_expiry_hours', 'MODULE', '', '72', 'INT'),
    ('pos.default_price_tier', 'MODULE', '', '"RETAIL"', 'STR'),
    ('pos.enter_chain_mode', 'MODULE', '', '"PRICE_DISC_BILL"', 'STR'),
    ('pos.duplicate_scan_increment', 'MODULE', '', '"INCREMENT_QTY"', 'STR'),
    ('pos.enter_chain_include_qty_disc', 'MODULE', '', 'false', 'BOOL'),

    -- #03 Invoices & Quotations
    ('inv.prefix', 'MODULE', '', '"INV-"', 'STR'),
    ('inv.next_number', 'MODULE', '', '1001', 'INT'),
    ('quote.prefix', 'MODULE', '', '"QT-"', 'STR'),
    ('quote.validity_days', 'MODULE', '', '15', 'INT'),
    ('inv.show_tax_breakdown', 'MODULE', '', 'true', 'BOOL'),

    -- #04 Products & Variants
    ('prod.auto_generate_sku', 'MODULE', '', 'true', 'BOOL'),
    ('prod.code_sequence_mode', 'MODULE', '', '"SINGLE_GLOBAL_NUMERIC"', 'STR'),
    ('prod.code_sequence_start', 'MODULE', '', '1001', 'INT'),
    ('prod.sync_barcode_to_code', 'MODULE', '', 'true', 'BOOL'),
    ('prod.enforce_min_price', 'MODULE', '', 'true', 'BOOL'),

    -- #05 Pricing & Discounts
    ('disc.cashier_max_pct', 'MODULE', '', '"5.0"', 'DECIMAL'),
    ('disc.max_total_discount_pct', 'MODULE', '', '"25.0"', 'DECIMAL'),
    ('disc.require_reason_above_paisa', 'MODULE', '', '500000', 'MONEY_PAISA'),

    -- #06 Tax
    ('tax.default_profile_id', 'GLOBAL', '', '1', 'INT'),
    ('tax.inclusive_display', 'GLOBAL', '', 'false', 'BOOL'),

    -- #07 Promotions & Offers
    ('promo.enable_auto_rules', 'MODULE', '', 'true', 'BOOL'),

    -- #08 Inventory & Stock
    ('pos.allow_negative_stock', 'MODULE', '', 'false', 'BOOL'),
    ('inv.low_stock_threshold_default', 'MODULE', '', '5', 'INT'),
    ('inv.quarantine_location', 'MODULE', '', '2', 'INT'),

    -- #09 Fabric Rolls (Thaan)
    ('roll.remnant_threshold_mtr', 'MODULE', '', '"1.500"', 'DECIMAL'),
    ('roll.allocation_strategy', 'MODULE', '', '"FIFO_SUGGEST"', 'STR'),
    ('uom.gaz_to_meter_factor', 'GLOBAL', '', '"0.9144"', 'DECIMAL'),

    -- #10 Purchasing
    ('po.over_receipt_tolerance_pct', 'MODULE', '', '"0.0"', 'DECIMAL'),
    ('pur.require_grn_for_bill', 'MODULE', '', 'true', 'BOOL'),

    -- #11 Suppliers
    ('sup.default_payment_terms_days', 'MODULE', '', '0', 'INT'),

    -- #12 Customers & Credit
    ('cust.default_credit_limit_paisa', 'MODULE', '', '0', 'MONEY_PAISA'),
    ('cust.block_overdue_credit_sales', 'MODULE', '', 'true', 'BOOL'),
    ('cust.allow_walkin_credit', 'MODULE', '', 'false', 'BOOL'),

    -- #13 Payments & Tenders
    ('pay.require_ref_for_bank_wallet', 'MODULE', '', 'true', 'BOOL'),
    ('pay.tender_order', 'MODULE', '', '["CASH","BANK_TRANSFER","MANUAL_CARD","MOBILE_WALLET","STORE_CREDIT","CUSTOMER_CREDIT"]', 'JSON'),

    -- #14 Returns & Exchanges
    ('ret.max_return_window_days', 'MODULE', '', '7', 'INT'),
    ('ret.allow_cut_fabric_return', 'MODULE', '', 'false', 'BOOL'),
    ('ret.manager_approve_above_paisa', 'MODULE', '', '0', 'MONEY_PAISA'),

    -- #15 Delivery & Dispatch
    ('deliv.enable_dispatch_tracking', 'MODULE', '', 'true', 'BOOL'),
    ('deliv.default_courier', 'MODULE', '', '""', 'STR'),

    -- #16 Stitching & Tailoring
    ('stch.require_measurement_profile', 'MODULE', '', 'false', 'BOOL'),
    ('stch.default_labour_variant', 'MODULE', '', 'null', 'JSON'),

    -- #17 Cash & Shifts
    ('cash.variance_tolerance_paisa', 'MODULE', '', '10000', 'MONEY_PAISA'),
    ('cash.opening_float_default_paisa', 'MODULE', '', '0', 'MONEY_PAISA'),
    ('cash.deny_close_with_variance_unapproved', 'MODULE', '', 'true', 'BOOL'),

    -- #18 Expenses
    ('exp.allow_negative_drawer', 'MODULE', '', 'false', 'BOOL'),
    ('exp.manager_approval_above_paisa', 'MODULE', '', '0', 'MONEY_PAISA'),

    -- #19 Reports & Exports
    ('reports.hide_profit_by_default', 'GLOBAL', '', 'true', 'BOOL'),
    ('reports.export_row_limit', 'GLOBAL', '', '100000', 'INT'),

    -- #20 Users & Authentication
    ('sec.idle_lock_minutes', 'GLOBAL', '', '10', 'INT'),
    ('sec.max_failed_logins', 'GLOBAL', '', '5', 'INT'),
    ('sec.pin_min_length', 'GLOBAL', '', '4', 'INT'),
    ('sec.session_timeout_minutes', 'GLOBAL', '', '0', 'INT'),

    -- #21 Audit Trail
    ('audit.log_price_overrides', 'GLOBAL', '', 'true', 'BOOL'),
    ('audit.retention_days', 'GLOBAL', '', '3650', 'INT'),

    -- #22 Backup & Restore
    ('bak.retention_count', 'GLOBAL', '', '30', 'INT'),
    ('bak.usb_mirror_drive', 'GLOBAL', '', '""', 'STR'),
    ('bak.auto_backup_hour', 'GLOBAL', '', '-1', 'INT'),
    ('bak.pre_migration_required', 'GLOBAL', '', 'true', 'BOOL'),

    -- #23 Database Maintenance
    ('db.integrity_check_on_start', 'GLOBAL', '', 'true', 'BOOL'),
    ('db.auto_vacuum_monthly', 'GLOBAL', '', 'false', 'BOOL'),

    -- #24 Import/Export
    ('imp.duplicate_sku_policy', 'MODULE', '', '"SKIP_AND_REPORT"', 'STR'),
    ('imp.create_missing_parents', 'MODULE', '', 'true', 'BOOL'),
    ('exp.csv_encoding', 'MODULE', '', '"UTF-8-SIG"', 'STR'),
    ('exp.export_folder', 'MODULE', '', '""', 'STR'),

    -- #27 Advance Orders & Bookings
    ('orders.reserve_stock_default', 'MODULE', '', 'false', 'BOOL'),
    ('orders.deposit_required_pct', 'MODULE', '', '"0.0"', 'DECIMAL'),

    -- #28 Loyalty Program
    ('loyalty.points_per_paisa', 'MODULE', '', '"0"', 'DECIMAL'),
    ('loyalty.redeem_rate', 'MODULE', '', '"0"', 'DECIMAL'),

    -- #29 Stocktake
    ('count.blind_default', 'MODULE', '', 'true', 'BOOL'),
    ('count.require_approval', 'MODULE', '', 'true', 'BOOL'),

    -- #31 Language & Regional
    ('reg.ui_language', 'GLOBAL', '', '"en_PK"', 'STR'),
    ('reg.currency_symbol', 'GLOBAL', '', '"Rs."', 'STR'),
    ('reg.currency_decimals', 'GLOBAL', '', '0', 'INT'),
    ('reg.date_format', 'GLOBAL', '', '"DD-MM-YYYY"', 'STR'),
    ('reg.timezone', 'GLOBAL', '', '"Asia/Karachi"', 'STR'),

    -- #35 Advanced Settings
    ('adv.sqlite_busy_timeout_ms', 'GLOBAL', '', '5000', 'INT'),
    ('adv.idempotency_ttl_hours', 'GLOBAL', '', '24', 'INT'),
    ('adv.enable_wal_full_sync', 'GLOBAL', '', 'true', 'BOOL');
