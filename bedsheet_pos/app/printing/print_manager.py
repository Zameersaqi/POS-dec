"""Universal 3-Layer PrintManager Orchestrator with Queueing, Audit, Safe Retry & Cash Drawer Control."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.config.errors import ValidationError
from app.config.paths import AppPaths
from app.config.workstation import WorkstationIdentity
from app.database.connection import DatabaseManager
from app.printing.escpos_layer import compile_escpos, dispatch_raw_bytes
from app.printing.pdf_layer import compile_vector_pdf_bytes, write_pdf_file
from app.printing.preview_engine import PreviewDocument, TruePreviewEngine
from app.printing.templates import DocumentTemplateBuilder, PrintDocument
from app.printing.zpl_layer import compile_zpl
from app.repositories.audit_repo import AuditRepository
from app.repositories.printer_repo import PrinterRepository
from app.services.auth_service import AuthService, SecurityContext
from app.services.settings_service import SettingsService


@dataclass(frozen=True)
class PrintDispatchResult:
    job_id: int
    status: str
    layer: str
    document_type: str
    payload_bytes: bytes
    output_path: Path | None = None
    error_code: str | None = None
    correlation_id: str = ""


class PrintManager:
    """Coordinates printer profiles, 13-document routing, preview generation, and async/sync print dispatch."""

    def __init__(
        self,
        db: DatabaseManager,
        auth_service: AuthService,
        settings_service: SettingsService,
        workstation: WorkstationIdentity,
        *,
        paths: AppPaths | None = None,
        printer_repo: PrinterRepository | None = None,
        audit_repo: AuditRepository | None = None,
        transport_override: Callable[[dict[str, Any], bytes, PrintDocument], None] | None = None,
    ) -> None:
        self.db = db
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.workstation = workstation
        self.paths = paths
        self.repo = printer_repo or PrinterRepository()
        self.audit_repo = audit_repo or AuditRepository()
        self.transport_override = transport_override
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bpos-print")

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)

    # --- Workstation Profile & 13-Document Routing (SCR-28) ---
    def ensure_initialized(self) -> list[dict[str, Any]]:
        with self.db.transaction(immediate=True) as conn:
            return self.repo.ensure_default_profiles(conn, self.workstation.workstation_id)

    def list_profiles(self) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            rows = self.repo.list_profiles(conn, self.workstation.workstation_id)
        if not rows:
            return self.ensure_initialized()
        return rows

    def save_profile(
        self,
        ctx: SecurityContext,
        *,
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
        self.auth_service.require_permission(ctx, "settings.manage_printers")
        with self.db.transaction(immediate=True) as conn:
            pid = self.repo.upsert_profile(
                conn,
                workstation_id=self.workstation.workstation_id,
                profile_name=profile_name,
                connection_type=connection_type,
                layer=layer,
                windows_queue=windows_queue,
                paper_preset=paper_preset,
                paper_width_mm=paper_width_mm,
                paper_height_mm=paper_height_mm,
                printable_width_mm=printable_width_mm,
                dpi=dpi,
                margin_top_mm=margin_top_mm,
                margin_right_mm=margin_right_mm,
                margin_bottom_mm=margin_bottom_mm,
                margin_left_mm=margin_left_mm,
                orientation=orientation,
                scaling_pct=scaling_pct,
                copies=copies,
                colour_mode=colour_mode,
                logo_max_dots=logo_max_dots,
                logo_alignment=logo_alignment,
                font_family=font_family,
                font_size=font_size,
                urdu_raster=urdu_raster,
                auto_cut=auto_cut,
                drawer_kick=drawer_kick,
                profile_id=profile_id,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="printer_profiles",
                entity_id=pid,
                action="PRINTER_PROFILE_SAVED",
                after={"profile_name": profile_name, "layer": layer, "dpi": dpi},
            )
            return pid

    def delete_profile(self, ctx: SecurityContext, profile_id: int) -> None:
        self.auth_service.require_permission(ctx, "settings.manage_printers")
        with self.db.transaction(immediate=True) as conn:
            self.repo.delete_profile(conn, profile_id)

    def list_document_routes(self) -> list[dict[str, Any]]:
        self.list_profiles()
        with self.db.read_only() as conn:
            return self.repo.list_document_routes(conn, self.workstation.workstation_id)

    def set_document_route(
        self,
        ctx: SecurityContext,
        *,
        document_type: str,
        printer_profile_id: int,
        template_id: str = "default",
    ) -> None:
        self.auth_service.require_permission(ctx, "settings.manage_printers")
        with self.db.transaction(immediate=True) as conn:
            self.repo.set_document_route(
                conn,
                workstation_id=self.workstation.workstation_id,
                document_type=document_type,
                printer_profile_id=printer_profile_id,
                template_id=template_id,
            )
            self.audit_repo.record_audit(
                conn,
                actor_id=ctx.user_id,
                entity="document_printer_map",
                entity_id=printer_profile_id,
                action="DOCUMENT_ROUTE_UPDATED",
                after={"document_type": document_type, "printer_profile_id": printer_profile_id},
            )

    def list_print_jobs(self, *, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self.db.read_only() as conn:
            return self.repo.list_print_jobs(conn, status=status, limit=limit)

    # --- Preview & Compilation ---
    def _build_document(
        self,
        *,
        document_type: str,
        source_type: str,
        source_id: int,
        profile_id_override: int | None = None,
        reprint: bool = False,
        copies: int = 1,
        extra_lines: list[tuple[str, str]] | None = None,
    ) -> tuple[dict[str, Any], PrintDocument]:
        snap = self.settings_service.get_snapshot()
        builder = DocumentTemplateBuilder(snap)
        with self.db.transaction(immediate=True) as conn:
            if profile_id_override is not None:
                profile = self.repo.get_profile(conn, profile_id_override)
                if profile is None:
                    raise ValidationError("Selected printer profile not found.")
            else:
                profile, _ = self.repo.resolve_profile_for_document(
                    conn, workstation_id=self.workstation.workstation_id, document_type=document_type
                )

            if document_type in ("POS_RECEIPT", "FULL_INVOICE_A4A5") and source_type == "SALE":
                doc = builder.build_sale_document(
                    conn,
                    sale_id=source_id,
                    document_type=document_type,
                    profile=profile,
                    reprint=reprint,
                )
            elif document_type == "BARCODE_LABEL" and source_type == "VARIANT":
                doc = builder.build_barcode_label_document(
                    conn,
                    variant_id=source_id,
                    profile=profile,
                    copies=copies,
                )
            elif document_type == "BARCODE_LABEL" and source_type == "ROLL":
                roll = conn.execute("SELECT variant_id FROM fabric_rolls WHERE id = ?;", (source_id,)).fetchone()
                if roll is None:
                    raise ValidationError("Fabric roll not found for label.")
                doc = builder.build_barcode_label_document(
                    conn,
                    variant_id=int(roll["variant_id"]),
                    roll_id=source_id,
                    profile=profile,
                    copies=copies,
                )
            else:
                doc = builder.build_generic_document(
                    conn,
                    document_type=document_type,
                    source_type=source_type,
                    source_id=source_id,
                    profile=profile,
                    lines=extra_lines,
                )
            return profile, doc

    def preview_document(
        self,
        *,
        document_type: str,
        source_type: str,
        source_id: int,
        profile_id_override: int | None = None,
        reprint: bool = False,
        copies: int = 1,
        extra_lines: list[tuple[str, str]] | None = None,
    ) -> tuple[PrintDocument, PreviewDocument]:
        _, doc = self._build_document(
            document_type=document_type,
            source_type=source_type,
            source_id=source_id,
            profile_id_override=profile_id_override,
            reprint=reprint,
            copies=copies,
            extra_lines=extra_lines,
        )
        return doc, TruePreviewEngine.render(doc)

    @staticmethod
    def compile_payload(doc: PrintDocument) -> bytes:
        layer = str(doc.profile.get("layer") or "PDF").upper()
        if layer == "ESCPOS":
            return compile_escpos(doc)
        if layer == "ZPL":
            return compile_zpl(doc)
        return compile_vector_pdf_bytes(doc)

    # --- Dispatch & Safe Async Queueing ---
    def _execute_dispatch(
        self,
        *,
        job_id: int,
        correlation_id: str,
        profile: dict[str, Any],
        doc: PrintDocument,
    ) -> PrintDispatchResult:
        layer = str(profile.get("layer") or "PDF").upper()
        payload = self.compile_payload(doc)
        out_path: Path | None = None

        try:
            with self.db.transaction(immediate=True) as conn:
                self.repo.update_job_status(conn, job_id=job_id, status="SENT")

            if self.transport_override is not None:
                self.transport_override(profile, payload, doc)
            elif layer == "PDF" or str(profile.get("connection_type") or "") == "FILE_PDF":
                export_dir = self.paths.exports_dir if self.paths is not None else Path.cwd()
                ext = "pdf" if layer == "PDF" else ("zpl" if layer == "ZPL" else "bin")
                out_path = export_dir / f"{doc.document_type.lower()}_job_{job_id}.{ext}"
                if layer == "PDF":
                    write_pdf_file(doc, out_path)
                else:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(payload)
            elif layer in ("ESCPOS", "ZPL"):
                dispatch_raw_bytes(
                    payload,
                    connection_type=str(profile.get("connection_type") or "USB"),
                    target=str(profile.get("windows_queue") or ""),
                )
            elif layer == "DRIVER":
                from app.printing.driver_layer import print_via_windows_driver

                print_via_windows_driver(doc)

            with self.db.transaction(immediate=True) as conn:
                self.repo.update_job_status(conn, job_id=job_id, status="PRINTED")

            return PrintDispatchResult(
                job_id=job_id,
                status="PRINTED",
                layer=layer,
                document_type=doc.document_type,
                payload_bytes=payload,
                output_path=out_path,
                correlation_id=correlation_id,
            )
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"[:180]
            with self.db.transaction(immediate=True) as conn:
                self.repo.update_job_status(conn, job_id=job_id, status="FAILED", error_code=err_msg)
            return PrintDispatchResult(
                job_id=job_id,
                status="FAILED",
                layer=layer,
                document_type=doc.document_type,
                payload_bytes=payload,
                output_path=out_path,
                error_code=err_msg,
                correlation_id=correlation_id,
            )

    def print_document(
        self,
        ctx: SecurityContext,
        *,
        document_type: str,
        source_type: str,
        source_id: int,
        profile_id_override: int | None = None,
        reprint: bool = False,
        copies: int = 1,
        extra_lines: list[tuple[str, str]] | None = None,
        async_dispatch: bool = False,
    ) -> PrintDispatchResult | Future[PrintDispatchResult]:
        if reprint:
            self.auth_service.require_permission(ctx, "pos.reprint")

        profile, doc = self._build_document(
            document_type=document_type,
            source_type=source_type,
            source_id=source_id,
            profile_id_override=profile_id_override,
            reprint=reprint,
            copies=copies,
            extra_lines=extra_lines,
        )

        with self.db.transaction(immediate=True) as conn:
            job_id = self.repo.create_print_job(
                conn,
                document_type=document_type,
                source_type=source_type,
                source_id=source_id,
                printer_profile_id=int(profile["id"]),
            )
            job = self.repo.get_print_job(conn, job_id)
            corr = str(job["correlation_id"]) if job else ""
            if reprint:
                self.audit_repo.record_audit(
                    conn,
                    actor_id=ctx.user_id,
                    entity=source_type.lower(),
                    entity_id=source_id,
                    action="DOCUMENT_REPRINTED",
                    after={"document_type": document_type, "job_id": job_id},
                )

        if async_dispatch:
            return self._executor.submit(
                self._execute_dispatch,
                job_id=job_id,
                correlation_id=corr,
                profile=profile,
                doc=doc,
            )
        return self._execute_dispatch(job_id=job_id, correlation_id=corr, profile=profile, doc=doc)

    def retry_failed_job(
        self, ctx: SecurityContext, job_id: int, *, async_dispatch: bool = False
    ) -> PrintDispatchResult | Future[PrintDispatchResult]:
        """Retry a FAILED print job creating a new child job linked via parent_job_id with incremented attempts."""
        with self.db.read_only() as conn:
            orig = self.repo.get_print_job(conn, job_id)
        if orig is None:
            raise ValidationError("Print job not found.")
        if orig["status"] != "FAILED":
            raise ValidationError("Only FAILED print jobs can be retried.")

        profile, doc = self._build_document(
            document_type=str(orig["document_type"]),
            source_type=str(orig["source_type"]),
            source_id=int(orig["source_id"]),
            profile_id_override=int(orig["printer_profile_id"]) if orig["printer_profile_id"] is not None else None,
        )
        with self.db.transaction(immediate=True) as conn:
            retry_id = self.repo.create_print_job(
                conn,
                document_type=str(orig["document_type"]),
                source_type=str(orig["source_type"]),
                source_id=int(orig["source_id"]),
                printer_profile_id=int(profile["id"]),
                parent_job_id=job_id,
                attempts=int(orig["attempts"]) + 1,
                correlation_id=str(orig["correlation_id"]),
            )
        if async_dispatch:
            return self._executor.submit(
                self._execute_dispatch,
                job_id=retry_id,
                correlation_id=str(orig["correlation_id"]),
                profile=profile,
                doc=doc,
            )
        return self._execute_dispatch(
            job_id=retry_id,
            correlation_id=str(orig["correlation_id"]),
            profile=profile,
            doc=doc,
        )

    def test_print(
        self,
        ctx: SecurityContext,
        *,
        profile_id: int,
        document_type: str = "POS_RECEIPT",
    ) -> PrintDispatchResult:
        self.auth_service.require_permission(ctx, "settings.manage_printers")
        lines = [
            ("Workstation:", self.workstation.workstation_id),
            ("Document Type:", document_type),
            ("Urdu Sample:", "بیڈ شیٹ پوس سسٹم - ٹیسٹ پرنٹ"),
            ("Status:", "OK / ALIGNED"),
        ]
        res = self.print_document(
            ctx,
            document_type=document_type,
            source_type="TEST_PRINT",
            source_id=profile_id,
            profile_id_override=profile_id,
            extra_lines=lines,
            async_dispatch=False,
        )
        assert isinstance(res, PrintDispatchResult)
        return res
