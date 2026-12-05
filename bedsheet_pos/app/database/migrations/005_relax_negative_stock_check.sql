-- Migration 005: Permit audited negative stock balances when pos.allow_negative_stock is enabled (ST-03)
CREATE TABLE IF NOT EXISTS stock_balances_new (
    variant_id INTEGER NOT NULL REFERENCES variants(id),
    location_id INTEGER NOT NULL REFERENCES stock_locations(id),
    on_hand_milli INTEGER NOT NULL DEFAULT 0,
    reserved_milli INTEGER NOT NULL DEFAULT 0 CHECK (reserved_milli >= 0),
    PRIMARY KEY (variant_id, location_id)
);

INSERT INTO stock_balances_new (variant_id, location_id, on_hand_milli, reserved_milli)
SELECT variant_id, location_id, on_hand_milli, reserved_milli FROM stock_balances;

DROP TABLE stock_balances;
ALTER TABLE stock_balances_new RENAME TO stock_balances;
