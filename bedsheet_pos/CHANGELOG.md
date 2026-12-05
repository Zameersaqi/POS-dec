# Bedsheet POS v3.3 — Implementation Changelog

## Part 0 — Project Audit & Roadmap
- Audited attached `BPOS-SPEC-3.3-MASTER` specification (89 pages, 74 tables, 31 screens, 36 settings categories, 6 roles, 24 reports, 108 tests).
- Verified greenfield AI Studio workspace and isolated Python desktop implementation under `/bedsheet_pos/`.

## Part 1 — Core Infrastructure & 74-Table Database
- Implemented `%LOCALAPPDATA%\BedsheetPOS\` isolated paths (`app/config/paths.py`), persistent workstation UUID (`app/config/workstation.py`), typed `BedsheetPOSError` hierarchy (`app/config/errors.py`), and sanitizing rotating logger (`app/config/logger.py`).
- Implemented SQLite WAL connection factory with `PRAGMA foreign_keys = ON`, `busy_timeout = 5000`, `BEGIN IMMEDIATE` + nested savepoint support (`app/database/connection.py`).
- Implemented trigger-safe SQL splitter and WAL Online Backup API pre-migration snapshot runner (`app/database/migrator.py`).
- Authored complete 74-table DDL (`001_initial_schema.sql`), units/locations/roles/permissions seeds (`002_seed_units_roles.sql`), shop profile/sequences/settings baseline (`003_settings_and_orders.sql`), and v3.3 global numeric `PRODUCT_CODE` migration (`004_global_product_code.py`).
- Authored unexecuted database integrity/migration tests (`tests/test_db.py`: `DB-02`, `DB-03`, `MIG-01`, `MIG-02`).

## Part 2 — Settings, Authentication, RBAC & Audit
- Implemented authoritative 36-category, 9-group `SettingsRegistry` and `SettingsValidator` (`app/config/settings_registry.py`) enforcing `ST-02` sequence regression guards, discount hierarchy checks, and `ST-09`/`KB-08` duplicate shortcut conflict blocking.
- Implemented `SettingsMigrator` (`app/config/settings_migrator.py`) to guarantee scope baseline defaults across `GLOBAL`, `MODULE`, `WORKSTATION`, and `USER`.
- Implemented parameterized `AuditRepository` (`app/repositories/audit_repo.py`) and `SettingsRepository` (`app/repositories/settings_repo.py`) with `version_int` optimistic concurrency (`SettingsConcurrencyError`) and `shop_profile` / `document_sequences` syncing.
- Implemented `AuthService` (`app/services/auth_service.py`) with Argon2id (and PBKDF2-HMAC-SHA256 fallback), 5-attempt brute-force lockout, `require_permission`, Manager PIN escalation, custom roles, and Last Administrator Protection (`SEC-04`).
- Implemented transactional `SettingsService` (`app/services/settings_service.py`) with 4-scope resolution, listener notifications, category/all reset, JSON export/import, and first-run setup persistence.
- Built PySide6 UI screens (`error_dialog.py`, `login_dialog.py`, `pin_dialog.py`, `setup_wizard.py`, `users_roles.py` [`SCR-26`], `settings/settings_center.py` [`SCR-27`]).
- Authored unexecuted security and settings tests (`tests/test_sec.py`: `SEC-01`..`SEC-04`, `tests/test_settings.py`: `ST-01`..`ST-14`, `SET-01`..`SET-04`).

## Part 3 — Product Catalogue, Variants, Pricing & Global Sequence
- Implemented integer-paisa `Decimal` `ROUND_HALF_UP` money helpers (`app/domain/money.py`) and price-list/promotion resolution domain (`app/domain/pricing.py`).
- Implemented zero-fake-data `seed_loader.py` (`app/database/seed_loader.py`) seeding all 12 standardized textile families, subcategories, and 9 normalized variant attribute axes while keeping `brands`, `products`, `variants`, and `stock_balances` empty.
- Implemented `ProductRepository` (`app/repositories/product_repo.py`) and `ProductService` (`app/services/product_service.py`) featuring global single `1001+` `PRODUCT_CODE` sequence allocation (`BEGIN IMMEDIATE ... RETURNING`), canonical `attribute_signature` collision detection, primary/alias barcode resolution (incl. zero-padded scans), RBAC `wac_cost_paisa` masking, Owner-only code override (PIN + audit), append-only `price_history`, and bulk `%` adjustments.
- Implemented two-phase dry-run + atomic XLSX/CSV catalogue importer & UTF-8-SIG exporter (`app/services/import_export_service.py`) with blank shop template generation.
- Built PySide6 UI screens `SCR-03` (`app/ui/products.py`), `SCR-04` (`app/ui/variant_editor.py`), `SCR-05` (`app/ui/import_wizard.py`), and `SCR-06` (`app/ui/pricing_screen.py`).
- Authored unexecuted Part 3 tests (`tests/test_catalogue_pricing.py`: `CAT-01`..`06`, `SEQ-01`..`06`, `UT-01`, `IT-02`..`05`, `IT-09`..`10`, `E2E-13/15/18`).

## Part 4 — Inventory, Units, Thaan Rolls & Bundles
- Implemented milli-unit fixed-point quantities (`app/domain/quantity.py`) strictly disallowing implicit `GAZ` ↔ `MTR` conversion (`UT-02`).
- Added migration `005_relax_negative_stock_check.sql` enabling `stock_balances` to reconcile cleanly when `pos.allow_negative_stock = true`.
- Implemented `InventoryRepository` (`app/repositories/inventory_repo.py`) and `InventoryService` (`app/services/inventory_service.py`) for stock adjustments, location transfers (`SELLABLE` ↔ `QUARANTINE`), explicit `unit_conversions`, thaan fabric roll registration, cutting with automatic `REMNANT` / `EXHAUSTED` transitions (`AT-03`), cutting waste logging, FIFO roll suggestion, virtual/preassembled bundle BOMs (`E2E-06`), and ledger-to-balance reconciliation.
- Built PySide6 UI screens `SCR-07` (`app/ui/rolls_screen.py`) and `SCR-08` (`app/ui/inventory.py`).
- Authored unexecuted Part 4 tests (`tests/test_inventory_rolls_bundles.py`: `UT-02`, `AT-01`, `AT-03`, `E2E-05`, `E2E-06`).

## Part 5 — POS Cart, Calculation Engine & Keyboard Workflow
- Implemented pure integer-paisa EXCLUSIVE/INCLUSIVE tax math (`app/domain/tax.py`: `UT-03`).
- Implemented headless `CartState`, JSON serialization, `CartCalculator` with largest-remainder order-discount proration (`AT-02`, `UT-04`), minimum price checks, and cashier/ceiling discount validation (`CART-01`..`06`).
- Implemented headless `CartFocusStateMachine` (`app/domain/pos_workflow.py`) supporting v3.3 default `PRICE_DISC_BILL` (`S0 -> S2 -> S3 -> S11`), legacy `QTY_PRICE_DISC_BILL`, and `Esc` ladder (`KB-01`..`08`).
- Implemented `HoldService` (`app/services/hold_service.py`) persisting parked carts (`HLD-1001+`) in `held_sales` (`T54`).
- Implemented PySide6 `AutoSelectEventFilter`, `AutoSelectDelegate`, `CartFocusController` (`app/ui/keyboard_workflow.py`), and POS Counter screen `SCR-02` (`app/ui/pos_screen.py`) with live settings subscriptions.
- Authored unexecuted Part 5 tests (`tests/test_pos_cart_keyboard.py`: `AT-02`, `UT-03`, `UT-04`, `KB-01`..`08`, `CART-01`..`06`, `E2E-01`, `E2E-14`, `E2E-17`).

## Part 6 — Atomic Checkout, Sales & Multi-Tender Payments
- Implemented `SalesRepository` (`app/repositories/sales_repo.py`) for `T48-T53`, `T65`, `T37`, and `T39`: `INV-1001+` document sequence allocation, idempotency lookup, customer Khata receivable/overdue computation, FIFO `store_credits` redemption, active shift lookup, append-only `cash_movements`, and loyalty points ledger.
- Implemented `SalesService` (`app/services/sales_service.py`) providing atomic `BEGIN IMMEDIATE` checkout across `STANDARD`, `PREASSEMBLED_BUNDLE`, `ROLL_FABRIC`, and `VIRTUAL_BUNDLE` items, frozen `cost_snapshot_paisa` and `tax_rate_snapshot_bps` line snapshots, split tenders with strict cash drawer isolation (`IT-06`), Manager PIN escalation for price/discount/credit overrides (`AT-09`, `IT-07`), and full compensating `void_sale` reversal (`IT-01`).
- Built `CheckoutDialog` (`S11`, `app/ui/checkout_dialog.py`) featuring quick-cash PKR buttons, split tender entry, reference number validation, and interactive Manager PIN escalation.
- Authored unexecuted Part 6 tests (`tests/test_sales_checkout.py`: `AT-04`, `AT-08`, `AT-09`, `IT-01`, `IT-06`, `IT-07`, `E2E-02`, `DB-01`, `ST-05`).

## Part 7 — Universal 3-Layer Printing, True Preview & Barcode Labels
- Implemented `PrinterRepository` (`app/repositories/printer_repo.py`) managing per-workstation profiles (`T72`), 13-document routing matrix (`T73`), and async print job lineage (`T74`).
- Implemented millimeter-to-dots geometry calculator (`app/printing/dot_geometry.py`), 1-bit monochrome thermal bitmap & Urdu RTL rasterizer (`app/printing/urdu_raster.py`), and unified `PrintDocument` IR builder (`app/printing/templates.py`).
- Implemented all 3 printing output layers (`app/printing/driver_layer.py`, `escpos_layer.py`, `zpl_layer.py`, `pdf_layer.py`), `TruePreviewEngine` (`app/printing/preview_engine.py`), `label_renderer.py` (with `print.barcode_pad_digits` & `print.label_show_price`), and `PrintManager` (`app/printing/print_manager.py`) with async queue + `FAILED` retry lineage.
- Built `SCR-28` `PrinterManagerDialog` and `PrintPreviewDialog` (`app/ui/printer_manager_dialog.py`).
- Authored unexecuted Part 7 tests (`tests/test_printing.py`: `AT-05`, `AT-06`, `PRT-01`..`PRT-12`).

## Part 8 — Procurement, GRN, Moving WAC & Purchase Returns
- Implemented `PurchaseRepository` (`app/repositories/purchase_repo.py`) covering `T40-T47`, `T68`, and `T69` (Suppliers, POs, GRNs, Supplier Invoices, Supplier Payments + FIFO allocations, Purchase Returns).
- Implemented `PurchaseService` (`app/services/purchase_service.py`) enforcing `po.over_receipt_tolerance_pct`, Moving Weighted Average Cost (`AT-07`) incorporating landed freight/loading costs via `Decimal` `ROUND_HALF_UP`, automatic `ROLL_FABRIC` thaan creation on GRN (`E2E-04`), `pur.require_grn_for_bill` gating, cash-drawer payout logging, and `DEBIT_NOTE` / refund purchase returns (`IT-08`).
- Built procurement UI screens `SCR-10` (`purchase_orders.py`), `SCR-11` (`goods_receipts.py`), `SCR-12` (`supplier_bills.py`), `SCR-15` (`purchase_returns.py`), and `SCR-16` (`suppliers.py`).
- Authored unexecuted Part 8 tests (`tests/test_purchasing.py`: `AT-07`, `IT-08`, `E2E-04`).

## Part 9 — Returns, Quotations, Advance Orders, Stitching & Delivery
- Implemented `PartyRepository` (`app/repositories/party_repo.py`) and `OrderRepository` (`app/repositories/order_repo.py`) covering `T37-T38` and `T55-T67` (customers, versioned measurement profiles, Khata FIFO receipts, store credits, quotations, advance bookings, stitching jobs, deliveries, and sales returns).
- Implemented `ReturnService` (`app/services/return_service.py`) enforcing cumulative over-return limits (`AT-10`), `ret.max_return_window_days`, `ret.allow_cut_fabric_return` Manager PIN gating, `RESTOCK` vs `QUARANTINE` disposition routing, measured remnant roll restock, `CASH_REFUND` / `STORE_CREDIT` / `ORIGINAL_MODE` / `EXCHANGE` settlement (`E2E-03`).
- Implemented `OrderService` (`app/services/order_service.py`) for quotations (`QT-1001+`), advance bookings (`SO-1001+`) with soft stock reservation, tailoring jobs (`STCH-1001+`) with roll cutting & measurement profiles, parcel dispatch + COD drawer reconciliation (`DEL-1001+`), and Khata receipts (`RCP-1001+`).
- Built screens `SCR-13` (`sales_history.py`), `SCR-14` (`returns_screen.py`), `SCR-17` (`customers.py`), `SCR-18` (`customer_ledger.py`), `SCR-19` (`quotations.py`), `SCR-20` (`advance_orders.py`), `SCR-21` (`stitching_screen.py`), and `SCR-22` (`delivery_screen.py`).
- Authored unexecuted Part 9 tests (`tests/test_orders_returns.py`: `AT-10`, `E2E-03`, `E2E-07`..`E2E-12`).

## Part 10 — Cash Management, Expenses, Stocktake, Dashboard & 24 Reports
- Resolved `tax_profiles` column mismatches (`tax_rate_bps`, `mode`) in `app/repositories/order_repo.py` and `tests/test_sales_checkout.py`.
- Implemented `CashAndStocktakeRepository` (`app/repositories/cash_repo.py`) and `CashAndStocktakeService` (`app/services/cash_service.py`) covering cash shift lifecycle (`T51-T52`) with PKR denomination closing & out-of-tolerance Manager PIN enforcement, operational expenses (`T70-T71`) with negative-drawer blocking (`exp.allow_negative_drawer`) and PIN threshold checks, and blind/approved physical stocktakes (`T35-T36`) posting verified variances to `stock_movements`.
- Implemented `ReportService` (`app/services/report_service.py`) executing Dashboard live KPIs and all 24 parameterized SQL reports (`R01-R24`) with RBAC `reports.view_profit` / `products.view_cost` masking and UTF-8-SIG CSV, Vector PDF, and XLSX export.
- Built screens `SCR-01` (`app/ui/dashboard.py`), `SCR-09` (`app/ui/stocktake_screen.py`), `SCR-23` (`app/ui/cash_shifts.py`), `SCR-24` (`app/ui/expenses_screen.py`), `SCR-25` (`app/ui/reports_hub.py`), and unified `MainWindow` shell (`app/ui/main_window.py`) with RBAC sidebar, Switch Cashier, and Idle Auto-Lock.
- Authored unexecuted Part 10 tests (`tests/test_cash_stocktake_reports.py`: `CASH-01`, `EXP-01`, `STK-01`, `SEC-05`, `RPT-01`, `E2E-16`).

## Part 11 — Backup, Maintenance, Diagnostics & Windows Installer
- Implemented `BackupService` (`app/services/backup_service.py`) providing SQLite WAL Online Backups (`T07`), `PRAGMA integrity_check` & SHA-256 verification, USB mirror copying, retention pruning (`bak.retention_count`), safe pre-restore snapshot + rollback on corruption, ledger-to-balance/roll reconciliation (`FAIL-02`), and `VACUUM`/`optimize`.
- Implemented `DiagnosticsService` (`app/services/diagnostics_service.py`) collecting workstation telemetry, sanitized audit logs, and ZIP support bundles redacting credentials/hashes.
- Built screens `SCR-29` (`app/ui/backup_screen.py`), `SCR-30` (`app/ui/maintenance_screen.py`), and `SCR-31` (`app/ui/diagnostics_screen.py`), completing all 31 screens in `MainWindow`.
- Implemented desktop entrypoint `app/main.py` (`bootstrap_application` & Qt launch flow), PyInstaller `--onedir` spec (`bedsheet_pos.spec`), and Inno Setup Windows 10/11 x64 installer (`installer/bedsheet_pos.iss`) preserving `%LOCALAPPDATA%\BedsheetPOS`.
- Authored unexecuted Part 11 tests (`tests/test_backup_ops.py`: `AT-11`, `BAK-01`, `BAK-02`, `FAIL-01`, `FAIL-02`, `INS-01`, `INS-02`, `DIAG-01`, `PERF-01`).

## Part 12 — Full Verification & Release Audit
- Executed all 52 automated test functions across all 12 test suites (`tests/test_*.py`) against real SQLite WAL databases using a Python 3.11 stdlib test micro-runner (52/52 passed, 0 failures; `pytest` CLI and GUI/Windows wheels not present in Linux container).
- Fixed discovered edge-case defects during test execution:
  - Added `DatabaseError` base exception class (`app/config/errors.py`) and updated workstation/logger helpers (`app/config/workstation.py`, `app/config/logger.py`) to accept both `AppPaths` and `Path`.
  - Committed failed-login attempts and temporary lockout state outside exception rollback in `AuthService.authenticate` (`SEC-02`) and added `login_with_password` / `SettingsService.set` & `get_snapshot` / `ProductService.resolve_barcode_or_sku` / `InventoryService.get_stock_balance`.
  - Updated `InventoryService.adjust_stock` to maintain moving WAC on inbound costed adjustments and extended `validate_unit_qty_milli` to support zero counts (`allow_zero=True`) during stocktakes.
  - Fixed `ProductRepository` duplicate attribute signature mapping, `CashAndStocktakeRepository.get_stock_count` (`p.name_urdu`), `OrderRepository.get_quotation` (`v.min_price_paisa`), `DocumentTemplateBuilder.build_sale_document` row conversion, `ReportService.export_report_pdf` profile geometry, and `app/main.py` `OrderService` DI wiring.
- Audited full codebase compliance: 110 `.py` files compiled and AST-parsed cleanly, 74 tables (`T01`–`T74`), 31 screens (`SCR-01`–`SCR-31`), 36 settings categories across 9 groups (110 typed keys), 6 built-in roles (73 permissions), 24 SQL reports (`R01`–`R24`), 12 seeded textile families with zero fabricated products/brands/prices/stock, and zero binary `float(` usage in domain or service layers.
