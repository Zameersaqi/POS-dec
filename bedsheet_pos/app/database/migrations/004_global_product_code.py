"""Migration 004: Global Single-Sequence Numeric Product Code & Barcode (Section 7.6)."""
from __future__ import annotations

import json
import sqlite3


def _is_positive_integer_sku(sku: str) -> bool:
    s = (sku or "").strip()
    return s.isdigit() and int(s) >= 1 and s == str(int(s))


def upgrade(conn: sqlite3.Connection) -> None:
    """Seed PRODUCT_CODE sequence safely without ever renumbering existing numeric SKUs."""
    # Ensure document_sequences exists (defensive)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS document_sequences (
            doc_type TEXT PRIMARY KEY,
            prefix TEXT NOT NULL DEFAULT '',
            next_val INTEGER NOT NULL CHECK (next_val >= 1),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        """
    )

    start_row = conn.execute(
        """
        SELECT value_json FROM settings_values
        WHERE setting_key = 'prod.code_sequence_start'
          AND scope = 'MODULE'
          AND scope_owner_id = '';
        """
    ).fetchone()
    configured_start = 1001
    if start_row is not None:
        try:
            configured_start = max(1, int(json.loads(start_row[0])))
        except (ValueError, TypeError, json.JSONDecodeError):
            configured_start = 1001

    variants = conn.execute("SELECT id, sku FROM variants ORDER BY id ASC;").fetchall()
    numeric_skus = [int(row["sku"]) for row in variants if _is_positive_integer_sku(str(row["sku"]))]
    max_existing = max(numeric_skus) if numeric_skus else 0
    next_val = max(max_existing + 1, configured_start)

    existing_seq = conn.execute(
        "SELECT next_val FROM document_sequences WHERE doc_type = 'PRODUCT_CODE';"
    ).fetchone()
    if existing_seq is None:
        conn.execute(
            "INSERT INTO document_sequences (doc_type, prefix, next_val) VALUES ('PRODUCT_CODE', '', ?);",
            (next_val,),
        )
    elif int(existing_seq[0]) < next_val:
        conn.execute(
            """
            UPDATE document_sequences
            SET next_val = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE doc_type = 'PRODUCT_CODE';
            """,
            (next_val,),
        )

    # Back-fill missing or non-numeric SKUs ONLY (never renumber existing valid numeric codes)
    for row in variants:
        variant_id = int(row["id"])
        sku = str(row["sku"] or "")
        if not _is_positive_integer_sku(sku):
            allocated = conn.execute(
                """
                UPDATE document_sequences
                SET next_val = next_val + 1,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE doc_type = 'PRODUCT_CODE'
                RETURNING next_val - 1;
                """
            ).fetchone()[0]
            new_sku = str(allocated)
            conn.execute("UPDATE variants SET sku = ? WHERE id = ?;", (new_sku, variant_id))
            sku = new_sku

        # Back-fill missing primary variant_barcodes row if no collision exists
        has_primary = conn.execute(
            "SELECT 1 FROM variant_barcodes WHERE variant_id = ? AND is_primary = 1;",
            (variant_id,),
        ).fetchone()
        if not has_primary:
            collision = conn.execute(
                "SELECT variant_id FROM variant_barcodes WHERE barcode = ?;",
                (sku,),
            ).fetchone()
            if collision is None:
                conn.execute(
                    """
                    INSERT INTO variant_barcodes (variant_id, barcode, is_primary, source)
                    VALUES (?, ?, 1, 'INTERNAL');
                    """,
                    (variant_id, sku),
                )
