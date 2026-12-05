-- BEDSHEET POS v3.3 - SEED UNITS, LOCATIONS, TAX PROFILES, PAYMENT METHODS, ROLES & PERMISSIONS

-- 11 Built-in Units of Measurement (T18)
INSERT OR IGNORE INTO units (code, name, is_continuous, decimal_places, step_milli) VALUES
    ('PCS', 'Piece', 0, 0, 1000),
    ('SET', 'Set', 0, 0, 1000),
    ('PAIR', 'Pair', 0, 0, 1000),
    ('PACK', 'Pack', 0, 0, 1000),
    ('BOX', 'Box', 0, 0, 1000),
    ('MTR', 'Meter', 1, 3, 250),
    ('GAZ', 'Gaz', 1, 3, 250),
    ('YRD', 'Yard', 1, 3, 250),
    ('KG', 'Kilogram', 1, 3, 250),
    ('GM', 'Gram', 1, 3, 1000),
    ('SRV', 'Service', 0, 0, 1000);

-- Stock Locations (T30)
INSERT OR IGNORE INTO stock_locations (code, name, kind, is_active) VALUES
    ('SELLABLE', 'Main Shop / Godown', 'SELLABLE', 1),
    ('QUARANTINE', 'Quarantine / Damaged', 'QUARANTINE', 1);

-- Default Tax Profiles (T20)
INSERT OR IGNORE INTO tax_profiles (name, tax_rate_bps, mode, is_active) VALUES
    ('Exempt 0%', 0, 'EXCLUSIVE', 1),
    ('GST 18% Exclusive', 1800, 'EXCLUSIVE', 1);

-- Payment Methods (T53)
INSERT OR IGNORE INTO payment_methods (code, name, affects_cash_drawer, requires_reference, is_active) VALUES
    ('CASH', 'Cash', 1, 0, 1),
    ('BANK_TRANSFER', 'Bank Transfer', 0, 1, 1),
    ('MANUAL_CARD', 'Card (POS Terminal)', 0, 1, 1),
    ('MOBILE_WALLET', 'Mobile Wallet (JazzCash/EasyPaisa)', 0, 1, 1),
    ('STORE_CREDIT', 'Store Credit Voucher', 0, 0, 1),
    ('CUSTOMER_CREDIT', 'Customer Credit (Khata)', 0, 0, 1);

-- Default Expense Categories (T71)
INSERT OR IGNORE INTO expense_categories (name, is_active) VALUES
    ('Shop Rent', 1),
    ('Electricity & Utilities', 1),
    ('Tea & Hospitality', 1),
    ('Freight & Packaging', 1),
    ('Tailoring Supplies', 1),
    ('Maintenance & Repairs', 1),
    ('Miscellaneous', 1);

-- Default Walk-In Customer (T37)
INSERT OR IGNORE INTO customers (
    id, name, urdu_name, phone, credit_limit_paisa, payment_terms_days,
    opening_receivable_paisa, is_walkin, block_overdue_credit, is_active
) VALUES (
    1, 'Walk-In Customer', 'واک ان کسٹمر', '', 0, 0, 0, 1, 1, 1
);

-- 6 Built-in RBAC Roles (T10)
INSERT OR IGNORE INTO roles (code, name, is_builtin, description) VALUES
    ('OWNER_ADMIN', 'Owner / Administrator', 1, 'Full unrestricted access across all system operations and settings'),
    ('STORE_MANAGER', 'Store Manager', 1, 'Floor supervisor with overrides, purchasing, stocktake approval, and shift variance approval'),
    ('CASHIER', 'Cashier', 1, 'Counter billing operator with POS checkout, held carts, customer lookup, and shift open/close'),
    ('INVENTORY_OP', 'Inventory Operator', 1, 'Warehouse operator managing catalogue, variants, barcode labels, GRNs, rolls, and counts'),
    ('TAILOR_SUPERVISOR', 'Tailor / Workshop Supervisor', 1, 'Workshop role managing customer measurements and stitching work orders'),
    ('ACCOUNTANT', 'Accountant', 1, 'Read/audit financial controller with ledgers, bills, payments, expenses, and financial reports');

-- Granular Permissions (T11)
INSERT OR IGNORE INTO permissions (code, area, description) VALUES
    ('dashboard.view', 'Dashboard', 'View executive dashboard KPIs'),
    ('pos.create_sale', 'POS', 'Create and post POS sales'),
    ('pos.hold_sale', 'POS', 'Park and resume held sales'),
    ('pos.override_price', 'POS', 'Override cart unit price below minimum or manually'),
    ('pos.apply_discount', 'POS', 'Apply line and order discounts within cashier cap'),
    ('pos.approve_discount', 'POS', 'Approve discounts exceeding cashier limit via PIN'),
    ('pos.void_sale', 'POS', 'Void posted sales via reversal'),
    ('pos.reprint', 'POS', 'Reprint receipts and invoices'),
    ('pos.create_return', 'Returns', 'Create customer sales returns and exchanges'),
    ('pos.approve_return', 'Returns', 'Approve cut-fabric or expired-window returns'),
    ('pos.create_quote', 'Orders', 'Create and convert quotations'),
    ('pos.create_order', 'Orders', 'Book advance sales orders and deposits'),
    ('pos.cancel_order', 'Orders', 'Cancel advance orders and refund/forfeit deposits'),
    ('pos.sell_roll', 'POS', 'Sell cut lengths from thaan fabric rolls'),
    ('pos.credit_sale', 'POS', 'Tender sales to customer credit/khata'),
    ('orders.manage_stitching', 'Orders', 'Manage stitching work orders and issue fabric'),
    ('orders.manage_delivery', 'Orders', 'Manage parcel dispatches and COD reconciliation'),
    ('purchases.create_po', 'Purchasing', 'Create and approve purchase orders'),
    ('purchases.receive_grn', 'Purchasing', 'Receive physical goods via GRN'),
    ('purchases.post_bill', 'Purchasing', 'Post supplier invoices'),
    ('purchases.pay', 'Purchasing', 'Record supplier payments'),
    ('purchases.create_return', 'Purchasing', 'Create purchase returns and debit notes'),
    ('products.view', 'Catalogue', 'View product and variant catalogue'),
    ('products.create', 'Catalogue', 'Create new parent products and variants'),
    ('products.edit', 'Catalogue', 'Edit product and variant metadata'),
    ('products.archive', 'Catalogue', 'Soft-archive and restore products/variants'),
    ('products.import', 'Catalogue', 'Import products and opening stock from XLSX/CSV'),
    ('products.edit_price', 'Catalogue', 'Edit retail, wholesale, minimum prices, price lists, and promos'),
    ('products.view_cost', 'Catalogue', 'View Moving WAC cost snapshots'),
    ('products.edit_code', 'Catalogue', 'Manually override system-assigned numeric product code (Owner only)'),
    ('inventory.view', 'Inventory', 'View stock balances and movement ledger'),
    ('inventory.adjust', 'Inventory', 'Post stock adjustments and assemble bundles'),
    ('inventory.stocktake', 'Inventory', 'Create and count physical stocktakes'),
    ('inventory.approve_count', 'Inventory', 'Approve and post stocktake variances'),
    ('inventory.manage_rolls', 'Inventory', 'Register thaan rolls and log cutting waste'),
    ('customers.manage', 'Parties', 'Create/edit customers and measurement profiles'),
    ('customers.receive_payment', 'Parties', 'Record customer khata receipts'),
    ('customers.override_credit_limit', 'Parties', 'Override customer credit limit and overdue blocks'),
    ('suppliers.manage', 'Parties', 'Create and edit supplier masters'),
    ('expenses.create', 'Cash', 'Record operational expenses'),
    ('cash.open_shift', 'Cash', 'Open workstation cash shift'),
    ('cash.close_shift', 'Cash', 'Close workstation cash shift'),
    ('cash.approve_variance', 'Cash', 'Approve cash shift denomination variance'),
    ('reports.view', 'Reports', 'View operational reports'),
    ('reports.view_profit', 'Reports', 'View gross/net profit and margin KPIs'),
    ('admin.manage_users', 'Admin', 'Create/edit users, roles, PINs, and permissions'),
    ('admin.backup', 'Admin', 'Create local and USB database backups'),
    ('admin.restore', 'Admin', 'Restore database from verified backup'),
    ('admin.database', 'Admin', 'Run SQLite maintenance and ledger reconciliation'),
    ('admin.diagnostics', 'Admin', 'View diagnostics and export support bundles'),
    ('admin.view_audit', 'Admin', 'View append-only audit logs and settings history'),
    ('admin.updates', 'Admin', 'Manage offline application update checks'),
    ('admin.advanced', 'Admin', 'Edit advanced SQLite/WAL and idempotency settings'),
    ('settings.general', 'Settings', 'Edit general shop profile settings'),
    ('settings.pos', 'Settings', 'Edit POS workflow settings'),
    ('settings.invoices', 'Settings', 'Edit invoice and quotation numbering settings'),
    ('settings.products', 'Settings', 'Edit product code and min-price enforcement settings'),
    ('settings.pricing', 'Settings', 'Edit discount, promotion, and loyalty settings'),
    ('settings.tax', 'Settings', 'Edit global tax settings'),
    ('settings.inventory', 'Settings', 'Edit inventory, roll, and stocktake settings'),
    ('settings.purchasing', 'Settings', 'Edit purchasing and supplier term settings'),
    ('settings.customers', 'Settings', 'Edit customer credit settings'),
    ('settings.payments', 'Settings', 'Edit payment tender settings'),
    ('settings.returns', 'Settings', 'Edit sales return settings'),
    ('settings.orders', 'Settings', 'Edit advance order, delivery, and stitching settings'),
    ('settings.cash', 'Settings', 'Edit cash shift and expense settings'),
    ('settings.reports', 'Settings', 'Edit report masking and export limit settings'),
    ('settings.security', 'Settings', 'Edit security, lockout, and audit retention settings'),
    ('settings.data', 'Settings', 'Edit backup, maintenance, and import/export settings'),
    ('settings.printing', 'Settings', 'Edit workstation printing and template settings'),
    ('settings.regional', 'Settings', 'Edit regional language, currency, and timezone settings'),
    ('settings.hardware', 'Settings', 'Edit workstation hardware and scanner settings'),
    ('settings.manage_printers', 'Settings', 'Configure printer profiles and 13-document routing');

-- OWNER_ADMIN receives all permissions
INSERT OR IGNORE INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r CROSS JOIN permissions p WHERE r.code = 'OWNER_ADMIN';

-- STORE_MANAGER permissions
INSERT OR IGNORE INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p
WHERE r.code = 'STORE_MANAGER'
  AND p.code IN (
    'dashboard.view',
    'pos.create_sale','pos.hold_sale','pos.override_price','pos.apply_discount',
    'pos.approve_discount','pos.void_sale','pos.reprint','pos.create_return','pos.approve_return',
    'pos.create_quote','pos.create_order','pos.cancel_order','pos.sell_roll','pos.credit_sale',
    'orders.manage_stitching','orders.manage_delivery',
    'purchases.create_po','purchases.receive_grn','purchases.post_bill','purchases.pay','purchases.create_return',
    'products.view','products.create','products.edit','products.archive','products.import',
    'products.edit_price','products.view_cost',
    'inventory.view','inventory.adjust','inventory.stocktake','inventory.approve_count','inventory.manage_rolls',
    'customers.manage','customers.receive_payment','customers.override_credit_limit','suppliers.manage',
    'expenses.create','cash.open_shift','cash.close_shift','cash.approve_variance',
    'reports.view','reports.view_profit',
    'admin.backup','admin.diagnostics','admin.view_audit',
    'settings.general','settings.pos','settings.invoices','settings.products','settings.pricing',
    'settings.inventory','settings.purchasing','settings.customers','settings.payments',
    'settings.returns','settings.orders','settings.cash','settings.reports','settings.printing',
    'settings.hardware','settings.manage_printers'
  );

-- CASHIER permissions
INSERT OR IGNORE INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p
WHERE r.code = 'CASHIER'
  AND p.code IN (
    'dashboard.view',
    'pos.create_sale','pos.hold_sale','pos.apply_discount','pos.reprint',
    'pos.create_return','pos.create_quote','pos.create_order','pos.sell_roll','pos.credit_sale',
    'products.view','inventory.view',
    'customers.manage','customers.receive_payment',
    'expenses.create','cash.open_shift','cash.close_shift',
    'reports.view'
  );

-- INVENTORY_OP permissions
INSERT OR IGNORE INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p
WHERE r.code = 'INVENTORY_OP'
  AND p.code IN (
    'dashboard.view',
    'orders.manage_delivery',
    'purchases.create_po','purchases.receive_grn','purchases.create_return',
    'products.view','products.create','products.edit','products.archive','products.import',
    'inventory.view','inventory.adjust','inventory.stocktake','inventory.manage_rolls',
    'suppliers.manage','reports.view'
  );

-- TAILOR_SUPERVISOR permissions
INSERT OR IGNORE INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p
WHERE r.code = 'TAILOR_SUPERVISOR'
  AND p.code IN (
    'dashboard.view',
    'orders.manage_stitching',
    'products.view','inventory.view','customers.manage'
  );

-- ACCOUNTANT permissions
INSERT OR IGNORE INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id FROM roles r, permissions p
WHERE r.code = 'ACCOUNTANT'
  AND p.code IN (
    'dashboard.view',
    'purchases.post_bill','purchases.pay',
    'products.view','products.view_cost','inventory.view',
    'customers.manage','customers.receive_payment','suppliers.manage',
    'expenses.create','reports.view','reports.view_profit',
    'admin.backup','admin.view_audit'
  );
