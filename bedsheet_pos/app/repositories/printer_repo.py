"""Parameterized repository for T72 printer_profiles, T73 document_printer_map, and T74 print_jobs."""
from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from app.config.errors import ValidationError

DOCUMENT_TYPES: tuple[str, ...] = (
    "POS_RECEIPT",
    "FULL_INVOICE_A4A5",
    "QUOTATION",
    "SALES_ORDER_SLIP",
    "STITCHING_SLIP",
    "DISPATCH_COD_SLIP",
    "PURCHASE_ORDER",
    "GOODS_RECEIPT",
    "BARCODE_LABEL",
    "CUSTOMER_STATEMENT",
    "SUPPLIER_STATEMENT",
    "SHIFT_SUMMARY",
    "REPORT",
)


class PrinterRepository:
    """Data access layer for workstation printer profiles, 13-document routing, and async print jobs."""

    def list_profiles(self, conn: sqlite3.Connection, workstation_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM printer_profiles WHERE workstation_id = ? ORDER BY id ASC;",
            (workstation_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_profile(self, conn: sqlite3.Connection, profile_id: int) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM printer_profiles WHERE id = ?;", (profile_id,)).fetchone()
        return dict(row) if row else None

    def get_profile_by_name(
        self, conn: sqlite3.Connection, workstation_id: str, profile_name: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM printer_profiles WHERE workstation_id = ? AND profile_name = ?;",
            (workstation_id, profile_name.strip()),
        ).fetchone()
        return dict(row) if row else None

    def upsert_profile(
        self,
        conn: sqlite3.Connection,
        *,
        workstation_id: str,
        profile_name: str,
        connection_type: str,
        layer: str,
        windows_queue: str = "",
        paper_preset: str = "ROLL_80MM",
        paper_width_mm: float = 80.0,
        paper_height_mm: float | None = None,
        printable_width_mm: float = 72.0,
        dpi: int = 203,
        margin_top_mm: float = 0.0,
        margin_right_mm: float = 0.0,
        margin_bottom_mm: float = 0.0,
        margin_left_mm: float = 0.0,
        orientation: str = "PORTRAIT",
        scaling_pct: int = 100,
        copies: int = 1,
        colour_mode: str = "MONOCHROME",
        logo_max_dots: int = 384,
        logo_alignment: str = "CENTER",
        font_family: str = "Noto Naskh Arabic",
        font_size: int = 12,
        urdu_raster: bool = True,
        auto_cut: bool = False,
        drawer_kick: bool = False,
        profile_id: int | None = None,
    ) -> int:
        if not profile_name.strip():
            raise ValidationError("Printer profile name is required.")
        if dpi <= 0:
            raise ValidationError("Printer DPI must be positive.")
        if printable_width_mm <= 0 or paper_width_mm <= 0:
            raise ValidationError("Paper and printable width must be greater than zero.")
        if printable_width_mm > paper_width_mm:
            raise ValidationError("Printable width cannot exceed paper width.")

        params = (
            workstation_id,
            profile_name.strip(),
            connection_type,
            windows_queue.strip(),
            layer,
            paper_preset,
            paper_width_mm,
            paper_height_mm,
            printable_width_mm,
            int(dpi),
            margin_top_mm,
            margin_right_mm,
            margin_bottom_mm,
            margin_left_mm,
            orientation,
            int(scaling_pct),
            int(copies),
            colour_mode,
            int(logo_max_dots),
            logo_alignment,
            font_family,
            int(font_size),
            1 if urdu_raster else 0,
            1 if auto_cut else 0,
            1 if drawer_kick else 0,
        )

        if profile_id is not None:
            conn.execute(
                """
                UPDATE printer_profiles
                SET workstation_id = ?, profile_name = ?, connection_type = ?, windows_queue = ?,
                    layer = ?, paper_preset = ?, paper_width_mm = ?, paper_height_mm = ?,
                    printable_width_mm = ?, dpi = ?, margin_top_mm = ?, margin_right_mm = ?,
                    margin_bottom_mm = ?, margin_left_mm = ?, orientation = ?, scaling_pct = ?,
                    copies = ?, colour_mode = ?, logo_max_dots = ?, logo_alignment = ?,
                    font_family = ?, font_size = ?, urdu_raster = ?, auto_cut = ?, drawer_kick = ?
                WHERE id = ?;
                """,
                (*params, profile_id),
            )
            return profile_id

        cur = conn.execute(
            """
            INSERT INTO printer_profiles (
                workstation_id, profile_name, connection_type, windows_queue, layer,
                paper_preset, paper_width_mm, paper_height_mm, printable_width_mm, dpi,
                margin_top_mm, margin_right_mm, margin_bottom_mm, margin_left_mm,
                orientation, scaling_pct, copies, colour_mode, logo_max_dots,
                logo_alignment, font_family, font_size, urdu_raster, auto_cut, drawer_kick
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            params,
        )
        return int(cur.lastrowid)

    def delete_profile(self, conn: sqlite3.Connection, profile_id: int) -> None:
        in_use = conn.execute(
            "SELECT COUNT(*) FROM document_printer_map WHERE printer_profile_id = ?;",
            (profile_id,),
        ).fetchone()[0]
        if int(in_use) > 0:
            raise ValidationError("Cannot delete printer profile while assigned in Document Routing Matrix.")
        conn.execute("UPDATE print_jobs SET printer_profile_id = NULL WHERE printer_profile_id = ?;", (profile_id,))
        conn.execute("DELETE FROM printer_profiles WHERE id = ?;", (profile_id,))

    def ensure_default_profiles(self, conn: sqlite3.Connection, workstation_id: str) -> list[dict[str, Any]]:
        """Seed baseline PDF/Thermal/Label profiles and full 13-document routing if workstation has none."""
        existing = self.list_profiles(conn, workstation_id)
        if existing:
            return existing

        thermal_id = self.upsert_profile(
            conn,
            workstation_id=workstation_id,
            profile_name="Counter 80mm Thermal (PDF/ESC-POS)",
            connection_type="FILE_PDF",
            windows_queue="",
            layer="ESCPOS",
            paper_preset="ROLL_80MM",
            paper_width_mm=80.0,
            paper_height_mm=None,
            printable_width_mm=72.0,
            dpi=203,
            logo_max_dots=384,
            urdu_raster=True,
            auto_cut=True,
            drawer_kick=False,
        )
        a4_id = self.upsert_profile(
            conn,
            workstation_id=workstation_id,
            profile_name="Office A4 Vector PDF",
            connection_type="FILE_PDF",
            windows_queue="",
            layer="PDF",
            paper_preset="A4",
            paper_width_mm=210.0,
            paper_height_mm=297.0,
            printable_width_mm=190.0,
            dpi=300,
            margin_top_mm=10.0,
            margin_right_mm=10.0,
            margin_bottom_mm=10.0,
            margin_left_mm=10.0,
            colour_mode="COLOUR",
            logo_max_dots=600,
            urdu_raster=False,
        )
        label_id = self.upsert_profile(
            conn,
            workstation_id=workstation_id,
            profile_name="Barcode Label 50x25mm (ZPL)",
            connection_type="FILE_PDF",
            windows_queue="",
            layer="ZPL",
            paper_preset="LABEL_50x25",
            paper_width_mm=50.0,
            paper_height_mm=25.0,
            printable_width_mm=46.0,
            dpi=203,
            logo_max_dots=256,
            urdu_raster=True,
        )

        thermal_docs = {"POS_RECEIPT", "SALES_ORDER_SLIP", "STITCHING_SLIP", "DISPATCH_COD_SLIP", "SHIFT_SUMMARY"}
        for doc_type in DOCUMENT_TYPES:
            if doc_type == "BARCODE_LABEL":
                pid = label_id
            elif doc_type in thermal_docs:
                pid = thermal_id
            else:
                pid = a4_id
            self.set_document_route(
                conn,
                workstation_id=workstation_id,
                document_type=doc_type,
                printer_profile_id=pid,
                template_id="default",
            )
        return self.list_profiles(conn, workstation_id)

    # --- 13-Document Routing Matrix (T73) ---
    def list_document_routes(self, conn: sqlite3.Connection, workstation_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT m.*, p.profile_name, p.layer, p.connection_type, p.paper_preset
            FROM document_printer_map m
            JOIN printer_profiles p ON p.id = m.printer_profile_id
            WHERE m.workstation_id = ?
            ORDER BY m.document_type ASC;
            """,
            (workstation_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def set_document_route(
        self,
        conn: sqlite3.Connection,
        *,
        workstation_id: str,
        document_type: str,
        printer_profile_id: int,
        template_id: str = "default",
    ) -> None:
        if document_type not in DOCUMENT_TYPES:
            raise ValidationError(f"Unsupported document_type '{document_type}'.")
        conn.execute(
            """
            INSERT INTO document_printer_map (workstation_id, document_type, printer_profile_id, template_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(workstation_id, document_type)
            DO UPDATE SET printer_profile_id = excluded.printer_profile_id,
                          template_id = excluded.template_id;
            """,
            (workstation_id, document_type, int(printer_profile_id), template_id.strip() or "default"),
        )

    def resolve_profile_for_document(
        self, conn: sqlite3.Connection, *, workstation_id: str, document_type: str
    ) -> tuple[dict[str, Any], str]:
        row = conn.execute(
            """
            SELECT p.*, m.template_id
            FROM document_printer_map m
            JOIN printer_profiles p ON p.id = m.printer_profile_id
            WHERE m.workstation_id = ? AND m.document_type = ?;
            """,
            (workstation_id, document_type),
        ).fetchone()
        if row is not None:
            data = dict(row)
            tpl = str(data.pop("template_id", "default"))
            return data, tpl

        # Fallback: pick first profile on workstation (auto-seeding if none)
        profiles = self.ensure_default_profiles(conn, workstation_id)
        if not profiles:
            raise ValidationError(f"No printer profile configured for document '{document_type}'.")
        row2 = conn.execute(
            """
            SELECT p.*, m.template_id
            FROM document_printer_map m
            JOIN printer_profiles p ON p.id = m.printer_profile_id
            WHERE m.workstation_id = ? AND m.document_type = ?;
            """,
            (workstation_id, document_type),
        ).fetchone()
        if row2 is not None:
            data = dict(row2)
            tpl = str(data.pop("template_id", "default"))
            return data, tpl
        return profiles[0], "default"

    # --- Async Print Jobs Queue (T74) ---
    def create_print_job(
        self,
        conn: sqlite3.Connection,
        *,
        document_type: str,
        source_type: str,
        source_id: int,
        printer_profile_id: int | None,
        parent_job_id: int | None = None,
        attempts: int = 1,
        correlation_id: str | None = None,
    ) -> int:
        corr = (correlation_id or str(uuid.uuid4())).strip()
        cur = conn.execute(
            """
            INSERT INTO print_jobs (
                document_type, source_type, source_id, printer_profile_id,
                status, parent_job_id, attempts, correlation_id
            ) VALUES (?, ?, ?, ?, 'QUEUED', ?, ?, ?);
            """,
            (
                document_type,
                source_type,
                int(source_id),
                printer_profile_id,
                parent_job_id,
                int(attempts),
                corr,
            ),
        )
        return int(cur.lastrowid)

    def update_job_status(
        self,
        conn: sqlite3.Connection,
        *,
        job_id: int,
        status: str,
        error_code: str | None = None,
    ) -> None:
        if status in ("PRINTED", "FAILED"):
            conn.execute(
                """
                UPDATE print_jobs
                SET status = ?, error_code = ?, completed_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE id = ?;
                """,
                (status, error_code, job_id),
            )
        else:
            conn.execute(
                "UPDATE print_jobs SET status = ?, error_code = ? WHERE id = ?;",
                (status, error_code, job_id),
            )

    def get_print_job(self, conn: sqlite3.Connection, job_id: int) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM print_jobs WHERE id = ?;", (job_id,)).fetchone()
        return dict(row) if row else None

    def list_print_jobs(
        self, conn: sqlite3.Connection, *, status: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        if status:
            rows = conn.execute(
                """
                SELECT j.*, p.profile_name, p.layer
                FROM print_jobs j
                LEFT JOIN printer_profiles p ON p.id = j.printer_profile_id
                WHERE j.status = ?
                ORDER BY j.id DESC LIMIT ?;
                """,
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT j.*, p.profile_name, p.layer
                FROM print_jobs j
                LEFT JOIN printer_profiles p ON p.id = j.printer_profile_id
                ORDER BY j.id DESC LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
