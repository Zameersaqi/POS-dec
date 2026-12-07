-- BEDSHEET POS v3.3 - Persist catalogue & POS quick-grid display ordering on products (T21)
ALTER TABLE products ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_products_sort_order ON products(sort_order, name_en);
